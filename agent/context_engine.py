"""Abstract base class for pluggable context engines.

A context engine controls how conversation context is managed when
approaching the model's token limit. The built-in ContextCompressor
is the default implementation. Third-party engines (e.g. LCM) can
replace it via the plugin system or by being placed in the
``plugins/context_engine/<name>/`` directory.

Selection is config-driven: ``context.engine`` in config.yaml.
Default is ``"compressor"`` (the built-in). Only one engine is active.

The engine is responsible for:
  - Deciding when compaction should fire
  - Performing compaction (summarization, DAG construction, etc.)
  - Optionally exposing tools the agent can call (e.g. lcm_grep)
  - Tracking token usage from API responses

Lifecycle:
  1. Engine is instantiated and registered (plugin register() or default)
  2. on_session_start() called when a conversation begins
  3. on_turn_snapshot() called before every actual API request attempt in a
     turn, including inner retries and provider fallbacks (the first emitted
     snapshot of the turn uses phase='turn_start', every later attempt uses
     phase='api_call'), with a read-only summary of the prompt state
  4. update_from_response() called after each API response with usage data
  5. should_compress() checked after each turn
  6. compress() called when should_compress() returns True; the host reads
     the handoff summary via get_last_compaction_summary()
  7. on_compaction_outcome() called when a compression attempt completes
     (success, summary fallback, abort, lock skip, exception, or feasibility
     hard rejection)
  8. on_session_end() called at real session boundaries (CLI exit, /reset,
     gateway session expiry) — NOT per-turn
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TURN_PREVIEW_MAX_CHARS = 160
_TOOL_CALL_NAME_MAX_CHARS = 80
_TOOL_CALL_ID_MAX_CHARS = 160
_COMPACTION_SUMMARY_MAX_CHARS = 1000
_COMPACTION_REASON_MAX_CHARS = 500


# ---------------------------------------------------------------------------
# Read-only observability payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MessageSummary:
    """Secret-free, read-only summary of one message in a :class:`TurnSnapshot`.

    Raw content, tool arguments and tool results are deliberately omitted:
    snapshots may be logged or forwarded to plugins, so only shape/length
    metadata plus secret-redacted, length-bounded tool identifiers are
    carried. ``tool_call_names`` entries are bounded to 80 characters and
    ``tool_call_id`` to 160 characters; both pass through the shared secret
    redactor so credential-like values cannot leak.
    """

    role: str
    content_chars: int = 0
    tool_call_names: Tuple[str, ...] = ()
    tool_call_id: str = ""
    has_reasoning: bool = False
    is_compaction_summary: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "content_chars": self.content_chars,
            "tool_call_names": list(self.tool_call_names),
            "tool_call_id": self.tool_call_id,
            "has_reasoning": self.has_reasoning,
            "is_compaction_summary": self.is_compaction_summary,
        }


@dataclass(frozen=True, slots=True)
class TurnSnapshot:
    """Read-only summary of the conversation state before one API request.

    Emitted by the host immediately before every actual API request attempt
    in a turn, including inner retries and provider fallbacks. Attempts that
    are skipped before any request is made (guard rejections, request-build
    failures) do not emit a snapshot.

    ``phase`` is ``'turn_start'`` for the first emitted snapshot of the turn
    and ``'api_call'`` for every later attempt (retries, fallbacks, and
    follow-up API calls). ``api_call_number`` is the 1-based outer API call
    ordinal: it stays constant across retries/fallbacks of the same call and
    increments for the next outer-loop call. ``attempt_number`` is 1-based
    within one ``api_call_number`` and increments for every actual request
    attempt (so a retried call has attempt numbers 1, 2, ... with the same
    ``api_call_number``).

    The snapshot contains identifiers, message-shape metadata, token/context
    counters, and a redacted preview of the current user message — never raw
    transcript or tool payloads, so API keys and other secrets cannot leak
    through it.

    The host never derives API context from a snapshot (prompt-cache
    invariant) and ignores the hook's return value.
    """

    turn_number: int
    session_id: str
    phase: str = "turn_start"
    turn_id: str = ""
    task_id: str = ""
    model: str = ""
    provider: str = ""
    api_mode: str = ""
    platform: str = ""
    message_count: int = 0
    messages: Tuple[MessageSummary, ...] = ()
    user_message_chars: int = 0
    user_message_preview: str = ""
    user_message_preview_truncated: bool = False
    estimated_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    context_length: int = 0
    threshold_tokens: int = 0
    usage_percent: float = 0.0
    compression_count: int = 0
    tool_count: int = 0
    captured_at: str = ""
    api_call_number: int = 0
    attempt_number: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_number": self.turn_number,
            "session_id": self.session_id,
            "phase": self.phase,
            "api_call_number": self.api_call_number,
            "attempt_number": self.attempt_number,
            "turn_id": self.turn_id,
            "task_id": self.task_id,
            "model": self.model,
            "provider": self.provider,
            "api_mode": self.api_mode,
            "platform": self.platform,
            "message_count": self.message_count,
            "messages": [m.to_dict() for m in self.messages],
            "user_message_chars": self.user_message_chars,
            "user_message_preview": self.user_message_preview,
            "user_message_preview_truncated": self.user_message_preview_truncated,
            "estimated_tokens": self.estimated_tokens,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "context_length": self.context_length,
            "threshold_tokens": self.threshold_tokens,
            "usage_percent": self.usage_percent,
            "compression_count": self.compression_count,
            "tool_count": self.tool_count,
            "captured_at": self.captured_at,
        }


@dataclass(frozen=True, slots=True)
class CompactionOutcome:
    """Result of one host-driven compression attempt.

    Delivered after the attempt settles. Failures are reported too: when no
    compacted transcript was produced ``performed`` is False and
    ``failure_reason`` / ``aborted`` describe what went wrong. A summary
    failure that fell back to a deterministic marker reports
    ``performed=True`` with ``fallback_used=True`` and ``success=False``.

    ``summary`` is a secret-redacted, length-bounded excerpt of the handoff
    summary (``summary_chars`` carries the full length; ``summary_truncated``
    says whether the excerpt was cut).
    ``failure_reason``, ``feasibility_error`` and ``focus_topic`` are also
    secret-redacted and length-bounded.

    ``success`` requires the attempt to have performed real compaction
    without an abort, a ``failure_reason``, or a ``feasibility_error``. A
    non-fatal feasibility-probe error therefore reports
    ``feasibility_error`` (secret-redacted, length-bounded) and
    ``success=False`` even when compression itself produced a compacted
    transcript (``performed=True``).
    A summary fallback is a degraded result as well: ``performed=True`` with
    ``fallback_used=True`` always reports ``success=False``, even when a
    third-party engine does not also set ``failure_reason``.
    """

    performed: bool
    session_id: str
    success: bool = False
    trigger: str = "unknown"
    tokens_before: int = 0
    tokens_after: int = 0
    messages_before: int = 0
    messages_after: int = 0
    summary: str = ""
    summary_chars: int = 0
    summary_truncated: bool = False
    failure_reason: Optional[str] = None
    aborted: bool = False
    fallback_used: bool = False
    dropped_messages: int = 0
    compression_count: int = 0
    turn_number: int = 0
    old_session_id: Optional[str] = None
    new_session_id: Optional[str] = None
    focus_topic: Optional[str] = None
    force: bool = False
    captured_at: str = ""
    feasibility_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "performed": self.performed,
            "session_id": self.session_id,
            "success": self.success,
            "trigger": self.trigger,
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
            "messages_before": self.messages_before,
            "messages_after": self.messages_after,
            "summary": self.summary,
            "summary_chars": self.summary_chars,
            "summary_truncated": self.summary_truncated,
            "failure_reason": self.failure_reason,
            "feasibility_error": self.feasibility_error,
            "aborted": self.aborted,
            "fallback_used": self.fallback_used,
            "dropped_messages": self.dropped_messages,
            "compression_count": self.compression_count,
            "turn_number": self.turn_number,
            "old_session_id": self.old_session_id,
            "new_session_id": self.new_session_id,
            "focus_topic": self.focus_topic,
            "force": self.force,
            "captured_at": self.captured_at,
        }


# ---------------------------------------------------------------------------
# Builders / redaction helpers
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_getattr(obj: Any, name: str, default: Any = None) -> Any:
    """``getattr`` that treats a raising property/``__getattr__`` as missing."""
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _redacted_preview(
    text: Any,
    limit: int,
    *,
    collapse_whitespace: bool = True,
) -> Tuple[str, bool]:
    """Return a secret-redacted, length-bounded preview.

    Fails closed: if redaction is unavailable we return a placeholder rather
    than raw text.
    """
    if not isinstance(text, str) or not text:
        return "", False
    try:
        from agent.redact import redact_sensitive_text

        redacted = redact_sensitive_text(text, force=True)
    except Exception:
        return "[redacted]", True
    if not isinstance(redacted, str):
        return "[redacted]", True
    if collapse_whitespace:
        redacted = " ".join(redacted.split())
    if len(redacted) <= limit:
        return redacted, False
    return redacted[:limit].rstrip() + "…", True


def _redacted_reason(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    if not text:
        return None
    try:
        from agent.redact import redact_sensitive_text

        text = redact_sensitive_text(text, force=True)
    except Exception:
        return "[redaction unavailable]"
    if not isinstance(text, str):
        return "[redaction unavailable]"
    if len(text) > _COMPACTION_REASON_MAX_CHARS:
        text = text[: _COMPACTION_REASON_MAX_CHARS - 3].rstrip() + "..."
    return text


def _redacted_identifier(value: Any, limit: int) -> str:
    """Return a secret-redacted, length-bounded identifier or tool name.

    Plain identifiers (no secret pattern and within *limit*) pass through
    unchanged, so ordinary tool names and tool_call_ids keep their existing
    values. Credential-like tokens embedded after an ``_`` separator (for
    example ``call_sk-...``) are redacted per segment as well. Fails closed
    to a placeholder when redaction is unavailable.
    """
    if value is None:
        return ""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        return "[redacted]"
    if not text:
        return ""
    try:
        from agent.redact import redact_sensitive_text

        redacted = redact_sensitive_text(text, force=True)
    except Exception:
        return "[redacted]"
    if not isinstance(redacted, str):
        return "[redacted]"
    # Tool names and call ids commonly prefix opaque tokens with "_"
    # (e.g. "call_sk-..."). The shared redactor's vendor-prefix patterns
    # require a non-identifier boundary, so also redact each
    # underscore-delimited segment. Rejoining with the original separators
    # leaves ordinary identifiers byte-identical.
    if "_" in redacted:
        pieces = []
        for segment in redacted.split("_"):
            if not segment:
                pieces.append(segment)
                continue
            try:
                segment_redacted = redact_sensitive_text(segment, force=True)
            except Exception:
                return "[redacted]"
            pieces.append(
                segment_redacted
                if isinstance(segment_redacted, str)
                else "[redacted]"
            )
        redacted = "_".join(pieces)
    if limit > 0 and len(redacted) > limit:
        return redacted[:limit]
    return redacted


def _content_chars(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, str):
                total += len(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    total += len(text)
            else:
                total += len(str(part))
        return total
    if content is None:
        return 0
    try:
        return len(str(content))
    except Exception:
        return 0


def _message_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    if content is None:
        return ""
    try:
        return str(content)
    except Exception:
        return ""


def _tool_call_names(value: Any) -> Tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    names: List[str] = []
    for tool_call in value:
        name = ""
        if isinstance(tool_call, dict):
            fn = tool_call.get("function")
            if isinstance(fn, dict):
                name = fn.get("name") or ""
            elif fn is not None:
                name = getattr(fn, "name", "") or ""
            if not name:
                name = tool_call.get("name") or ""
        else:
            fn = getattr(tool_call, "function", None)
            if fn is not None:
                name = getattr(fn, "name", "") or ""
            if not name:
                name = getattr(tool_call, "name", "") or ""
        if name:
            names.append(
                _redacted_identifier(name, _TOOL_CALL_NAME_MAX_CHARS)
            )
    return tuple(names)


def _summarize_message(message: Any) -> MessageSummary:
    if not isinstance(message, dict):
        return MessageSummary(role="unknown")
    return MessageSummary(
        role=str(message.get("role", "unknown") or "unknown"),
        content_chars=_content_chars(message.get("content")),
        tool_call_names=_tool_call_names(message.get("tool_calls")),
        tool_call_id=_redacted_identifier(
            message.get("tool_call_id") or "", _TOOL_CALL_ID_MAX_CHARS
        ),
        has_reasoning=bool(
            message.get("reasoning")
            or message.get("reasoning_content")
            or message.get("reasoning_details")
        ),
        is_compaction_summary=bool(
            message.get("_compressed_summary")
            or message.get("_micro_compact_marker")
        ),
    )


def build_turn_snapshot(
    agent: Any,
    messages: Any,
    *,
    turn_number: Optional[int] = None,
    session_id: Optional[str] = None,
    phase: str = "turn_start",
    api_call_number: int = 0,
    attempt_number: int = 0,
    turn_id: str = "",
    task_id: str = "",
    user_message: Any = None,
    system_prompt: Optional[str] = None,
    estimated_tokens: Optional[int] = None,
) -> TurnSnapshot:
    """Build a :class:`TurnSnapshot` from live agent state (read-only)."""
    message_list = list(messages or [])
    summaries = tuple(_summarize_message(m) for m in message_list)
    engine = _safe_getattr(agent, "context_compressor", None)

    if turn_number is None:
        turn_number = _safe_int(_safe_getattr(agent, "_user_turn_count", 0))
    if session_id is None:
        session_id = str(_safe_getattr(agent, "session_id", "") or "")
    if system_prompt is None:
        system_prompt = _safe_getattr(agent, "_cached_system_prompt", "") or ""
    if estimated_tokens is None:
        try:
            from agent.model_metadata import estimate_request_tokens_rough

            estimated_tokens = estimate_request_tokens_rough(
                message_list,
                system_prompt=system_prompt or "",
                tools=_safe_getattr(agent, "tools", None) or None,
            )
        except Exception:
            estimated_tokens = 0

    raw_user = user_message if isinstance(user_message, str) else ""
    if not raw_user:
        for msg in reversed(message_list):
            if isinstance(msg, dict) and msg.get("role") == "user":
                raw_user = _message_content_text(msg.get("content"))
                if raw_user:
                    break
    preview, preview_truncated = _redacted_preview(
        raw_user, _TURN_PREVIEW_MAX_CHARS
    )

    prompt_tokens = max(0, _safe_int(_safe_getattr(engine, "last_prompt_tokens", 0)))
    context_length = max(0, _safe_int(_safe_getattr(engine, "context_length", 0)))
    threshold_tokens = max(0, _safe_int(_safe_getattr(engine, "threshold_tokens", 0)))
    usage_percent = (
        min(100.0, prompt_tokens / context_length * 100.0)
        if context_length
        else 0.0
    )

    return TurnSnapshot(
        turn_number=_safe_int(turn_number),
        session_id=session_id,
        phase=str(phase or "turn_start"),
        api_call_number=max(0, _safe_int(api_call_number)),
        attempt_number=max(0, _safe_int(attempt_number)),
        turn_id=str(turn_id or ""),
        task_id=str(task_id or ""),
        model=str(_safe_getattr(agent, "model", "") or ""),
        provider=str(_safe_getattr(agent, "provider", "") or ""),
        api_mode=str(_safe_getattr(agent, "api_mode", "") or ""),
        platform=str(_safe_getattr(agent, "platform", "") or ""),
        message_count=len(message_list),
        messages=summaries,
        user_message_chars=len(raw_user),
        user_message_preview=preview,
        user_message_preview_truncated=preview_truncated,
        estimated_tokens=max(0, _safe_int(estimated_tokens)),
        prompt_tokens=prompt_tokens,
        completion_tokens=max(
            0, _safe_int(_safe_getattr(engine, "last_completion_tokens", 0))
        ),
        total_tokens=max(
            0, _safe_int(_safe_getattr(engine, "last_total_tokens", 0))
        ),
        context_length=context_length,
        threshold_tokens=threshold_tokens,
        usage_percent=round(usage_percent, 2),
        compression_count=max(
            0, _safe_int(_safe_getattr(engine, "compression_count", 0))
        ),
        tool_count=len(_safe_getattr(agent, "tools", None) or []),
        captured_at=_utc_now_iso(),
    )


def build_compaction_outcome(
    agent: Any,
    *,
    performed: bool,
    trigger: str = "unknown",
    tokens_before: int = 0,
    tokens_after: int = 0,
    messages_before: int = 0,
    messages_after: int = 0,
    summary: Any = "",
    failure_reason: Any = None,
    feasibility_error: Any = None,
    aborted: bool = False,
    fallback_used: bool = False,
    dropped_messages: int = 0,
    focus_topic: Optional[str] = None,
    force: bool = False,
    old_session_id: Optional[str] = None,
    new_session_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> CompactionOutcome:
    """Build a :class:`CompactionOutcome` from host-side attempt results.

    ``summary``, ``failure_reason``, ``feasibility_error`` and ``focus_topic``
    are secret-redacted and length-bounded. ``success`` is True only when
    compaction performed real work without an abort, failure reason,
    feasibility error, or summary fallback (``fallback_used``).
    """
    engine = _safe_getattr(agent, "context_compressor", None)
    raw_summary = summary if isinstance(summary, str) else ""
    summary_preview, summary_truncated = _redacted_preview(
        raw_summary,
        _COMPACTION_SUMMARY_MAX_CHARS,
        collapse_whitespace=False,
    )
    reason = _redacted_reason(failure_reason)
    feasibility = _redacted_reason(feasibility_error)
    if session_id is None:
        session_id = str(_safe_getattr(agent, "session_id", "") or "")
    success = bool(
        performed
        and not aborted
        and reason is None
        and feasibility is None
        and not fallback_used
    )
    return CompactionOutcome(
        performed=bool(performed),
        session_id=session_id,
        success=success,
        trigger=str(trigger or "unknown"),
        tokens_before=max(0, _safe_int(tokens_before)),
        tokens_after=max(0, _safe_int(tokens_after)),
        messages_before=max(0, _safe_int(messages_before)),
        messages_after=max(0, _safe_int(messages_after)),
        summary=summary_preview,
        summary_chars=len(raw_summary),
        summary_truncated=bool(summary_truncated),
        failure_reason=reason,
        feasibility_error=feasibility,
        aborted=bool(aborted),
        fallback_used=bool(fallback_used),
        dropped_messages=max(0, _safe_int(dropped_messages)),
        compression_count=max(
            0, _safe_int(_safe_getattr(engine, "compression_count", 0))
        ),
        turn_number=max(
            0, _safe_int(_safe_getattr(agent, "_user_turn_count", 0))
        ),
        old_session_id=str(old_session_id) if old_session_id else None,
        new_session_id=str(new_session_id) if new_session_id else None,
        focus_topic=_redacted_reason(focus_topic) if focus_topic else None,
        force=bool(force),
        captured_at=_utc_now_iso(),
    )


class ContextEngine(ABC):
    """Base class all context engines must implement."""

    # -- Identity ----------------------------------------------------------

    @property
    @abstractmethod
    def name(self) -> str:
        """Short identifier (e.g. 'compressor', 'lcm')."""

    # -- Token state (read by run_agent.py for display/logging) ------------
    #
    # Engines MUST maintain these. run_agent.py reads them directly.

    last_prompt_tokens: int = 0
    last_completion_tokens: int = 0
    last_total_tokens: int = 0
    threshold_tokens: int = 0
    context_length: int = 0
    compression_count: int = 0

    # -- Compaction parameters (read by run_agent.py for preflight) --------
    #
    # These control the preflight compression check.  Subclasses may
    # override via __init__ or property; defaults are sensible for most
    # engines.
    #
    # protect_first_n semantics (since PR #13754): count of non-system head
    # messages always preserved verbatim, IN ADDITION to the system prompt
    # which is always implicitly protected.  Default 3 keeps the
    # historical "system + first 3 non-system messages" head shape.

    threshold_percent: float = 0.75
    protect_first_n: int = 3
    protect_last_n: int = 6

    # -- Core interface ----------------------------------------------------

    @abstractmethod
    def update_from_response(self, usage: Dict[str, Any]) -> None:
        """Update tracked token usage from an API response.

        Called after every LLM call with a normalized usage dict. The legacy
        keys ``prompt_tokens``, ``completion_tokens``, and ``total_tokens``
        are always present. Newer hosts also include canonical buckets:
        ``input_tokens``, ``output_tokens``, ``cache_read_tokens``,
        ``cache_write_tokens``, and ``reasoning_tokens``. Engines should
        treat those fields as optional for compatibility with older hosts.
        """

    @abstractmethod
    def should_compress(self, prompt_tokens: int = None) -> bool:
        """Return True if compaction should fire this turn."""

    @abstractmethod
    def compress(
        self,
        messages: List[Dict[str, Any]],
        current_tokens: int = None,
        focus_topic: str = None,
    ) -> List[Dict[str, Any]]:
        """Compact the message list and return the new message list.

        This is the main entry point. The engine receives the full message
        list and returns a (possibly shorter) list that fits within the
        context budget. The implementation is free to summarize, build a
        DAG, or do anything else — as long as the returned list is a valid
        OpenAI-format message sequence.

        Args:
            focus_topic: Optional topic string from manual ``/compress <focus>``.
                Engines that support guided compression should prioritise
                preserving information related to this topic.  Engines that
                don't support it may simply ignore this argument.
        """

    # -- Optional: pre-flight check ----------------------------------------

    def should_compress_preflight(self, messages: List[Dict[str, Any]]) -> bool:
        """Quick rough check before the API call (no real token count yet).

        Default returns False (skip pre-flight). Override if your engine
        can do a cheap estimate.
        """
        return False

    def should_defer_preflight_to_real_usage(self, rough_tokens: int) -> bool:
        """Return True when preflight should trust recent real usage instead.

        Built-in compression uses this to avoid re-compacting from known-noisy
        rough estimates after a compressed request has already fit. Third-party
        engines can ignore it safely.
        """
        return False

    # -- Optional: manual /compress preflight ------------------------------

    def has_content_to_compress(self, messages: List[Dict[str, Any]]) -> bool:
        """Quick check: is there anything in ``messages`` that can be compacted?

        Used by the gateway ``/compress`` command as a preflight guard —
        returning False lets the gateway report "nothing to compress yet"
        without making an LLM call.

        Default returns True (always attempt).  Engines with a cheap way
        to introspect their own head/tail boundaries should override this
        to return False when the transcript is still entirely protected.
        """
        return True

    # -- Optional: read-only observability ---------------------------------

    def on_turn_snapshot(self, snapshot: "TurnSnapshot") -> None:
        """Observe the read-only state before an actual API request attempt.

        Called immediately before every actual API request attempt in a turn,
        including inner retries and provider fallbacks. The first emitted
        snapshot of the turn has ``phase == 'turn_start'``; every later
        attempt (retry, fallback, or follow-up call after tool results) has
        ``phase == 'api_call'``. ``api_call_number`` identifies the outer API
        call and stays constant across retries/fallbacks of that call;
        ``attempt_number`` increments per actual request attempt (1, 2, ...).
        Attempts skipped by a pre-request guard never reach the hook.
        ``snapshot`` is frozen and secret-free; engines cannot mutate live
        history or the cached system prompt through it. The return value is
        ignored and exceptions are logged and swallowed by the host, so
        observation can never affect the turn, retries, or its prompt cache
        prefix.
        """

    def get_last_compaction_summary(self) -> str:
        """Return the handoff summary produced by the most recent ``compress()``.

        The host calls this when building a :class:`CompactionOutcome`, so
        third-party engines can expose their summary through a documented
        method instead of relying on the built-in compressor's private
        ``_last_summary_text`` attribute. Return ``""`` when no summary was
        produced (no-op, abort, or lock skip).

        The default reads ``_last_summary_text`` when present (keeping the
        built-in :class:`~agent.context_compressor.ContextCompressor` and
        existing engines unchanged). Hosts validate the return type, redact
        secrets, and bound length before exposing it in an outcome.
        """
        value = getattr(self, "_last_summary_text", "")
        return value if isinstance(value, str) else ""

    def on_compaction_outcome(self, outcome: "CompactionOutcome") -> None:
        """Observe the result of one host-driven compaction attempt.

        Called after compression settles. Successful compactions, summary
        fallbacks, aborts, lock skips, exceptions, and feasibility hard
        rejections (emitted before the ``ValueError`` propagates) all produce
        an outcome (inspect ``performed`` / ``success`` / ``failure_reason``
        / ``feasibility_error``).
        Observation only: the return value is ignored and exceptions are
        logged and swallowed by the host.
        """

    # -- Optional: session lifecycle ---------------------------------------

    def on_session_start(self, session_id: str, **kwargs) -> None:
        """Called when a new conversation session begins.

        Use this to load persisted state (DAG, store) for the session.
        kwargs may include intellect_home, platform, model, etc.
        """

    def on_session_end(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        """Called at real session boundaries (CLI exit, /reset, gateway expiry).

        Use this to flush state, close DB connections, etc.
        NOT called per-turn — only when the session truly ends.
        """

    def on_session_reset(self) -> None:
        """Called on /new or /reset. Reset per-session state.

        Default resets compression_count and token tracking.
        """
        self.last_prompt_tokens = 0
        self.last_completion_tokens = 0
        self.last_total_tokens = 0
        self.compression_count = 0

    # -- Optional: tools ---------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        """Return tool schemas this engine provides to the agent.

        Default returns empty list (no tools). LCM would return schemas
        for lcm_grep, lcm_describe, lcm_expand here.
        """
        return []

    def handle_tool_call(self, name: str, args: Dict[str, Any], **kwargs) -> str:
        """Handle a tool call from the agent.

        Only called for tool names returned by get_tool_schemas().
        Must return a JSON string.

        kwargs may include:
          messages: the current in-memory message list (for live ingestion)
        """
        import json
        return json.dumps({"error": f"Unknown context engine tool: {name}"})

    # -- Optional: status / display ----------------------------------------

    def get_status(self) -> Dict[str, Any]:
        """Return status dict for display/logging.

        Default returns the standard fields run_agent.py expects.
        """
        return {
            "last_prompt_tokens": self.last_prompt_tokens,
            "threshold_tokens": self.threshold_tokens,
            "context_length": self.context_length,
            "usage_percent": (
                min(100, self.last_prompt_tokens / self.context_length * 100)
                if self.context_length else 0
            ),
            "compression_count": self.compression_count,
        }

    # -- Optional: model switch support ------------------------------------

    def update_model(
        self,
        model: str,
        context_length: int,
        base_url: str = "",
        api_key: str = "",
        provider: str = "",
        api_mode: str = "",
    ) -> None:
        """Called when the user switches models or on fallback activation.

        Default updates context_length and recalculates threshold_tokens
        from threshold_percent. Override if your engine needs more
        (e.g. recalculate DAG budgets, switch summary models).
        """
        self.context_length = context_length
        self.threshold_tokens = int(context_length * self.threshold_percent)


# ---------------------------------------------------------------------------
# Host-side dispatch helpers (fail-open, override-aware)
# ---------------------------------------------------------------------------


def engine_overrides_hook(engine: Any, hook_name: str) -> bool:
    """Return True when *engine* defines a non-default implementation of a hook.

    The built-in :class:`~agent.context_compressor.ContextCompressor` inherits
    the base no-op hooks; checking the underlying function lets the host skip
    snapshot/outcome construction entirely for the default engine (zero added
    work, no behavior change) while still supporting duck-typed engines and
    test doubles that do not subclass :class:`ContextEngine`.
    """
    if engine is None:
        return False
    try:
        hook = getattr(engine, hook_name, None)
    except Exception:
        return False
    if not callable(hook):
        return False
    base = getattr(ContextEngine, hook_name, None)
    if base is None:
        return True
    try:
        target = getattr(hook, "__func__", hook)
    except Exception:
        target = hook
    return target is not base


def notify_turn_snapshot(
    agent: Any,
    messages: Any,
    **snapshot_kwargs: Any,
) -> Optional[TurnSnapshot]:
    """Build and deliver one API request attempt's snapshot if observed.

    The caller passes per-attempt fields (``phase``, ``api_call_number``,
    ``attempt_number``) via ``snapshot_kwargs``. Returns the delivered
    snapshot, or ``None`` when the engine uses the default no-op hook (or
    snapshot construction failed). Never raises: observation must not affect
    the conversation turn, retries/fallbacks, or its prompt cache.
    """
    try:
        engine = getattr(agent, "context_compressor", None)
    except Exception:
        logger.debug("context engine lookup failed for turn snapshot", exc_info=True)
        return None
    if not engine_overrides_hook(engine, "on_turn_snapshot"):
        return None
    try:
        snapshot = build_turn_snapshot(agent, messages, **snapshot_kwargs)
    except Exception:
        logger.debug("context engine turn snapshot build failed", exc_info=True)
        return None
    try:
        engine.on_turn_snapshot(snapshot)
    except Exception:
        logger.debug("context engine on_turn_snapshot hook failed", exc_info=True)
    return snapshot


def notify_compaction_outcome(agent: Any, outcome: CompactionOutcome) -> bool:
    """Deliver a compaction outcome if the active engine observes them.

    Returns True when the engine's hook was invoked. Never raises: hook
    failures are logged and swallowed so compaction bookkeeping cannot be
    interrupted by an observer.
    """
    try:
        engine = getattr(agent, "context_compressor", None)
    except Exception:
        logger.debug(
            "context engine lookup failed for compaction outcome", exc_info=True
        )
        return False
    if not engine_overrides_hook(engine, "on_compaction_outcome"):
        return False
    try:
        engine.on_compaction_outcome(outcome)
        return True
    except Exception:
        logger.debug(
            "context engine on_compaction_outcome hook failed", exc_info=True
        )
        return False


__all__ = [
    "CompactionOutcome",
    "ContextEngine",
    "MessageSummary",
    "TurnSnapshot",
    "build_compaction_outcome",
    "build_turn_snapshot",
    "engine_overrides_hook",
    "notify_compaction_outcome",
    "notify_turn_snapshot",
]
