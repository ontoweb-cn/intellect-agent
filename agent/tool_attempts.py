"""Durable tool-dispatch attempt markers (R-04).

Tool handler side effects and transcript persistence are two separate crash
points, so an attempt moves through two commit phases:

* **Before the handler runs**, an attempt row is written with
  ``status='started'``.  If the process dies while the handler is executing,
  the row remains ``started``: the outcome is unknown, and any retry advice
  must tell the user to check for side effects instead of blindly repeating
  the call.
* **When the handler returns**, :func:`finish_tool_attempt` is called with
  ``committed=False`` (the executor and the direct/nested dispatch gate do
  this).  The row becomes ``finished`` + outcome, but ``result_committed_at``
  stays ``NULL`` and the attempt id is added to an agent-level, thread-safe
  pending set.  The tool result message still lives only in memory until the
  turn's ``_flush_messages_to_session_db`` writes it; a crash in that window
  leaves a finished-uncommitted row that the unresolved query still returns,
  so the resume notice keeps warning that the outcome is unknown.
* **After the tool result messages are durably written**,
  :func:`commit_pending_tool_attempts` commits the pending attempt ids via
  ``commit_tool_attempts``.  Only attempts whose ``complete_tool_attempt``
  call actually succeeded are tracked.  A failed commit keeps the pending
  ids (warning only) so a later flush can retry; it never changes the turn
  result.  With no pending attempts this check costs no DB work.
* **Futures cancelled before they started** (concurrent batch interrupt /
  deadline) are marked ``finished`` with ``outcome='not_started'`` and
  committed immediately: they never ran and cannot have had side effects.
  Attempts whose handler was actually running when the batch was interrupted
  or timed out keep conservative semantics (finished-uncommitted when the
  handler returns; ``started`` if the process dies before it does).

Fail-closed on start: sessions without persistence (no ``_session_db`` or no
``session_id``) keep their previous behaviour — the handler runs and nothing
is recorded.  When the session IS persistent, a failed attempt write raises
``ToolAttemptWriteError``; callers must then NOT start the tool handler and
must return an explicit "tool not started" result instead, because without
the durable marker a crash mid-call would leave no trace that the handler
may have run.

Once the handler has run, finishing the attempt is best-effort: a failure
there is logged as a warning and never alters the completed tool result (the
worst case is a stale ``started`` row that triggers a conservative resume
notice).  Resume-note lookups are fail-open as well — advisory only, so
errors are logged and the note is skipped.

Direct dispatches: the tool executor activates a ContextVar carrying the
active agent/session and marks its own top-level ``handle_function_call`` as
managed.  ``model_tools.handle_function_call`` records/finishes attempts for
direct and nested calls (e.g. execute_code RPC threads) at its final dispatch
gate, skipping the already-recorded executor-managed call.  Without an active
agent/session context (e.g. the standalone MCP transport), no attempt is
recorded and legacy behaviour is preserved.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import json
import logging
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

# How many unresolved attempts a single resume notice names before it falls
# back to a count only.
_MAX_NOTE_NAMES = 5

# How many unresolved rows the resume notice fetches/marks.  The lookup asks
# for one extra row so truncation can be reported instead of silently dropping
# attempts beyond the DB's default limit (20).
_RESUME_NOTE_FETCH_LIMIT = 20

# Attributes stored on the agent object (AIAgent, SimpleNamespace, ...) for
# the thread-safe pending-commit set.  A single mutable store keeps creation
# atomic and avoids weakref/hash assumptions about agent objects.
_PENDING_ATTR = "_r04_pending_tool_attempts_state"
_PENDING_INIT_LOCK = threading.Lock()


@dataclass
class _PendingAttemptStore:
    """Agent-scoped pending commit state.

    ``entries`` maps attempt_id -> the SessionDB the attempt row lives in so
    delayed commits target the same database that recorded the attempt, even
    if the agent's session DB handle is later replaced.  ``lock`` guards
    ``entries``; ``commit_lock`` serializes snapshot/commit/removal so two
    flush paths cannot race, while worker threads may keep adding attempts.
    """

    lock: Any = field(default_factory=threading.Lock)
    commit_lock: Any = field(default_factory=threading.Lock)
    entries: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolAttemptContext:
    """Active agent/session scope for R-04 attempt recording.

    ``_session_db`` and ``session_id`` snapshot the persistence target so a
    direct/nested ``model_tools.handle_function_call`` (including execute_code
    RPC threads that inherit this context) records against the same session as
    the enclosing executor call.  ``managed_call`` is a one-shot marker set by
    the executor around its own top-level ``handle_function_call``; the central
    dispatch gate consumes it so nested calls still record while the already
    recorded top-level call is not duplicated.
    """

    agent: Any
    _session_db: Any
    session_id: Optional[str]
    managed_call: bool = False


_TOOL_ATTEMPT_CONTEXT: ContextVar[Optional[ToolAttemptContext]] = ContextVar(
    "tool_attempt_context", default=None
)


def get_tool_attempt_context() -> Optional[ToolAttemptContext]:
    """Return the active attempt context, or ``None`` outside executor scope."""
    return _TOOL_ATTEMPT_CONTEXT.get()


@contextmanager
def tool_attempt_context(agent: Any) -> Iterator[ToolAttemptContext]:
    """Activate attempt context for one executor call.

    ContextVars propagate through ``propagate_context_to_thread`` so worker
    threads and execute_code RPC threads spawned while this context is active
    can record attempts for direct tool dispatches.
    """
    ctx = ToolAttemptContext(
        agent=agent,
        _session_db=getattr(agent, "_session_db", None),
        session_id=getattr(agent, "session_id", None),
    )
    token = _TOOL_ATTEMPT_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _TOOL_ATTEMPT_CONTEXT.reset(token)


@contextmanager
def managed_tool_attempt_call() -> Iterator[None]:
    """Mark the upcoming top-level ``handle_function_call`` as executor-managed.

    No-op when no attempt context is active (for example a unit test calling
    ``invoke_tool`` directly), so legacy direct-call behaviour is unchanged.
    """
    ctx = _TOOL_ATTEMPT_CONTEXT.get()
    if ctx is None:
        yield
        return
    token = _TOOL_ATTEMPT_CONTEXT.set(replace(ctx, managed_call=True))
    try:
        yield
    finally:
        _TOOL_ATTEMPT_CONTEXT.reset(token)


@contextmanager
def consume_managed_tool_attempt_call() -> Iterator[bool]:
    """Consume the one-shot managed marker at the final dispatch gate.

    Yields ``True`` when the dispatch about to run is the executor-managed
    top-level call and must therefore skip central attempt recording.  While
    the handler executes, the managed bit is temporarily cleared so nested or
    direct calls (and RPC threads they spawn) record their own attempts; the
    marker is restored for the enclosing executor frame on exit.
    """
    ctx = _TOOL_ATTEMPT_CONTEXT.get()
    if ctx is None or not ctx.managed_call:
        yield False
        return
    token = _TOOL_ATTEMPT_CONTEXT.set(replace(ctx, managed_call=False))
    try:
        yield True
    finally:
        _TOOL_ATTEMPT_CONTEXT.reset(token)


class ToolAttemptWriteError(RuntimeError):
    """Raised when a persistent session cannot record an attempt row.

    This is a dispatch-blocking error: callers must not invoke the tool
    handler when it is raised.  The message is for logs only — tool-result
    text must stay generic and must not embed driver/DB error details.
    """


def format_attempt_write_failure(tool_name: str) -> str:
    """Return the tool-result JSON used when the attempt marker cannot be written.

    The handler never started, so the failure is explicitly framed as "tool
    not started".  Internal persistence details are deliberately omitted.
    """
    return json.dumps(
        {
            "error": (
                f"tool not started: attempt record failed for '{tool_name}'. "
                "The tool handler did not run; retry after session persistence recovers."
            )
        },
        ensure_ascii=False,
    )


def _resolve_attempt_agent(agent: Any) -> Any:
    """Return the underlying agent object for pending-commit storage."""
    if isinstance(agent, ToolAttemptContext):
        return agent.agent
    return agent


def _resolve_attempt_db(agent: Any) -> Any:
    """Return the SessionDB that recorded the attempt."""
    if isinstance(agent, ToolAttemptContext):
        return agent._session_db
    return getattr(agent, "_session_db", None)


def _get_pending_store(agent: Any, *, create: bool = False) -> Optional[_PendingAttemptStore]:
    """Return the agent's pending-commit store (optionally creating it)."""
    target = _resolve_attempt_agent(agent)
    if target is None:
        return None
    try:
        store = getattr(target, _PENDING_ATTR, None)
    except Exception:
        return None
    if isinstance(store, _PendingAttemptStore):
        return store
    if not create:
        return None
    with _PENDING_INIT_LOCK:
        try:
            store = getattr(target, _PENDING_ATTR, None)
        except Exception:
            return None
        if isinstance(store, _PendingAttemptStore):
            return store
        store = _PendingAttemptStore()
        try:
            setattr(target, _PENDING_ATTR, store)
        except Exception:
            return None
        return store


def _track_pending_attempt(agent: Any, db: Any, attempt_id: str) -> None:
    """Remember a finished-uncommitted attempt until its result is flushed."""
    if not attempt_id or db is None:
        return
    store = _get_pending_store(agent, create=True)
    if store is None:
        logger.warning(
            "tool attempt %s finished but pending commit cannot be tracked for this agent",
            attempt_id,
        )
        return
    with store.lock:
        store.entries[str(attempt_id)] = db


def get_pending_tool_attempt_ids(agent: Any) -> List[str]:
    """Return a snapshot of attempt ids awaiting result-commit for ``agent``."""
    store = _get_pending_store(agent, create=False)
    if store is None:
        return []
    with store.lock:
        return list(store.entries.keys())


def start_tool_attempt(agent: Any, tool_call_id: Optional[str], tool_name: str) -> Optional[str]:
    """Record that ``tool_name`` is about to be dispatched.

    Returns the attempt id, or ``None`` when the agent has no persistent
    session (no ``_session_db`` or no ``session_id``) — callers may then run
    the handler without recording, preserving the non-persistent behaviour.

    For a persistent session the write is fail-closed: if
    ``record_tool_attempt`` raises or yields a falsy attempt id, this raises
    :class:`ToolAttemptWriteError` and the caller must not start the handler.
    """
    db = getattr(agent, "_session_db", None)
    session_id = getattr(agent, "session_id", None)
    if db is None or not session_id:
        return None
    try:
        attempt_id = db.record_tool_attempt(session_id, tool_call_id, tool_name)
    except Exception as exc:
        logger.error(
            "tool attempt record failed for %s in session %s: %s",
            tool_name, session_id, exc,
        )
        raise ToolAttemptWriteError(
            f"attempt record failed for tool '{tool_name}'"
        ) from exc
    if not attempt_id:
        logger.error(
            "tool attempt record failed for %s in session %s: empty attempt id",
            tool_name, session_id,
        )
        raise ToolAttemptWriteError(
            f"attempt record failed for tool '{tool_name}': empty attempt id"
        )
    return attempt_id


def finish_tool_attempt(
    agent: Any,
    attempt_id: Optional[str],
    *,
    outcome: Optional[str] = None,
    committed: bool = True,
) -> None:
    """Mark an attempt finished; a no-op when nothing was recorded.

    ``committed=True`` (the default, kept for direct helper callers) marks the
    attempt finished and committed in one step.  Tool dispatch paths pass
    ``committed=False`` because the handler has returned but its result
    message has not been persisted yet: the row becomes finished-uncommitted
    and the attempt id is tracked in the agent's pending set so
    :func:`commit_pending_tool_attempts` can commit it after the transcript
    flush.

    Best-effort by design: the handler already returned, so a failure here
    only logs a warning and must never affect the completed tool result.
    Only a successful ``complete_tool_attempt`` is tracked for later commit
    (a failed finish leaves the row ``started``/unresolved, which is the safe
    conservative state).
    """
    if not attempt_id:
        return
    db = _resolve_attempt_db(agent)
    if db is None:
        return
    complete_kwargs: Dict[str, Any] = {"outcome": outcome}
    if not committed:
        complete_kwargs["committed"] = False
    try:
        ok = db.complete_tool_attempt(attempt_id, **complete_kwargs)
    except Exception as exc:
        logger.warning("tool attempt finish failed for %s: %s", attempt_id, exc)
        return
    if ok and not committed:
        _track_pending_attempt(agent, db, attempt_id)


def _commit_pending_tool_attempts_impl(agent: Any, *, db: Any = None) -> int:
    store = _get_pending_store(agent, create=False)
    if store is None:
        return 0
    # Fast path: nothing pending -> no DB access at all.
    if not store.entries:
        return 0
    total = 0
    with store.commit_lock:
        with store.lock:
            snapshot: List[Tuple[str, Any]] = list(store.entries.items())
        if not snapshot:
            return 0

        # Group by target DB object identity so each DB gets one
        # commit_tool_attempts call with its own attempt ids.
        groups: Dict[int, Tuple[Any, List[str]]] = {}
        for attempt_id, entry_db in snapshot:
            if db is not None and entry_db is not db:
                continue
            entry = groups.get(id(entry_db))
            if entry is None:
                entry = (entry_db, [])
                groups[id(entry_db)] = entry
            entry[1].append(attempt_id)

        for entry_db, attempt_ids in groups.values():
            if not attempt_ids:
                continue
            if entry_db is None:
                logger.warning(
                    "tool attempt commit skipped for %d attempt(s): no session DB",
                    len(attempt_ids),
                )
                continue
            try:
                result = entry_db.commit_tool_attempts(attempt_ids)
            except Exception as exc:
                logger.warning(
                    "tool attempt commit failed for %d attempt(s): %s",
                    len(attempt_ids), exc,
                )
                continue
            try:
                committed = int(result) if result is not None else 0
            except (TypeError, ValueError):
                committed = 0
            if committed < len(attempt_ids):
                logger.warning(
                    "tool attempt commit incomplete: %d of %d committed; retaining pending",
                    committed, len(attempt_ids),
                )
                continue
            with store.lock:
                for attempt_id in attempt_ids:
                    if store.entries.get(attempt_id) is entry_db:
                        del store.entries[attempt_id]
            total += committed
    return total


def commit_pending_tool_attempts(agent: Any, *, db: Any = None) -> int:
    """Commit finished-uncommitted attempts after tool results were persisted.

    Called by the session persistence path once tool result messages have
    been written successfully.  Returns the number of attempts committed.

    Never raises: a DB failure or exception keeps the pending entries so a
    later flush can retry, logs a warning, and leaves the turn result alone.
    When ``db`` is supplied (the flush target), only pending attempts recorded
    against that same DB are committed.  With nothing pending this is a cheap
    no-op with zero DB work.
    """
    try:
        return _commit_pending_tool_attempts_impl(agent, db=db)
    except Exception as exc:
        logger.warning("tool attempt commit failed: %s", exc)
        return 0


def format_unresolved_note(attempts: List[Dict[str, Any]], *, has_more: bool = False) -> str:
    """Build the resume-notice sentence for unresolved attempts.

    Both ``started`` rows (handler may still have been running at crash time)
    and ``finished`` rows whose result was never committed (handler returned
    but the tool result message never became durable) have an unknown
    outcome and are reported with the same warning.  ``has_more`` reports that
    the lookup hit its row limit and additional unresolved attempts remain.
    """
    if not attempts:
        return ""
    names = []
    for attempt in attempts:
        name = str(attempt.get("tool_name") or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        named = "one or more tool calls"
    elif len(names) <= _MAX_NOTE_NAMES:
        named = ", ".join(names)
    else:
        named = ", ".join(names[:_MAX_NOTE_NAMES]) + f", and {len(names) - _MAX_NOTE_NAMES} more"
    statuses = {
        str(attempt.get("status") or "") for attempt in attempts
        if isinstance(attempt, dict)
    }
    message = (
        f"A tool call may have started before the interruption ({named}); "
        "its outcome is unknown. Check what it changed before repeating any action."
    )
    if "finished" in statuses:
        message += " Some tool results may not have been saved."
    if has_more:
        message += " Additional unresolved tool calls remain and will be reported on a later resume."
    return message


def build_resume_tool_attempt_note(db: Any, session_id: Optional[str]) -> str:
    """Return and mark the one-shot unresolved-attempt note for a session.

    Fail-open: this note is advisory, so lookup/mark failures are logged and
    produce no note instead of breaking the resume path.  The DB lookup asks
    for one row beyond the notice limit so truncation is reported in the note
    instead of silently dropping attempts; only the rows actually included in
    the notice are marked notified (the rest can be reported on a later
    resume).
    """
    if db is None or not session_id:
        return ""
    try:
        attempts = db.list_unresolved_tool_attempts(
            session_id,
            only_unnotified=True,
            limit=_RESUME_NOTE_FETCH_LIMIT + 1,
        )
    except TypeError:
        # Backward-compatible fallback for minimal DB facades that predate the
        # ``limit`` keyword; truncation reporting degrades to the DB default.
        try:
            attempts = db.list_unresolved_tool_attempts(session_id, only_unnotified=True)
        except Exception as exc:
            logger.warning("unresolved tool attempt lookup failed for %s: %s", session_id, exc)
            return ""
    except Exception as exc:
        logger.warning("unresolved tool attempt lookup failed for %s: %s", session_id, exc)
        return ""
    if not attempts:
        return ""
    has_more = len(attempts) > _RESUME_NOTE_FETCH_LIMIT
    shown = attempts[:_RESUME_NOTE_FETCH_LIMIT]
    try:
        db.mark_tool_attempts_notified(
            [str(a.get("attempt_id")) for a in shown if a.get("attempt_id")]
        )
    except Exception as exc:
        logger.warning("tool attempt notification marker failed for %s: %s", session_id, exc)
    return format_unresolved_note(shown, has_more=has_more)


__all__ = [
    "ToolAttemptWriteError",
    "ToolAttemptContext",
    "build_resume_tool_attempt_note",
    "commit_pending_tool_attempts",
    "consume_managed_tool_attempt_call",
    "finish_tool_attempt",
    "format_attempt_write_failure",
    "format_unresolved_note",
    "get_pending_tool_attempt_ids",
    "get_tool_attempt_context",
    "managed_tool_attempt_call",
    "start_tool_attempt",
    "tool_attempt_context",
]
