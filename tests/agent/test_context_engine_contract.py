"""Contract tests for R-08: context-engine turn snapshots & compaction outcomes.

Covers:
  * Backward compatibility: the default ContextCompressor (and engines that
    do not implement the new hooks) keeps its existing behavior and pays no
    observability work.
  * TurnSnapshot: complete read-only summary, frozen/detached from live
    history, secret-redacted previews, no raw content/tool arguments.
  * CompactionOutcome: success, summary fallback, abort, exception, lock
    skip, no-op, trigger labels, token/message before-after accounting.
  * Fail-open hooks: engine hook exceptions never affect the turn or the
    compaction result (and never mask a compression exception).
  * Live wiring: conversation_loop emits one snapshot before every actual API
    request attempt in a turn — first emitted attempt phase='turn_start',
    every later attempt phase='api_call' — including inner retries and
    fallbacks (same ``api_call_number``, incremented ``attempt_number``) and
    tool-loop follow-ups (next ``api_call_number``, ``attempt_number=1``);
    hooks cannot mutate transcript or prompt-cache state and hook failures
    never disrupt retries.
  * Third-party engines: the handoff summary is resolved through the public
    ``get_last_compaction_summary()`` method with a safe fallback to the
    legacy ``_last_summary_text`` attribute.
  * Feasibility probe failures: non-fatal errors are recorded (redacted and
    bounded), reported on ``CompactionOutcome.feasibility_error``, and make
    the outcome ``success=False`` while compression still proceeds. ValueError
    hard rejections emit a failed outcome (with redacted
    ``failure_reason``/``feasibility_error``) before the ValueError propagates;
    observer/hook failures never mask the rejection.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest

from agent.context_compressor import ContextCompressor
from agent.context_engine import (
    CompactionOutcome,
    ContextEngine,
    MessageSummary,
    TurnSnapshot,
    build_compaction_outcome,
    build_turn_snapshot,
    engine_overrides_hook,
    notify_compaction_outcome,
    notify_turn_snapshot,
)
from agent.conversation_compression import (
    _resolve_compaction_summary,
    compress_context,
)


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class RecordingEngine(ContextEngine):
    """Custom engine that records the new read-only observability hooks."""

    def __init__(self):
        self.context_length = 10_000
        self.threshold_tokens = 5_000
        self.last_prompt_tokens = 1234
        self.last_completion_tokens = 56
        self.last_total_tokens = 1290
        self.compression_count = 0
        self.snapshots = []
        self.outcomes = []
        self.raise_on_snapshot = False
        self.raise_on_outcome = False
        self.compress_impl = None
        self._last_summary_error = None
        self._last_compress_aborted = False
        self._last_summary_fallback_used = False
        self._last_summary_dropped_count = 0
        self._last_summary_text = ""
        self._last_aux_model_failure_model = None
        self._last_aux_model_failure_error = None
        self._context_probed = False
        self._context_probe_persistable = False
        self.last_real_prompt_tokens = 0
        self.last_compression_rough_tokens = 0
        self.awaiting_real_usage_after_compression = False

    @property
    def name(self) -> str:
        return "recording"

    def update_from_response(self, usage):
        self.last_prompt_tokens = usage.get("prompt_tokens", 0)
        self.last_completion_tokens = usage.get("completion_tokens", 0)
        self.last_total_tokens = usage.get("total_tokens", 0)

    def should_compress(self, prompt_tokens=None) -> bool:
        return False

    def compress(self, messages, current_tokens=None, focus_topic=None, force=False):
        if self.compress_impl is not None:
            return self.compress_impl(messages, current_tokens, focus_topic, force)
        return messages

    def on_turn_snapshot(self, snapshot):
        self.snapshots.append(snapshot)
        if self.raise_on_snapshot:
            raise RuntimeError("snapshot observer exploded")

    def on_compaction_outcome(self, outcome):
        self.outcomes.append(outcome)
        if self.raise_on_outcome:
            raise RuntimeError("outcome observer exploded")


class RecordingCompressor(ContextCompressor):
    """Built-in compressor that also records the observability hooks."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.snapshots = []
        self.outcomes = []

    def on_turn_snapshot(self, snapshot):
        self.snapshots.append(snapshot)

    def on_compaction_outcome(self, outcome):
        self.outcomes.append(outcome)


class _FakeCompressionAgent:
    """Minimal agent surface needed by conversation_compression.compress_context."""

    def __init__(
        self,
        engine,
        *,
        session_id="sess-1",
        turn_count=2,
        session_db=None,
        feasibility_checked=True,
        feasibility_error=None,
    ):
        self.context_compressor = engine
        self.session_id = session_id
        self.model = "test-model"
        self.provider = "test-provider"
        self.api_mode = "chat_completions"
        self.platform = "cli"
        self.base_url = "http://localhost:1234/v1"
        self.api_key = "sk-test-key-1234567890"
        self.tools = []
        self.compression_enabled = True
        self._cached_system_prompt = "sys prompt"
        self._compression_feasibility_checked = feasibility_checked
        self._compression_feasibility_error = feasibility_error
        self._aux_compression_context_length_config = None
        self._custom_providers = []
        self._memory_manager = None
        self._rag_manager = None
        self._session_db = session_db
        self._user_turn_count = turn_count
        self._last_compression_summary_warning = None
        self._last_aux_fallback_warning_key = None
        self.log_prefix = ""
        self._todo_store = SimpleNamespace(format_for_injection=lambda: "")
        self.warnings = []
        self.statuses = []

    def _emit_status(self, message):
        self.statuses.append(message)

    def _emit_warning(self, message):
        self.warnings.append(message)

    def _vprint(self, *args, **kwargs):
        pass

    def _invalidate_system_prompt(self):
        pass

    def _build_system_prompt(self, system_message=None):
        return "sys prompt"

    def _current_main_runtime(self):
        return {
            "model": self.model,
            "provider": self.provider,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "api_mode": self.api_mode,
        }


class _BusyLockDB:
    """SessionDB stand-in whose compression lock is held by another path."""

    def try_acquire_compression_lock(self, session_id, holder):
        return False

    def get_compression_lock_holder(self, session_id):
        return "other-holder"


class _TrackingLockDB:
    """SessionDB stand-in that records compression-lock acquire/release."""

    def __init__(self):
        self.holder = None
        self.acquired = []
        self.released = []
        self.ended = []
        self.created = []

    def try_acquire_compression_lock(self, session_id, holder):
        if self.holder is not None:
            return False
        self.holder = holder
        self.acquired.append((session_id, holder))
        return True

    def get_compression_lock_holder(self, session_id):
        return self.holder

    def release_compression_lock(self, session_id, holder):
        self.released.append((session_id, holder))
        if self.holder == holder:
            self.holder = None

    # Minimal session-row API so compression session rotation completes.
    def get_session_title(self, session_id):
        return None

    def end_session(self, session_id, reason):
        self.ended.append((session_id, reason))

    def get_session(self, session_id):
        return None

    def create_session(self, **kwargs):
        self.created.append(kwargs)

    def get_next_title_in_lineage(self, title):
        return title

    def set_session_title(self, session_id, title):
        pass

    def update_system_prompt(self, session_id, prompt):
        pass


def _lock_agent(engine, lock_db):
    """Compression agent wired to a recording session DB lock."""
    agent = _FakeCompressionAgent(engine, session_db=lock_db)
    agent.commit_memory_session = lambda messages: None
    agent._session_init_model_config = {}
    agent._last_flushed_db_idx = 0
    return agent


class _LockObservingEngine(RecordingEngine):
    """Records whether the compression lock is still held in the outcome hook."""

    def __init__(self):
        super().__init__()
        self.lock_db = None
        self.lock_held_during_outcome = None

    def on_compaction_outcome(self, outcome):
        if self.lock_db is not None:
            self.lock_held_during_outcome = self.lock_db.holder is not None
        super().on_compaction_outcome(outcome)


class _RaisingPropertyEngine(RecordingEngine):
    """Third-party engine whose host-facing properties raise on read."""

    @property
    def compression_count(self):
        raise RuntimeError("compression_count property exploded")

    @compression_count.setter
    def compression_count(self, value):
        self._stored_compression_count = value

    @property
    def _last_compress_aborted(self):
        raise RuntimeError("_last_compress_aborted property exploded")

    @_last_compress_aborted.setter
    def _last_compress_aborted(self, value):
        self._stored_compress_aborted = value

    @property
    def _last_summary_error(self):
        raise RuntimeError("_last_summary_error property exploded")

    @_last_summary_error.setter
    def _last_summary_error(self, value):
        self._stored_summary_error = value

    @property
    def _last_summary_fallback_used(self):
        raise RuntimeError("_last_summary_fallback_used property exploded")

    @_last_summary_fallback_used.setter
    def _last_summary_fallback_used(self, value):
        self._stored_fallback_used = value

    @property
    def _last_summary_dropped_count(self):
        raise RuntimeError("_last_summary_dropped_count property exploded")

    @_last_summary_dropped_count.setter
    def _last_summary_dropped_count(self, value):
        self._stored_dropped_count = value


class _RaisingSummaryPropertyEngine(RecordingEngine):
    """Third-party engine whose public summary getter is a raising property."""

    @property
    def get_last_compaction_summary(self):
        raise RuntimeError("summary getter property exploded")


def _compression_messages():
    return [
        {"role": "system", "content": "sys prompt"},
        *[
            {
                "role": "user" if i % 2 == 0 else "assistant",
                "content": f"turn {i} " + ("x" * 200),
            }
            for i in range(12)
        ],
    ]


def _install_success(engine, summary="## Goal\nCompacted summary"):
    def _impl(messages, current_tokens, focus_topic, force):
        engine.compression_count += 1
        engine._last_summary_text = summary
        engine._last_summary_error = None
        engine._last_compress_aborted = False
        engine._last_summary_fallback_used = False
        engine._last_summary_dropped_count = 0
        return [
            messages[0],
            {"role": "user", "content": summary},
            messages[-1],
        ]

    engine.compress_impl = _impl


def _install_abort(engine, error="aux model unavailable"):
    def _impl(messages, current_tokens, focus_topic, force):
        engine._last_compress_aborted = True
        engine._last_summary_error = error
        engine._last_summary_text = ""
        engine._last_summary_fallback_used = False
        engine._last_summary_dropped_count = 0
        return messages

    engine.compress_impl = _impl


def _install_fallback(
    engine,
    *,
    error="summary model failed",
    dropped=4,
    summary="## Goal\nFallback marker",
):
    def _impl(messages, current_tokens, focus_topic, force):
        engine.compression_count += 1
        engine._last_compress_aborted = False
        engine._last_summary_error = error
        engine._last_summary_fallback_used = True
        engine._last_summary_dropped_count = dropped
        engine._last_summary_text = summary
        return [
            messages[0],
            {"role": "user", "content": summary},
            messages[-1],
        ]

    engine.compress_impl = _impl


def _install_exception(engine, exc):
    def _impl(messages, current_tokens, focus_topic, force):
        raise exc

    engine.compress_impl = _impl


def _install_raising_property_success(
    engine, summary="## Goal\nCompacted summary"
):
    """Success impl for _RaisingPropertyEngine (avoids reading its properties)."""

    def _impl(messages, current_tokens, focus_topic, force):
        engine._stored_compression_count = (
            getattr(engine, "_stored_compression_count", 0) + 1
        )
        engine._stored_summary_error = None
        engine._stored_compress_aborted = False
        engine._stored_fallback_used = False
        engine._stored_dropped_count = 0
        engine._last_summary_text = summary
        return [
            messages[0],
            {"role": "user", "content": summary},
            messages[-1],
        ]

    engine.compress_impl = _impl


def _snapshot_agent(engine=None):
    if engine is None:
        engine = SimpleNamespace(
            last_prompt_tokens=2500,
            last_completion_tokens=120,
            last_total_tokens=2620,
            context_length=10_000,
            threshold_tokens=5_000,
            compression_count=2,
        )
    return SimpleNamespace(
        session_id="sess-abc",
        model="gpt-test",
        provider="openai",
        api_mode="chat_completions",
        platform="cli",
        _user_turn_count=3,
        _cached_system_prompt="system prompt",
        tools=[{"name": "t1"}, {"name": "t2"}],
        context_compressor=engine,
    )


# ---------------------------------------------------------------------------
# Backward compatibility / default engine
# ---------------------------------------------------------------------------


def test_default_context_engine_hooks_are_noop():
    engine = ContextCompressor.__new__(ContextCompressor)
    outcome = CompactionOutcome(performed=True, session_id="s")
    assert engine.on_turn_snapshot(None) is None
    assert engine.on_compaction_outcome(outcome) is None
    assert engine_overrides_hook(engine, "on_turn_snapshot") is False
    assert engine_overrides_hook(engine, "on_compaction_outcome") is False


def test_default_engine_skips_observability_construction(monkeypatch):
    engine = ContextCompressor.__new__(ContextCompressor)
    agent = SimpleNamespace(
        context_compressor=engine, session_id="sess-1", _user_turn_count=1
    )

    def _must_not_build(*args, **kwargs):
        raise AssertionError("snapshot built for the default no-op engine")

    monkeypatch.setattr(
        "agent.context_engine.build_turn_snapshot", _must_not_build
    )
    assert (
        notify_turn_snapshot(
            agent, [{"role": "user", "content": "hi"}]
        )
        is None
    )
    outcome = CompactionOutcome(performed=True, session_id="sess-1")
    assert notify_compaction_outcome(agent, outcome) is False


def test_default_get_last_compaction_summary_reads_legacy_attribute():
    engine = ContextCompressor.__new__(ContextCompressor)
    # Missing attribute -> empty string, never raises.
    assert engine.get_last_compaction_summary() == ""
    engine._last_summary_text = "## Goal\nlegacy summary"
    assert engine.get_last_compaction_summary() == "## Goal\nlegacy summary"
    # Non-string legacy state is normalized to "".
    engine._last_summary_text = 123  # type: ignore[assignment]
    assert engine.get_last_compaction_summary() == ""


def test_duck_typed_engine_without_new_hooks_is_supported():
    class LegacyEngine:
        context_length = 1000
        threshold_tokens = 500
        last_prompt_tokens = 0
        compression_count = 0

        @property
        def name(self):
            return "legacy"

        def update_from_response(self, usage):
            pass

        def should_compress(self, prompt_tokens=None):
            return False

        def compress(self, messages, current_tokens=None):
            return messages

    engine = LegacyEngine()
    agent = SimpleNamespace(
        context_compressor=engine, session_id="s", _user_turn_count=1
    )
    assert engine_overrides_hook(engine, "on_turn_snapshot") is False
    assert notify_turn_snapshot(agent, []) is None
    assert (
        notify_compaction_outcome(
            agent, CompactionOutcome(performed=True, session_id="s")
        )
        is False
    )


def test_builtin_compressor_records_last_summary_for_outcome():
    comp = ContextCompressor(
        model="test", quiet_mode=True, config_context_length=200_000
    )
    comp._generate_summary = lambda turns, focus_topic=None: "## Goal\nKeep it short."
    messages = _compression_messages()
    out = comp.compress(messages, current_tokens=120_000)
    assert len(out) < len(messages)
    assert comp.compression_count == 1
    assert comp._last_summary_text == "## Goal\nKeep it short."


def test_builtin_compressor_noop_clears_last_summary_text():
    comp = ContextCompressor(
        model="test", quiet_mode=True, config_context_length=200_000
    )
    comp._last_summary_text = "stale summary"
    messages = [{"role": "user", "content": "hi"}]
    out = comp.compress(messages, current_tokens=100)
    assert out == messages
    assert comp.compression_count == 0
    assert comp._last_summary_text == ""


# ---------------------------------------------------------------------------
# TurnSnapshot: fields, immutability, secret safety
# ---------------------------------------------------------------------------


def test_turn_snapshot_fields_and_secret_redaction():
    secret = "sk-abcdefghijklmnop12345"
    messages = [
        {"role": "user", "content": f"please use {secret}"},
        {
            "role": "assistant",
            "content": "",
            "reasoning": "thinking",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"api_key": secret}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": f"result {secret}"},
        {"role": "assistant", "content": "done"},
    ]
    agent = _snapshot_agent()
    snap = build_turn_snapshot(
        agent,
        messages,
        turn_id="turn-1",
        task_id="task-9",
        user_message=f"please use {secret}",
        estimated_tokens=777,
    )

    assert isinstance(snap, TurnSnapshot)
    assert snap.turn_number == 3
    assert snap.session_id == "sess-abc"
    assert snap.phase == "turn_start"
    assert snap.api_call_number == 0
    assert snap.attempt_number == 0
    assert snap.turn_id == "turn-1"
    assert snap.task_id == "task-9"
    assert snap.model == "gpt-test"
    assert snap.provider == "openai"
    assert snap.api_mode == "chat_completions"
    assert snap.platform == "cli"
    assert snap.message_count == 4
    assert len(snap.messages) == 4
    assert all(isinstance(m, MessageSummary) for m in snap.messages)
    assert [m.role for m in snap.messages] == ["user", "assistant", "tool", "assistant"]
    assert snap.messages[1].tool_call_names == ("read_file",)
    assert snap.messages[1].has_reasoning is True
    assert snap.messages[1].content_chars == 0
    assert snap.messages[2].tool_call_id == "call_1"
    assert snap.user_message_chars == len(f"please use {secret}")
    assert snap.user_message_preview_truncated is False
    assert "sk-abc...2345" in snap.user_message_preview
    assert snap.estimated_tokens == 777
    assert snap.prompt_tokens == 2500
    assert snap.completion_tokens == 120
    assert snap.total_tokens == 2620
    assert snap.context_length == 10_000
    assert snap.threshold_tokens == 5_000
    assert snap.usage_percent == 25.0
    assert snap.compression_count == 2
    assert snap.tool_count == 2
    assert snap.captured_at

    serialized = json.dumps(snap.to_dict())
    assert secret not in serialized
    assert "read_file" in serialized
    assert "result sk-" not in serialized
    assert "api_key" not in serialized


def test_turn_snapshot_supports_api_call_phase_and_number():
    snap = build_turn_snapshot(
        _snapshot_agent(),
        [{"role": "user", "content": "hi"}],
        phase="api_call",
        api_call_number=2,
        attempt_number=3,
    )
    assert snap.phase == "api_call"
    assert snap.api_call_number == 2
    assert snap.attempt_number == 3
    assert snap.to_dict()["phase"] == "api_call"
    assert snap.to_dict()["api_call_number"] == 2
    assert snap.to_dict()["attempt_number"] == 3
    # Negative / invalid numbers normalize to 0 through the safe int path.
    snapped_negative = build_turn_snapshot(
        _snapshot_agent(),
        [{"role": "user", "content": "hi"}],
        phase="api_call",
        api_call_number=-3,
        attempt_number=-2,
    )
    assert snapped_negative.api_call_number == 0
    assert snapped_negative.attempt_number == 0


def test_turn_snapshot_is_frozen_and_detached_from_live_messages():
    engine = SimpleNamespace(
        last_prompt_tokens=0,
        last_completion_tokens=0,
        last_total_tokens=0,
        context_length=0,
        threshold_tokens=0,
        compression_count=0,
    )
    agent = _snapshot_agent(engine)
    messages = [{"role": "user", "content": "hello"}]
    snap = build_turn_snapshot(agent, messages)

    messages[0]["content"] = "mutated"
    messages.append({"role": "assistant", "content": "late"})

    assert snap.message_count == 1
    assert snap.messages[0].content_chars == 5
    assert isinstance(snap.messages, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.turn_number = 99
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.messages[0].role = "assistant"


def test_turn_snapshot_preview_truncation():
    long_text = ("word " * 200) + "sk-abcdefghijklmnop12345"
    snap = build_turn_snapshot(
        _snapshot_agent(), [{"role": "user", "content": long_text}]
    )
    assert snap.user_message_preview_truncated is True
    assert snap.user_message_preview.endswith("…")
    assert len(snap.user_message_preview) <= 161
    assert "sk-abcdefghijklmnop12345" not in snap.user_message_preview
    assert snap.user_message_chars == len(long_text)


def test_turn_snapshot_multimodal_and_negative_prompt_sentinel():
    engine = SimpleNamespace(
        last_prompt_tokens=-1,
        last_completion_tokens=0,
        last_total_tokens=0,
        context_length=0,
        threshold_tokens=0,
        compression_count=0,
    )
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,QUJDRA=="},
                },
            ],
        }
    ]
    snap = build_turn_snapshot(_snapshot_agent(engine), messages)
    assert snap.prompt_tokens == 0
    assert snap.usage_percent == 0.0
    assert snap.messages[0].content_chars == len("describe")
    assert "QUJDRA" not in json.dumps(snap.to_dict())


def test_turn_snapshot_redacts_current_user_message_even_when_injected():
    secret = "ghp_abcdefghijklmnopqrstuvwxyz012345"
    messages = [{"role": "user", "content": f"token {secret}"}]
    snap = build_turn_snapshot(
        _snapshot_agent(), messages, user_message=f"token {secret}"
    )
    assert secret not in snap.user_message_preview
    assert "ghp_ab...2345" in snap.user_message_preview


def test_turn_snapshot_redacts_and_bounds_tool_identifiers():
    secret = "sk-abcdefghijklmnop12345"
    long_id = "id_" + ("a" * 300)
    long_name = "n" * 300
    messages = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"call_{secret}",
                    "type": "function",
                    "function": {"name": secret, "arguments": "{}"},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                },
                {
                    "id": "call_3",
                    "type": "function",
                    "function": {"name": long_name, "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": secret, "content": "result"},
        {"role": "tool", "tool_call_id": f"call_{secret}", "content": "result"},
        {"role": "tool", "tool_call_id": "call_2", "content": "result"},
        {"role": "tool", "tool_call_id": long_id, "content": "result"},
    ]
    snap = build_turn_snapshot(_snapshot_agent(), messages)

    names = snap.messages[1].tool_call_names
    assert names[0] == "sk-abc...2345"
    assert names[1] == "read_file"
    assert len(names[2]) <= 80
    assert names[2] == "n" * 80
    # Tool call ids are redacted too — standalone, prefixed by "_", and plain.
    assert snap.messages[2].tool_call_id == "sk-abc...2345"
    assert snap.messages[3].tool_call_id == "call_sk-abc...2345"
    assert snap.messages[4].tool_call_id == "call_2"
    # Long ordinary ids are bounded without altering shorter ids.
    assert snap.messages[5].tool_call_id == long_id[:160]
    assert len(snap.messages[5].tool_call_id) == 160

    serialized = json.dumps(snap.to_dict())
    assert secret not in serialized
    assert "read_file" in serialized
    assert "call_2" in serialized


def test_turn_snapshot_defaults_when_engine_properties_raise():
    class _RaisingMetricsEngine:
        @property
        def last_prompt_tokens(self):
            raise RuntimeError("prompt tokens exploded")

        @property
        def context_length(self):
            raise RuntimeError("context length exploded")

        @property
        def threshold_tokens(self):
            raise RuntimeError("threshold exploded")

        @property
        def last_completion_tokens(self):
            raise RuntimeError("completion exploded")

        @property
        def last_total_tokens(self):
            raise RuntimeError("total exploded")

        @property
        def compression_count(self):
            raise RuntimeError("count exploded")

    snap = build_turn_snapshot(
        _snapshot_agent(_RaisingMetricsEngine()),
        [{"role": "user", "content": "hi"}],
    )
    assert snap.prompt_tokens == 0
    assert snap.context_length == 0
    assert snap.threshold_tokens == 0
    assert snap.completion_tokens == 0
    assert snap.total_tokens == 0
    assert snap.compression_count == 0
    assert snap.usage_percent == 0.0


# ---------------------------------------------------------------------------
# Snapshot delivery + fail-open hooks
# ---------------------------------------------------------------------------


def test_custom_engine_receives_snapshot_without_live_mutation():
    engine = RecordingEngine()
    agent = SimpleNamespace(
        context_compressor=engine,
        session_id="sess-9",
        model="m",
        provider="p",
        api_mode="chat_completions",
        platform="cli",
        _user_turn_count=4,
        _cached_system_prompt="sys",
        tools=[],
    )
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "yo"},
    ]
    snapshot = notify_turn_snapshot(
        agent, messages, turn_id="t1", task_id="task1", user_message="hi"
    )
    assert isinstance(snapshot, TurnSnapshot)
    assert engine.snapshots == [snapshot]
    assert snapshot.turn_number == 4
    assert snapshot.session_id == "sess-9"
    assert snapshot.message_count == 2
    assert snapshot.estimated_tokens > 0
    assert [m.role for m in snapshot.messages] == ["user", "assistant"]
    assert messages == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "yo"},
    ]


def test_snapshot_hook_exception_is_swallowed():
    engine = RecordingEngine()
    engine.raise_on_snapshot = True
    agent = SimpleNamespace(
        context_compressor=engine,
        session_id="sess-9",
        _user_turn_count=1,
        _cached_system_prompt="",
        tools=[],
    )
    messages = [{"role": "user", "content": "hi"}]
    snapshot = notify_turn_snapshot(agent, messages)
    assert snapshot is not None
    assert len(engine.snapshots) == 1
    assert messages == [{"role": "user", "content": "hi"}]


def test_snapshot_build_failure_is_swallowed(monkeypatch):
    engine = RecordingEngine()
    agent = SimpleNamespace(
        context_compressor=engine,
        session_id="sess-9",
        _user_turn_count=1,
        _cached_system_prompt="",
        tools=[],
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("snapshot build failed")

    monkeypatch.setattr("agent.context_engine.build_turn_snapshot", _boom)
    assert notify_turn_snapshot(agent, [{"role": "user", "content": "hi"}]) is None
    assert engine.snapshots == []


def test_notify_helpers_survive_raising_agent_lookup():
    class _RaisingAgent:
        @property
        def context_compressor(self):
            raise RuntimeError("agent engine lookup exploded")

    agent = _RaisingAgent()
    assert notify_turn_snapshot(agent, []) is None
    assert (
        notify_compaction_outcome(
            agent, CompactionOutcome(performed=True, session_id="s")
        )
        is False
    )


# ---------------------------------------------------------------------------
# CompactionOutcome via compress_context
# ---------------------------------------------------------------------------


def test_compress_context_reports_success_outcome():
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(engine)
    messages = _compression_messages()

    out, prompt = compress_context(
        agent,
        messages,
        "sys prompt",
        approx_tokens=1200,
        trigger="preflight",
    )
    assert len(out) == 3
    assert prompt == "sys prompt"
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert isinstance(outcome, CompactionOutcome)
    assert outcome.performed is True
    assert outcome.success is True
    assert outcome.trigger == "preflight"
    assert outcome.tokens_before == 1200
    assert 0 < outcome.tokens_after < outcome.tokens_before
    assert outcome.messages_before == len(messages)
    assert outcome.messages_after == len(out)
    assert outcome.summary == "## Goal\nCompacted summary"
    assert outcome.summary_chars == len("## Goal\nCompacted summary")
    assert outcome.summary_truncated is False
    assert outcome.failure_reason is None
    assert outcome.aborted is False
    assert outcome.fallback_used is False
    assert outcome.dropped_messages == 0
    assert outcome.compression_count == 1
    assert outcome.session_id == "sess-1"
    assert outcome.new_session_id == "sess-1"
    assert outcome.old_session_id is None
    assert outcome.turn_number == 2
    assert outcome.captured_at


def test_compaction_outcome_summary_is_redacted_and_bounded():
    engine = RecordingEngine()
    secret = "sk-abcdefghijklmnop12345"
    long_summary = f"## Goal\n{secret}\n" + ("y" * 2000)
    _install_success(engine, summary=long_summary)
    agent = _FakeCompressionAgent(engine)
    compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )
    outcome = engine.outcomes[0]
    assert secret not in outcome.summary
    assert "sk-abc...2345" in outcome.summary
    assert outcome.summary_chars == len(long_summary)
    assert outcome.summary_truncated is True
    assert len(outcome.summary) <= 1001


def test_compress_context_outcome_redacts_focus_topic():
    engine = RecordingEngine()
    secret = "sk-abcdefghijklmnop12345"
    _install_success(engine)
    agent = _FakeCompressionAgent(engine)
    compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        focus_topic=f"debug auth flow with {secret}",
        trigger="manual",
    )
    outcome = engine.outcomes[0]
    assert outcome.focus_topic is not None
    assert secret not in outcome.focus_topic
    assert "sk-abc...2345" in outcome.focus_topic
    assert outcome.trigger == "manual"
    assert outcome.to_dict()["focus_topic"] == outcome.focus_topic


class _PublicSummaryEngine(RecordingEngine):
    """Third-party engine exposing only the public summary getter contract."""

    def __init__(self, summary):
        super().__init__()
        self._public_summary = summary
        del self._last_summary_text

    def get_last_compaction_summary(self) -> str:
        return self._public_summary


def _install_public_summary_success(engine, summary):
    """Like _install_success but without touching ``_last_summary_text``."""

    def _impl(messages, current_tokens, focus_topic, force):
        engine.compression_count += 1
        engine._last_summary_error = None
        engine._last_compress_aborted = False
        engine._last_summary_fallback_used = False
        engine._last_summary_dropped_count = 0
        return [
            messages[0],
            {"role": "user", "content": summary},
            messages[-1],
        ]

    engine.compress_impl = _impl


def test_outcome_uses_public_summary_getter_for_third_party_engine():
    summary = "## Goal\nPublic engine summary"
    engine = _PublicSummaryEngine(summary)
    assert not hasattr(engine, "_last_summary_text")
    _install_public_summary_success(engine, summary)
    agent = _FakeCompressionAgent(engine)

    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    assert len(out) == 3
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is True
    assert outcome.summary == summary
    assert outcome.summary_chars == len(summary)
    assert outcome.summary_truncated is False


def test_public_summary_getter_output_is_redacted_and_bounded():
    secret = "sk-abcdefghijklmnop12345"
    summary = f"## Goal\n{secret}\n" + ("q" * 2000)
    engine = _PublicSummaryEngine(summary)
    _install_public_summary_success(engine, summary)
    agent = _FakeCompressionAgent(engine)

    compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    outcome = engine.outcomes[0]
    assert secret not in outcome.summary
    assert "sk-abc...2345" in outcome.summary
    assert outcome.summary_chars == len(summary)
    assert outcome.summary_truncated is True
    assert len(outcome.summary) <= 1001


class _FlakySummaryEngine(RecordingEngine):
    """Engine whose public summary getter is missing/raising/non-string."""

    def __init__(self, mode, fallback):
        super().__init__()
        self._summary_mode = mode
        self._last_summary_text = fallback
        if mode == "missing":
            self.get_last_compaction_summary = None  # type: ignore[assignment]

    def get_last_compaction_summary(self):
        if self._summary_mode == "raise":
            raise RuntimeError("summary getter exploded")
        if self._summary_mode == "nonstr":
            return {"summary": "not a string"}
        return self._last_summary_text


def test_outcome_summary_falls_back_to_legacy_attribute():
    for mode in ("missing", "raise", "nonstr"):
        engine = _FlakySummaryEngine(mode, "legacy fallback summary")
        _install_success(engine, summary="legacy fallback summary")
        agent = _FakeCompressionAgent(engine)
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="auto",
        )
        outcome = engine.outcomes[0]
        assert outcome.summary == "legacy fallback summary", mode
        assert outcome.summary_chars == len("legacy fallback summary"), mode


def test_outcome_summary_fallback_is_redacted_and_bounded():
    secret = "sk-abcdefghijklmnop12345"
    fallback = f"## Goal\n{secret}\n" + ("r" * 2000)
    for mode in ("raise", "nonstr"):
        engine = _FlakySummaryEngine(mode, fallback)
        _install_success(engine, summary=fallback)
        agent = _FakeCompressionAgent(engine)
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="auto",
        )
        outcome = engine.outcomes[0]
        assert secret not in outcome.summary, mode
        assert "sk-abc...2345" in outcome.summary, mode
        assert outcome.summary_chars == len(fallback), mode
        assert outcome.summary_truncated is True, mode
        assert len(outcome.summary) <= 1001, mode


def test_outcome_summary_is_empty_when_getter_and_legacy_both_invalid():
    for mode in ("raise", "nonstr"):
        engine = _FlakySummaryEngine(mode, "unused fallback")
        del engine._last_summary_text
        _install_public_summary_success(engine, "backing summary")
        agent = _FakeCompressionAgent(engine)
        out, _prompt = compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="auto",
        )
        assert len(out) == 3
        outcome = engine.outcomes[0]
        assert outcome.performed is True
        assert outcome.success is True
        assert outcome.summary == ""
        assert outcome.summary_chars == 0


def test_compress_context_reports_aborted_outcome():
    engine = RecordingEngine()
    _install_abort(engine, "aux model unavailable")
    agent = _FakeCompressionAgent(engine)
    messages = _compression_messages()
    out, prompt = compress_context(
        agent, messages, "sys prompt", approx_tokens=1200, trigger="auto"
    )
    assert out is messages
    assert prompt == "sys prompt"
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert outcome.failure_reason == "aux model unavailable"
    assert outcome.tokens_before == outcome.tokens_after == 1200
    assert outcome.messages_before == outcome.messages_after == len(messages)
    assert outcome.compression_count == 0
    assert agent.warnings  # existing user-facing warning still emitted


def test_compress_context_notifies_on_exception_and_reraises():
    engine = RecordingEngine()
    secret = "sk-abcdefghijklmnop12345"
    _install_exception(
        engine, RuntimeError(f"provider blew up with secret {secret}")
    )
    agent = _FakeCompressionAgent(engine)
    messages = _compression_messages()

    with pytest.raises(RuntimeError, match="provider blew up"):
        compress_context(
            agent, messages, "sys prompt",
            approx_tokens=1200, trigger="overflow",
        )

    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert outcome.trigger == "overflow"
    assert "RuntimeError" in outcome.failure_reason
    assert "provider blew up" in outcome.failure_reason
    assert secret not in outcome.failure_reason
    assert outcome.tokens_before == outcome.tokens_after == 1200
    assert outcome.messages_before == outcome.messages_after == len(messages)


def test_failed_outcome_hook_cannot_mask_compression_exception():
    engine = RecordingEngine()
    engine.raise_on_outcome = True
    _install_exception(engine, RuntimeError("original compression failure"))
    agent = _FakeCompressionAgent(engine)

    with pytest.raises(RuntimeError, match="original compression failure"):
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="overflow",
        )
    assert len(engine.outcomes) == 1


def test_compress_context_reports_summary_fallback_outcome():
    engine = RecordingEngine()
    _install_fallback(engine)
    agent = _FakeCompressionAgent(engine)
    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )
    assert len(out) == 3
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is False  # degraded: summary failed, fallback used
    assert outcome.aborted is False
    assert outcome.fallback_used is True
    assert outcome.dropped_messages == 4
    assert outcome.failure_reason == "summary model failed"
    assert outcome.summary == "## Goal\nFallback marker"
    assert outcome.trigger == "auto"


def test_compress_context_reports_noop_outcome():
    engine = RecordingEngine()  # default compress impl returns messages unchanged
    agent = _FakeCompressionAgent(engine)
    messages = _compression_messages()
    out, _prompt = compress_context(
        agent, messages, "sys prompt", approx_tokens=1200, trigger="preflight"
    )
    assert out is messages
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is False
    assert outcome.failure_reason is None
    assert outcome.messages_before == outcome.messages_after == len(messages)
    assert outcome.tokens_before == outcome.tokens_after == 1200


def test_compress_context_reports_lock_contention_failure():
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(engine, session_db=_BusyLockDB())
    messages = _compression_messages()
    out, _prompt = compress_context(
        agent, messages, "sys prompt", approx_tokens=1200, trigger="auto"
    )
    assert out is messages
    assert engine.compression_count == 0
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert "lock" in (outcome.failure_reason or "").lower()
    assert outcome.messages_after == len(messages)


def test_compress_context_outcome_hook_exception_does_not_break_success():
    engine = RecordingEngine()
    engine.raise_on_outcome = True
    _install_success(engine)
    agent = _FakeCompressionAgent(engine)
    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )
    assert len(out) == 3
    assert len(engine.outcomes) == 1


def test_lazy_feasibility_probe_failure_is_reported_in_outcome(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine, summary="## Goal\nCompacted summary")
    agent = _FakeCompressionAgent(engine, feasibility_checked=False)
    secret = "sk-abcdefghijklmnop12345"
    long_detail = (
        "feasibility probe failed with key " + secret + " " + ("x" * 2000)
    )

    def _raise_probe(*args, **kwargs):
        raise RuntimeError(long_detail)

    monkeypatch.setattr(
        "agent.auxiliary_client.get_text_auxiliary_client", _raise_probe
    )

    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    assert len(out) == 3
    assert agent._compression_feasibility_checked is True
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    # Compression ran and produced a compacted transcript, but the non-fatal
    # feasibility probe error makes the overall outcome unsuccessful.
    assert outcome.success is False
    assert outcome.feasibility_error is not None
    assert "RuntimeError" in outcome.feasibility_error
    assert "feasibility probe failed" in outcome.feasibility_error
    assert secret not in outcome.feasibility_error
    assert "sk-abc...2345" in outcome.feasibility_error
    assert len(outcome.feasibility_error) <= 500
    assert outcome.to_dict()["feasibility_error"] == outcome.feasibility_error
    # The sanitized marker also lives on the agent for subsequent outcomes.
    assert "RuntimeError" in (agent._compression_feasibility_error or "")
    assert secret not in (agent._compression_feasibility_error or "")


def test_lazy_feasibility_check_raise_is_nonfatal_and_reported(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(engine, feasibility_checked=False)
    secret = "sk-abcdefghijklmnop12345"

    def _boom(_agent):
        raise RuntimeError(f"custom feasibility boom {secret}")

    monkeypatch.setattr(
        "agent.conversation_compression.check_compression_model_feasibility",
        _boom,
    )

    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    assert len(out) == 3
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is False
    assert outcome.feasibility_error is not None
    assert "RuntimeError" in outcome.feasibility_error
    assert "custom feasibility boom" in outcome.feasibility_error
    assert secret not in outcome.feasibility_error
    assert "sk-abc...2345" in outcome.feasibility_error
    assert len(outcome.feasibility_error) <= 500


def test_lazy_feasibility_value_error_still_propagates(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(engine, feasibility_checked=False)
    secret = "sk-abcdefghijklmnop12345"
    long_detail = (
        f"auxiliary compression model too small with key {secret} "
        + ("q" * 2000)
    )

    def _reject(_agent):
        raise ValueError(long_detail)

    monkeypatch.setattr(
        "agent.conversation_compression.check_compression_model_feasibility",
        _reject,
    )
    messages = _compression_messages()
    original_messages = json.loads(json.dumps(messages))

    with pytest.raises(ValueError, match="too small"):
        compress_context(
            agent, messages, "sys prompt",
            approx_tokens=1200, trigger="auto",
        )

    # Hard rejection: still propagates after observers receive a failed
    # outcome; the probe is flagged so it is not retried and no compression
    # attempt ran.
    assert agent._compression_feasibility_checked is True
    assert len(engine.outcomes) == 1
    assert engine.compression_count == 0
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert outcome.trigger == "auto"
    assert outcome.failure_reason is not None
    assert "ValueError" in outcome.failure_reason
    assert "too small" in outcome.failure_reason
    assert secret not in outcome.failure_reason
    assert "sk-abc...2345" in outcome.failure_reason
    assert len(outcome.failure_reason) <= 500
    assert outcome.feasibility_error == outcome.failure_reason
    assert outcome.tokens_before == outcome.tokens_after == 1200
    assert outcome.messages_before == outcome.messages_after == len(messages)
    assert messages == original_messages
    assert outcome.summary == ""
    assert outcome.compression_count == 0
    assert outcome.old_session_id is None
    assert outcome.new_session_id is None
    assert outcome.to_dict()["feasibility_error"] == outcome.feasibility_error
    # Hard rejections are reported via the outcome, not persisted as a
    # non-fatal marker that could taint a later successful compaction.
    assert agent._compression_feasibility_error is None


def test_lazy_feasibility_value_error_hook_failure_does_not_mask(monkeypatch):
    engine = RecordingEngine()
    engine.raise_on_outcome = True
    _install_success(engine)
    agent = _FakeCompressionAgent(engine, feasibility_checked=False)

    def _reject(_agent):
        raise ValueError("hard feasibility rejection")

    monkeypatch.setattr(
        "agent.conversation_compression.check_compression_model_feasibility",
        _reject,
    )

    with pytest.raises(ValueError, match="hard feasibility rejection"):
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="auto",
        )

    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert "hard feasibility rejection" in (outcome.failure_reason or "")
    assert engine.compression_count == 0


def test_real_feasibility_hard_rejection_emits_outcome_before_raising(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(engine, feasibility_checked=False)
    mock_client = SimpleNamespace(
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-aux",
    )
    monkeypatch.setattr(
        "agent.auxiliary_client.get_text_auxiliary_client",
        lambda *a, **k: (mock_client, "tiny-aux-model"),
    )
    monkeypatch.setattr(
        "agent.auxiliary_client._resolve_task_provider_model",
        lambda *a, **k: ("auto", None, None, None, None),
    )
    monkeypatch.setattr(
        "agent.model_metadata.get_model_context_length",
        lambda *a, **k: 32_768,
    )

    with pytest.raises(ValueError, match="below the minimum"):
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, trigger="preflight",
        )

    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert outcome.trigger == "preflight"
    assert "ValueError" in (outcome.failure_reason or "")
    assert "tiny-aux-model" in (outcome.failure_reason or "")
    assert outcome.feasibility_error == outcome.failure_reason
    assert outcome.tokens_before == outcome.tokens_after == 1200
    assert outcome.messages_before == outcome.messages_after == 13
    assert agent._compression_feasibility_error is None
    assert engine.compression_count == 0


def test_previous_nonfatal_feasibility_error_carries_into_later_outcome():
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(
        engine,
        feasibility_checked=True,
        feasibility_error="RuntimeError: earlier probe failure",
    )

    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    assert len(out) == 3
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is False
    assert outcome.feasibility_error == "RuntimeError: earlier probe failure"


def test_feasibility_error_is_none_when_probe_succeeds(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    agent = _FakeCompressionAgent(
        engine, feasibility_checked=False, feasibility_error="stale error"
    )
    calls = []
    monkeypatch.setattr(
        "agent.conversation_compression.check_compression_model_feasibility",
        lambda a: calls.append(a),
    )

    out, _prompt = compress_context(
        agent, _compression_messages(), "sys prompt",
        approx_tokens=1200, trigger="auto",
    )

    assert len(out) == 3
    assert calls == [agent]
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is True
    assert outcome.feasibility_error is None
    assert "feasibility_error" in outcome.to_dict()
    assert outcome.to_dict()["feasibility_error"] is None


def test_compress_context_trigger_inference():
    cases = [
        ({"force": True}, "manual"),
        ({"focus_topic": "auth"}, "manual"),
        ({}, "auto"),
        ({"force": True, "trigger": "preflight"}, "preflight"),
    ]
    for kwargs, expected in cases:
        engine = RecordingEngine()
        _install_success(engine)
        agent = _FakeCompressionAgent(engine)
        compress_context(
            agent, _compression_messages(), "sys prompt",
            approx_tokens=1200, **kwargs,
        )
        assert engine.outcomes[0].trigger == expected, kwargs


def test_real_builtin_compressor_outcome_through_compress_context():
    engine = RecordingCompressor(
        model="test", quiet_mode=True, config_context_length=200_000
    )
    engine._generate_summary = (
        lambda turns, focus_topic=None: "## Goal\nKeep it short."
    )
    agent = _FakeCompressionAgent(engine)
    messages = _compression_messages()
    out, _prompt = compress_context(
        agent, messages, "sys prompt", approx_tokens=120_000, trigger="auto"
    )
    assert len(out) < len(messages)
    assert engine.compression_count == 1
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is True
    assert outcome.trigger == "auto"
    assert outcome.tokens_before == 120_000
    assert outcome.tokens_after < outcome.tokens_before
    assert "Keep it short." in outcome.summary
    assert outcome.summary_chars >= len("Keep it short.")
    assert outcome.session_id == "sess-1"


# ---------------------------------------------------------------------------
# Live conversation-loop wiring
# ---------------------------------------------------------------------------


def _text_response(content="ok", *, prompt_tokens=500, completion_tokens=10):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                index=0,
                message=SimpleNamespace(
                    role="assistant",
                    content=content,
                    tool_calls=None,
                    reasoning_content=None,
                ),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
        model="gpt-4o",
    )


def _tool_call_response(call_id="call_1", name="t"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                index=0,
                message=SimpleNamespace(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id=call_id,
                            type="function",
                            function=SimpleNamespace(
                                name=name, arguments="{}"
                            ),
                        )
                    ],
                    reasoning_content=None,
                ),
                finish_reason="tool_calls",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=500, completion_tokens=10, total_tokens=510
        ),
        model="gpt-4o",
    )


def _make_real_agent(
    monkeypatch,
    engine,
    *,
    responses=None,
    stub_tool_execution=False,
    max_iterations=2,
    api_max_retries=None,
    stub_fallback=False,
):
    import run_agent

    _responses = list(responses) if responses is not None else [_text_response()]

    # Keep agent construction fully offline/hermetic: the localhost base URL
    # would otherwise trigger Ollama/local-server context detection probes.
    monkeypatch.setattr(
        "agent.agent_init.query_ollama_num_ctx", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "agent.context_compressor.get_model_context_length",
        lambda *a, **k: 200_000,
    )
    monkeypatch.setattr(
        run_agent,
        "get_tool_definitions",
        lambda **kwargs: [
            {
                "type": "function",
                "function": {
                    "name": "t",
                    "description": "t",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
    )
    monkeypatch.setattr(run_agent, "check_toolset_requirements", lambda: {})

    class _TurnAgent(run_agent.AIAgent):
        def __init__(self, *args, **kwargs):
            kwargs.update(
                skip_context_files=True,
                skip_memory=True,
                max_iterations=max_iterations,
                quiet_mode=True,
            )
            super().__init__(*args, **kwargs)
            self.context_compressor = engine
            self._cleanup_task_resources = self._persist_session = lambda *a, **k: None
            self._save_trajectory = lambda *a, **k: None
            self._test_response_index = 0
            self._test_fallback_activated = False
            if api_max_retries is not None:
                self._api_max_retries = api_max_retries
            if stub_tool_execution:
                self._execute_tool_calls = self._test_execute_tool_calls
            if stub_fallback:
                self._try_activate_fallback = self._test_activate_fallback
                self._try_recover_primary_transport = lambda *a, **k: False

        def _test_execute_tool_calls(
            self,
            assistant_message,
            messages,
            effective_task_id,
            api_call_count=0,
        ):
            for tc in assistant_message.tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "name": tc.function.name,
                        "tool_call_id": tc.id,
                        "content": "tool result payload",
                    }
                )

        def _test_next_response(self, _api_kwargs=None):
            index = self._test_response_index
            self._test_response_index = index + 1
            if index < len(_responses):
                response = _responses[index]
            else:
                response = _responses[-1]
            if isinstance(response, BaseException):
                raise response
            return response

        def _test_activate_fallback(self, reason=None):
            if self._test_fallback_activated:
                return False
            self._test_fallback_activated = True
            self.model = "fallback-model"
            return True

        def run_conversation(
            self, msg, conversation_history=None, task_id=None
        ):
            self._interruptible_api_call = self._test_next_response
            self._disable_streaming = True
            return super().run_conversation(
                msg,
                conversation_history=conversation_history,
                task_id=task_id,
            )

    return _TurnAgent(
        model="test-model",
        api_key="test-key",
        base_url="http://localhost:1234/v1",
        provider="openrouter",
        api_mode="chat_completions",
    )


def test_run_conversation_emits_turn_start_snapshot_before_single_api_call(
    monkeypatch,
):
    engine = RecordingEngine()
    engine.last_prompt_tokens = 0
    engine.last_completion_tokens = 0
    engine.last_total_tokens = 0
    agent = _make_real_agent(monkeypatch, engine)
    secret = "sk-abcdefghijklmnop12345"

    result = agent.run_conversation(f"hi {secret}")
    assert result["final_response"] == "ok"
    assert result.get("completed") is True
    assert len(engine.snapshots) == 1
    snap = engine.snapshots[0]
    assert snap.turn_number == 1
    assert snap.session_id == agent.session_id
    assert snap.phase == "turn_start"
    assert snap.api_call_number == 1
    assert snap.attempt_number == 1
    assert snap.message_count == 1
    assert snap.messages[0].role == "user"
    # Snapshot is taken before the API call: response usage is not yet applied.
    assert snap.prompt_tokens == 0
    assert snap.context_length == engine.context_length
    assert snap.model == "test-model"
    assert snap.estimated_tokens > 0
    assert snap.user_message_preview
    assert secret not in json.dumps(snap.to_dict())
    # Existing update_from_response wiring still ran after the response.
    assert engine.last_prompt_tokens == 500

    # A raising snapshot hook must not break the next turn; prompt tokens now
    # reflect the previous response, proving per-turn state accumulates.
    engine.raise_on_snapshot = True
    result2 = agent.run_conversation("second")
    assert result2["final_response"] == "ok"
    assert len(engine.snapshots) == 2
    assert engine.snapshots[1].turn_number == 2
    assert engine.snapshots[1].phase == "turn_start"
    assert engine.snapshots[1].api_call_number == 1
    assert engine.snapshots[1].attempt_number == 1
    assert engine.snapshots[1].prompt_tokens == 500


def test_run_conversation_emits_snapshot_per_api_call_in_tool_loop(monkeypatch):
    engine = RecordingEngine()
    engine.last_prompt_tokens = 0
    engine.last_completion_tokens = 0
    engine.last_total_tokens = 0
    secret = "sk-abcdefghijklmnop12345"
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[_tool_call_response(), _text_response("finished")],
        stub_tool_execution=True,
        max_iterations=3,
    )

    result = agent.run_conversation(f"please call the tool {secret}")

    assert result["final_response"] == "finished"
    assert result.get("completed") is True
    assert len(engine.snapshots) == 2
    first, second = engine.snapshots

    assert first.phase == "turn_start"
    assert first.api_call_number == 1
    assert first.attempt_number == 1
    assert first.turn_number == 1
    assert first.message_count == 1
    assert [m.role for m in first.messages] == ["user"]
    # First snapshot precedes the first API call: usage not applied yet.
    assert first.prompt_tokens == 0

    # Second snapshot covers the follow-up API call after tool execution and
    # sees the appended assistant tool_calls + tool result messages.
    assert second.phase == "api_call"
    assert second.api_call_number == 2
    assert second.attempt_number == 1
    assert second.turn_number == first.turn_number == 1
    assert second.turn_id == first.turn_id
    assert second.message_count == 3
    assert second.message_count > first.message_count
    assert [m.role for m in second.messages] == ["user", "assistant", "tool"]
    assert second.messages[1].tool_call_names == ("t",)
    assert second.messages[2].tool_call_id == "call_1"
    # First response's usage is now visible on the engine.
    assert second.prompt_tokens == 500
    assert secret not in json.dumps([s.to_dict() for s in engine.snapshots])


def test_snapshot_hook_failure_does_not_break_tool_loop(monkeypatch):
    engine = RecordingEngine()
    engine.raise_on_snapshot = True
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[_tool_call_response(), _text_response("finished")],
        stub_tool_execution=True,
        max_iterations=3,
    )

    result = agent.run_conversation("go")

    assert result["final_response"] == "finished"
    assert [s.phase for s in engine.snapshots] == ["turn_start", "api_call"]
    assert [s.api_call_number for s in engine.snapshots] == [1, 2]
    assert [s.attempt_number for s in engine.snapshots] == [1, 1]
    assert engine.snapshots[1].message_count == 3


def test_run_conversation_emits_snapshot_per_retry_attempt(monkeypatch):
    engine = RecordingEngine()
    engine.last_prompt_tokens = 0
    engine.last_completion_tokens = 0
    engine.last_total_tokens = 0
    secret = "sk-abcdefghijklmnop12345"
    monkeypatch.setattr(
        "agent.conversation_loop.jittered_backoff", lambda *a, **k: 0
    )
    # A raising hook must not prevent the retry from happening.
    engine.raise_on_snapshot = True
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[
            RuntimeError(f"transient upstream failure {secret}"),
            _text_response("recovered"),
        ],
    )

    result = agent.run_conversation(f"retry please {secret}")

    assert result["final_response"] == "recovered"
    assert result.get("completed") is True
    assert len(engine.snapshots) == 2
    first, second = engine.snapshots
    assert first.phase == "turn_start"
    assert first.api_call_number == 1
    assert first.attempt_number == 1
    assert second.phase == "api_call"
    # Same outer API call, second actual request attempt.
    assert second.api_call_number == 1
    assert second.attempt_number == 2
    assert second.turn_number == first.turn_number == 1
    assert second.turn_id == first.turn_id
    assert second.message_count == first.message_count == 1
    assert secret not in json.dumps([s.to_dict() for s in engine.snapshots])


def test_run_conversation_emits_snapshot_per_fallback_attempt(monkeypatch):
    engine = RecordingEngine()
    engine.last_prompt_tokens = 0
    engine.last_completion_tokens = 0
    engine.last_total_tokens = 0
    monkeypatch.setattr(
        "agent.conversation_loop.jittered_backoff", lambda *a, **k: 0
    )
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[
            RuntimeError("primary provider unavailable"),
            _text_response("fallback answer"),
        ],
        api_max_retries=1,
        stub_fallback=True,
    )

    result = agent.run_conversation("fallback please")

    assert result["final_response"] == "fallback answer"
    assert result.get("completed") is True
    assert len(engine.snapshots) == 2
    first, second = engine.snapshots
    assert first.phase == "turn_start"
    assert first.api_call_number == 1
    assert first.attempt_number == 1
    assert first.model == "test-model"
    # Fallback is another actual request attempt of the same outer call.
    assert second.phase == "api_call"
    assert second.api_call_number == 1
    assert second.attempt_number == 2
    assert second.model == "fallback-model"


def test_snapshot_not_emitted_when_stale_giveup_guard_rejects(monkeypatch):
    engine = RecordingEngine()
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[_text_response("must not be requested")],
        api_max_retries=1,
    )
    monkeypatch.setattr(
        "agent.conversation_loop.jittered_backoff", lambda *a, **k: 0
    )
    # Cross-turn breaker tripped: every attempt is rejected at the helper
    # entry before touching the network.
    agent._consecutive_stale_streams = 5

    result = agent.run_conversation("hi")

    assert engine.snapshots == []
    assert result.get("failed") is True
    assert "consecutive stale" in result.get("error", "")
    assert agent._test_response_index == 0


def test_snapshot_not_emitted_when_interrupt_guard_rejects(monkeypatch):
    engine = RecordingEngine()
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[_text_response("must not be requested")],
    )

    def _request_interrupt(*_args, **_kwargs):
        agent._interrupt_requested = True

    # The interrupt lands after the loop's top-of-iteration check but before
    # the API helper entry guard.
    agent.step_callback = _request_interrupt

    result = agent.run_conversation("hi")

    assert engine.snapshots == []
    assert result.get("interrupted") is True
    assert agent._test_response_index == 0


def test_guard_rejections_do_not_advance_attempt_numbers_before_real_attempt(
    monkeypatch,
):
    engine = RecordingEngine()
    agent = _make_real_agent(
        monkeypatch,
        engine,
        responses=[_text_response("recovered")],
        api_max_retries=1,
    )
    monkeypatch.setattr(
        "agent.conversation_loop.jittered_backoff", lambda *a, **k: 0
    )
    agent._consecutive_stale_streams = 5
    agent._has_pending_fallback = lambda: True
    agent._try_recover_primary_transport = lambda *a, **k: False

    def _activate_fallback(reason=None):
        # Mirrors the real fallback activation: a provider swap resets the
        # cross-turn stale streak, so the next attempt really runs.
        agent._consecutive_stale_streams = 0
        agent.model = "fallback-model"
        return True

    agent._try_activate_fallback = _activate_fallback

    result = agent.run_conversation("retry after fallback")

    assert result["final_response"] == "recovered"
    assert result.get("completed") is True
    assert len(engine.snapshots) == 1
    snap = engine.snapshots[0]
    # The rejected guard attempt did not consume phase/attempt numbering.
    assert snap.phase == "turn_start"
    assert snap.api_call_number == 1
    assert snap.attempt_number == 1
    assert snap.model == "fallback-model"
    assert agent._test_response_index == 1


def test_build_compaction_outcome_direct_failure_defaults():
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(compression_count=0),
        session_id="sess-x",
        _user_turn_count=5,
    )
    outcome = build_compaction_outcome(
        agent,
        performed=False,
        trigger="auto",
        tokens_before=100,
        tokens_after=100,
        failure_reason="boom",
        aborted=True,
    )
    assert outcome.performed is False
    assert outcome.success is False
    assert outcome.aborted is True
    assert outcome.failure_reason == "boom"
    assert outcome.feasibility_error is None
    assert outcome.session_id == "sess-x"
    assert outcome.turn_number == 5
    serialized = outcome.to_dict()
    assert serialized["trigger"] == "auto"
    assert serialized["feasibility_error"] is None


def test_build_compaction_outcome_redacts_and_bounds_feasibility_error():
    secret = "sk-abcdefghijklmnop12345"
    raw_error = f"RuntimeError: probe failed with {secret} " + ("z" * 2000)
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(compression_count=0),
        session_id="sess-x",
        _user_turn_count=1,
    )
    outcome = build_compaction_outcome(
        agent,
        performed=True,
        session_id="sess-x",
        feasibility_error=raw_error,
    )
    assert outcome.performed is True
    assert outcome.success is False
    assert outcome.feasibility_error is not None
    assert "RuntimeError" in outcome.feasibility_error
    assert "probe failed" in outcome.feasibility_error
    assert secret not in outcome.feasibility_error
    assert "sk-abc...2345" in outcome.feasibility_error
    assert len(outcome.feasibility_error) <= 500
    assert outcome.to_dict()["feasibility_error"] == outcome.feasibility_error


def test_build_compaction_outcome_success_requires_no_feasibility_error():
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(compression_count=1),
        session_id="sess-x",
        _user_turn_count=1,
    )
    common = dict(
        performed=True,
        session_id="sess-x",
        tokens_before=100,
        tokens_after=20,
        messages_before=10,
        messages_after=4,
    )
    clean = build_compaction_outcome(agent, **common)
    assert clean.performed is True
    assert clean.success is True
    assert clean.feasibility_error is None

    probe_failed = build_compaction_outcome(
        agent,
        **common,
        feasibility_error="RuntimeError: probe failed",
    )
    assert probe_failed.performed is True
    assert probe_failed.success is False
    assert probe_failed.failure_reason is None
    assert probe_failed.aborted is False
    assert probe_failed.feasibility_error == "RuntimeError: probe failed"

    # Other degradation paths still force success=False while performed stays
    # true (summary fallback / abort) independent of feasibility_error.
    fallback = build_compaction_outcome(
        agent,
        **common,
        failure_reason="summary model failed",
        fallback_used=True,
    )
    assert fallback.performed is True
    assert fallback.success is False


def test_build_compaction_outcome_fallback_used_forces_success_false():
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(compression_count=1),
        session_id="sess-x",
        _user_turn_count=1,
    )
    outcome = build_compaction_outcome(
        agent,
        performed=True,
        session_id="sess-x",
        tokens_before=100,
        tokens_after=20,
        messages_before=10,
        messages_after=4,
        fallback_used=True,
    )
    assert outcome.performed is True
    assert outcome.fallback_used is True
    assert outcome.aborted is False
    assert outcome.failure_reason is None
    assert outcome.feasibility_error is None
    assert outcome.success is False


def test_build_compaction_outcome_focus_topic_is_redacted_and_bounded():
    secret = "sk-abcdefghijklmnop12345"
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(compression_count=1),
        session_id="sess-x",
        _user_turn_count=1,
    )
    common = dict(
        performed=True,
        session_id="sess-x",
        tokens_before=100,
        tokens_after=20,
        messages_before=10,
        messages_after=4,
    )
    plain = build_compaction_outcome(agent, **common, focus_topic="auth flow")
    assert plain.focus_topic == "auth flow"
    none = build_compaction_outcome(agent, **common)
    assert none.focus_topic is None

    raw = f"debug {secret} " + ("z" * 1000)
    secret_outcome = build_compaction_outcome(
        agent, **common, focus_topic=raw
    )
    assert secret not in (secret_outcome.focus_topic or "")
    assert "sk-abc...2345" in secret_outcome.focus_topic
    assert len(secret_outcome.focus_topic) <= 500
    assert secret_outcome.to_dict()["focus_topic"] == secret_outcome.focus_topic


def test_resolve_compaction_summary_survives_raising_attribute_lookup():
    class _RaisingGetterProperty:
        @property
        def get_last_compaction_summary(self):
            raise RuntimeError("property lookup exploded")

        _last_summary_text = "legacy summary"

    assert (
        _resolve_compaction_summary(_RaisingGetterProperty())
        == "legacy summary"
    )

    class _RaisingEverything:
        @property
        def get_last_compaction_summary(self):
            raise RuntimeError("property lookup exploded")

        def __getattr__(self, name):
            raise RuntimeError(f"{name} lookup exploded")

    assert _resolve_compaction_summary(_RaisingEverything()) == ""


def test_compression_lock_released_before_success_outcome_hook():
    engine = _LockObservingEngine()
    _install_success(engine)
    lock_db = _TrackingLockDB()
    engine.lock_db = lock_db
    agent = _lock_agent(engine, lock_db)

    out, prompt = compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert len(out) == 3
    assert prompt == "sys prompt"
    assert lock_db.holder is None
    assert len(lock_db.acquired) == 1
    assert len(lock_db.released) == 1
    assert lock_db.acquired[0] == lock_db.released[0]
    assert lock_db.acquired[0][0] == "sess-1"
    # The outcome hook runs only after the lock is released, so a slow
    # observer cannot extend lock occupancy.
    assert engine.lock_held_during_outcome is False
    assert len(engine.outcomes) == 1
    assert engine.outcomes[0].success is True
    assert agent.session_id != "sess-1"


def test_compression_lock_released_when_outcome_hook_raises():
    engine = RecordingEngine()
    engine.raise_on_outcome = True
    _install_success(engine)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    out, _prompt = compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert len(out) == 3
    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    assert len(engine.outcomes) == 1


def test_outcome_build_failure_does_not_break_success_or_leak_lock(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    def _boom(*args, **kwargs):
        raise RuntimeError("outcome build exploded")

    monkeypatch.setattr(
        "agent.conversation_compression.build_compaction_outcome", _boom
    )

    out, prompt = compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert len(out) == 3
    assert prompt == "sys prompt"
    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    assert engine.outcomes == []


def test_compression_lock_released_before_aborted_outcome_hook():
    engine = _LockObservingEngine()
    _install_abort(engine, "aux model unavailable")
    lock_db = _TrackingLockDB()
    engine.lock_db = lock_db
    agent = _lock_agent(engine, lock_db)
    messages = _compression_messages()

    out, prompt = compress_context(
        agent,
        messages,
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert out is messages
    assert prompt == "sys prompt"
    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    assert engine.lock_held_during_outcome is False
    assert len(engine.outcomes) == 1
    assert engine.outcomes[0].aborted is True
    assert engine.outcomes[0].success is False


def test_compression_lock_released_when_engine_properties_raise():
    engine = _RaisingPropertyEngine()
    _install_raising_property_success(engine)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    out, prompt = compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert len(out) == 3
    assert prompt == "sys prompt"
    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    # Outcome construction/hook still ran with safe defaults; broken
    # properties did not suppress the result or block the lock.
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is True
    assert outcome.success is True
    assert outcome.failure_reason is None
    assert outcome.fallback_used is False
    assert outcome.summary == "## Goal\nCompacted summary"


def test_compression_lock_released_when_summary_getter_property_raises():
    engine = _RaisingSummaryPropertyEngine()
    summary = "## Goal\nLegacy summary fallback"
    _install_success(engine, summary=summary)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    out, _prompt = compress_context(
        agent,
        _compression_messages(),
        "sys prompt",
        approx_tokens=1200,
        trigger="auto",
    )

    assert len(out) == 3
    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    outcome = engine.outcomes[0]
    assert outcome.summary == summary
    assert outcome.performed is True
    assert outcome.success is True


def test_compression_lock_released_on_unexpected_post_rotation_exception():
    engine = RecordingEngine()
    _install_success(engine)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    def _boom():
        raise RuntimeError("todo snapshot exploded")

    agent._todo_store = SimpleNamespace(format_for_injection=_boom)

    with pytest.raises(RuntimeError, match="todo snapshot exploded"):
        compress_context(
            agent,
            _compression_messages(),
            "sys prompt",
            approx_tokens=1200,
            trigger="auto",
        )

    assert lock_db.holder is None
    assert len(lock_db.released) == 1


def test_compression_exception_releases_lock_and_propagates_value_error():
    engine = RecordingEngine()
    _install_exception(engine, ValueError("compression value error"))
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)

    with pytest.raises(ValueError, match="compression value error"):
        compress_context(
            agent,
            _compression_messages(),
            "sys prompt",
            approx_tokens=1200,
            trigger="overflow",
        )

    assert lock_db.holder is None
    assert len(lock_db.released) == 1
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.success is False
    assert "ValueError" in (outcome.failure_reason or "")
    assert "compression value error" in (outcome.failure_reason or "")


def test_feasibility_value_error_not_masked_and_no_lock_acquired(monkeypatch):
    engine = RecordingEngine()
    _install_success(engine)
    lock_db = _TrackingLockDB()
    agent = _lock_agent(engine, lock_db)
    agent._compression_feasibility_checked = False

    def _reject(_agent):
        raise ValueError("aux model below minimum")

    monkeypatch.setattr(
        "agent.conversation_compression.check_compression_model_feasibility",
        _reject,
    )

    with pytest.raises(ValueError, match="aux model below minimum"):
        compress_context(
            agent,
            _compression_messages(),
            "sys prompt",
            approx_tokens=1200,
            trigger="auto",
        )

    assert lock_db.acquired == []
    assert lock_db.holder is None
    assert lock_db.released == []
    assert len(engine.outcomes) == 1
    outcome = engine.outcomes[0]
    assert outcome.performed is False
    assert outcome.aborted is True
    assert outcome.success is False
    assert "aux model below minimum" in (outcome.failure_reason or "")
