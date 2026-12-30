"""R-04 attempt fail-closed and blocked-branch integration tests.

These tests drive the real ``execute_tool_calls_sequential`` and
``execute_tool_calls_concurrent`` dispatchers with real ``AIAgent`` instances
and a real temporary ``SessionDB``.  They pin these contracts:

* a persistent session records an attempt for every executed tool call and
  finishes it as uncommitted when the handler returns; the row stays
  unresolved (finished + result_committed_at NULL) until the tool result
  messages are flushed to the session DB, and only then is it committed
  (sequential and concurrent paths);
* when the attempt write fails, the tool handler is never started and the
  model receives a generic "tool not started" JSON result (no internals
  leaked), while sessions without persistence keep running unrecorded;
* calls blocked by plugin hooks, tool-loop guardrails, or a Tool Search
  blind-call probe never produce a ``tool_attempts`` row;
* unknown tools and malformed Tool Search bridge payloads are rejected by
  validation and leave no attempt row;
* futures cancelled before they started (concurrent interrupt / deadline)
  are closed as finished/not_started and committed immediately.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.tool_executor import (
    execute_tool_calls_concurrent,
    execute_tool_calls_sequential,
)
from agent.tool_attempts import (
    build_resume_tool_attempt_note,
    get_pending_tool_attempt_ids,
)


@pytest.fixture
def db(tmp_path):
    from intellect_state import SessionDB

    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


def _attempt_rows(db):
    conn = sqlite3.connect(str(db.db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT attempt_id, session_id, tool_call_id, tool_name, status, "
            "outcome, started_at, finished_at, result_committed_at FROM tool_attempts "
            "ORDER BY started_at, attempt_id"
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _make_agent(*tool_names: str, session_db=None, session_id=None, config=None):
    from run_agent import AIAgent

    tool_defs = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": f"{name} tool",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for name in tool_names
    ]
    with (
        patch("run_agent.get_tool_definitions", return_value=tool_defs),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("intellect_cli.config.load_config", return_value=config or {}),
        patch("run_agent.OpenAI"),
    ):
        agent = AIAgent(
            api_key="test-key-1234567890",
            base_url="https://openrouter.ai/api/v1",
            max_iterations=10,
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            session_db=session_db,
            session_id=session_id,
        )
    agent.client = MagicMock()
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent.tool_delay = 0
    agent.compression_enabled = False
    agent.save_trajectories = False
    return agent


def _tool_call(name: str, args: dict, call_id: str):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


def _hard_stop_config() -> dict:
    return {
        "tool_loop_guardrails": {
            "warnings_enabled": True,
            "hard_stop_enabled": True,
            "hard_stop_after": {
                "exact_failure": 2,
                "same_tool_failure": 8,
                "idempotent_no_progress": 5,
            },
        }
    }


def _seed_exact_failures(agent, tool_name: str, args: dict, count: int = 2) -> None:
    for _ in range(count):
        agent._tool_guardrails.after_call(
            tool_name,
            args,
            json.dumps({"error": "boom"}),
            failed=True,
        )


def _run_sequential(agent, tool_calls):
    messages = []
    execute_tool_calls_sequential(
        agent, SimpleNamespace(tool_calls=tool_calls), messages, "task-1",
    )
    return messages


def _run_concurrent(agent, tool_calls):
    messages = []
    execute_tool_calls_concurrent(
        agent, SimpleNamespace(tool_calls=tool_calls), messages, "task-1",
    )
    return messages


def _raising_write(*args, **kwargs):
    raise sqlite3.OperationalError("disk I/O error at /private/secret/state.db")


# ── Normal execution records and finishes an attempt ──────────────────────


def test_sequential_success_writes_and_finishes_attempt(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-ok")

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_called_once()
    assert len(messages) == 1
    assert messages[0]["tool_call_id"] == "call-ok"
    assert json.loads(messages[0]["content"]) == {"ok": True}

    rows = _attempt_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["session_id"] == "sess-r04"
    assert row["tool_call_id"] == "call-ok"
    assert row["tool_name"] == "read_file"
    assert row["status"] == "finished"
    assert row["outcome"] == "success"
    assert row["finished_at"] is not None
    # P2-12: handler returned, but its tool result message has not been flushed
    # to the session DB yet -> finished-uncommitted is still unresolved.
    assert row["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert [p["attempt_id"] for p in pending] == [row["attempt_id"]]
    assert pending[0]["status"] == "finished"
    assert get_pending_tool_attempt_ids(agent) == [row["attempt_id"]]

    # Flushing the tool result message commits the pending attempt.
    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert rows[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert get_pending_tool_attempt_ids(agent) == []


def test_concurrent_success_writes_and_finishes_attempt(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-ok")

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_concurrent(agent, [tc])

    handler.assert_called_once()
    assert len(messages) == 1
    assert messages[0]["tool_call_id"] == "call-ok"
    assert json.loads(messages[0]["content"]) == {"ok": True}
    assert agent._tool_worker_threads == set()

    rows = _attempt_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["session_id"] == "sess-r04"
    assert row["tool_call_id"] == "call-ok"
    assert row["tool_name"] == "read_file"
    assert row["status"] == "finished"
    assert row["outcome"] == "success"
    assert row["finished_at"] is not None
    assert row["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert [p["attempt_id"] for p in pending] == [row["attempt_id"]]
    assert pending[0]["status"] == "finished"

    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert rows[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert get_pending_tool_attempt_ids(agent) == []


# ── P2-12: crash window between handler return and result flush ───────────


def test_sequential_crash_window_before_flush_is_reported_on_resume(db):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    tc = _tool_call(
        "write_file", {"path": "x.txt", "content": "x"}, "call-crash-window",
    )
    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})):
        _run_sequential(agent, [tc])

    # Simulated crash right after the handler returned: no flush happened.
    rows = _attempt_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "finished"
    assert row["outcome"] == "success"
    assert row["result_committed_at"] is None
    assert get_pending_tool_attempt_ids(agent) == [row["attempt_id"]]

    # The recovery query still treats the result as unknown and the resume
    # note warns the user instead of implying a safe completion.
    note = build_resume_tool_attempt_note(db, "sess-r04")
    assert "write_file" in note
    assert "outcome is unknown" in note
    assert "may not have been saved" in note
    assert "before repeating any action" in note

    from agent.tool_attempts import commit_pending_tool_attempts

    assert commit_pending_tool_attempts(agent) == 1
    assert _attempt_rows(db)[0]["result_committed_at"] is not None


def test_flush_commits_pending_attempts_not_before(db, monkeypatch):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    commit_calls = []
    real_commit = db.commit_tool_attempts

    def _spy_commit(ids):
        commit_calls.append(list(ids))
        return real_commit(ids)

    monkeypatch.setattr(db, "commit_tool_attempts", _spy_commit)
    tc = _tool_call("read_file", {"path": "a.txt"}, "c-flush-spy")
    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})):
        messages = _run_sequential(agent, [tc])

    attempt_id = _attempt_rows(db)[0]["attempt_id"]
    assert commit_calls == []
    assert get_pending_tool_attempt_ids(agent) == [attempt_id]

    agent._flush_messages_to_session_db(messages)
    assert commit_calls == [[attempt_id]]
    assert _attempt_rows(db)[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_concurrent_flush_commits_all_pending_attempts(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    calls = [
        _tool_call("read_file", {"path": "a.txt"}, "c-batch-1"),
        _tool_call("read_file", {"path": "b.txt"}, "c-batch-2"),
    ]
    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})):
        messages = _run_concurrent(agent, calls)

    rows = _attempt_rows(db)
    assert len(rows) == 2
    assert all(row["status"] == "finished" for row in rows)
    assert all(row["result_committed_at"] is None for row in rows)
    unresolved = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in unresolved} == {row["attempt_id"] for row in rows}
    assert sorted(get_pending_tool_attempt_ids(agent)) == sorted(
        row["attempt_id"] for row in rows
    )

    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert get_pending_tool_attempt_ids(agent) == []


def test_flush_commit_failure_keeps_pending_and_retries_on_next_flush(db, monkeypatch, caplog):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    real_commit = db.commit_tool_attempts
    tc = _tool_call("read_file", {"path": "a.txt"}, "c-commit-fail")
    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})):
        messages = _run_sequential(agent, [tc])
    attempt_id = _attempt_rows(db)[0]["attempt_id"]

    def _raising_commit(_ids):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "commit_tool_attempts", _raising_commit)
    with caplog.at_level(logging.WARNING, logger="agent.tool_attempts"):
        # Flush itself must not raise and must not alter the tool result.
        agent._flush_messages_to_session_db(messages)
    assert "tool attempt commit failed" in caplog.text
    assert json.loads(messages[0]["content"]) == {"ok": True}
    assert agent._last_flushed_db_idx == len(messages)
    assert get_pending_tool_attempt_ids(agent) == [attempt_id]
    assert _attempt_rows(db)[0]["result_committed_at"] is None
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("sess-r04")] == [
        attempt_id,
    ]

    # Next flush (after commit recovers) retries and commits the pending row.
    monkeypatch.setattr(db, "commit_tool_attempts", real_commit)
    messages.append({"role": "assistant", "content": "done"})
    agent._flush_messages_to_session_db(messages)
    assert get_pending_tool_attempt_ids(agent) == []
    assert _attempt_rows(db)[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_flush_retries_pending_commit_without_new_messages(db, monkeypatch):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    real_commit = db.commit_tool_attempts
    tc = _tool_call("read_file", {"path": "a.txt"}, "c-commit-retry")
    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})):
        messages = _run_sequential(agent, [tc])
    assert len(get_pending_tool_attempt_ids(agent)) == 1

    def _raising_commit(_ids):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "commit_tool_attempts", _raising_commit)
    agent._flush_messages_to_session_db(messages)
    assert len(get_pending_tool_attempt_ids(agent)) == 1

    monkeypatch.setattr(db, "commit_tool_attempts", real_commit)
    # Same messages: nothing new to write, but the pending commit is retried.
    agent._flush_messages_to_session_db(messages)
    assert get_pending_tool_attempt_ids(agent) == []
    assert _attempt_rows(db)[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []


# ── Write failure is fail-closed: handler must not start ──────────────────


def test_sequential_attempt_write_failure_does_not_invoke_handler(db, monkeypatch):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    monkeypatch.setattr(db, "record_tool_attempt", _raising_write)
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-fail")

    with patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_not_called()
    assert len(messages) == 1
    assert messages[0]["tool_call_id"] == "call-fail"
    assert messages[0]["role"] == "tool"
    content = messages[0]["content"]
    payload = json.loads(content)
    error = payload["error"]
    assert "tool not started" in error
    assert "attempt record failed" in error
    assert "read_file" in error
    # Internal persistence details never reach the transcript.
    assert "disk I/O" not in content
    assert "private" not in content
    assert "OperationalError" not in content
    assert _attempt_rows(db) == []
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_concurrent_attempt_write_failure_skips_invoke_and_cleans_up_workers(db, monkeypatch):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    monkeypatch.setattr(db, "record_tool_attempt", _raising_write)
    calls = [
        _tool_call("read_file", {"path": "a.txt"}, "call-fail-1"),
        _tool_call("read_file", {"path": "b.txt"}, "call-fail-2"),
    ]

    with (
        patch.object(agent, "_invoke_tool") as invoke,
        patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler,
    ):
        messages = _run_concurrent(agent, calls)

    invoke.assert_not_called()
    handler.assert_not_called()
    assert [m["tool_call_id"] for m in messages] == ["call-fail-1", "call-fail-2"]
    for message in messages:
        content = message["content"]
        payload = json.loads(content)
        error = payload["error"]
        assert "tool not started" in error
        assert "attempt record failed" in error
        assert "disk I/O" not in content
        assert "private" not in content
        assert "thread did not return" not in content

    # Worker tid registration was torn down even though start_tool_attempt raised.
    assert agent._tool_worker_threads == set()
    assert _attempt_rows(db) == []


# ── Blocked branches never write attempts ─────────────────────────────────


def test_sequential_plugin_block_does_not_record_attempt(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("read_file", {"path": "blocked.txt"}, "c-plugin")

    with (
        patch(
            "intellect_cli.plugins.get_pre_tool_call_block_message",
            return_value="blocked by plugin policy",
        ),
        patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler,
    ):
        messages = _run_sequential(agent, [tc])

    handler.assert_not_called()
    assert _attempt_rows(db) == []
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert messages[0]["tool_call_id"] == "c-plugin"
    assert json.loads(messages[0]["content"]) == {"error": "blocked by plugin policy"}
    assert agent._tool_guardrails.before_call("read_file", {"path": "blocked.txt"}).action == "allow"


def test_concurrent_plugin_block_skips_attempt_for_blocked_call(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    blocked_args = {"path": "blocked.txt"}
    allowed_args = {"path": "allowed.txt"}
    calls = [
        _tool_call("read_file", blocked_args, "c-block"),
        _tool_call("read_file", allowed_args, "c-allow"),
    ]

    def _plugin_block(name, args, task_id=""):
        return "blocked by plugin policy" if args.get("path") == "blocked.txt" else None

    with (
        patch(
            "intellect_cli.plugins.get_pre_tool_call_block_message",
            side_effect=_plugin_block,
        ),
        patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler,
    ):
        messages = _run_concurrent(agent, calls)

    handler.assert_called_once()
    assert handler.call_args.args[:2] == ("read_file", allowed_args)
    assert [m["tool_call_id"] for m in messages] == ["c-block", "c-allow"]
    assert json.loads(messages[0]["content"]) == {"error": "blocked by plugin policy"}
    assert json.loads(messages[1]["content"]) == {"ok": True}

    rows = _attempt_rows(db)
    assert [row["tool_call_id"] for row in rows] == ["c-allow"]
    assert rows[0]["status"] == "finished"
    assert agent._tool_worker_threads == set()


def test_sequential_guardrail_block_does_not_record_attempt(db):
    agent = _make_agent(
        "read_file", session_db=db, session_id="sess-r04", config=_hard_stop_config(),
    )
    args = {"path": "same.txt"}
    _seed_exact_failures(agent, "read_file", args)
    tc = _tool_call("read_file", args, "c-guard")

    with patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_not_called()
    assert _attempt_rows(db) == []
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert messages[0]["tool_call_id"] == "c-guard"
    assert "repeated_exact_failure_block" in messages[0]["content"]


def test_concurrent_guardrail_block_skips_attempt_for_blocked_call(db):
    agent = _make_agent(
        "read_file", session_db=db, session_id="sess-r04", config=_hard_stop_config(),
    )
    blocked_args = {"path": "blocked.txt"}
    allowed_args = {"path": "allowed.txt"}
    _seed_exact_failures(agent, "read_file", blocked_args)
    calls = [
        _tool_call("read_file", blocked_args, "c-block"),
        _tool_call("read_file", allowed_args, "c-allow"),
    ]

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_concurrent(agent, calls)

    handler.assert_called_once()
    assert handler.call_args.args[:2] == ("read_file", allowed_args)
    assert [m["tool_call_id"] for m in messages] == ["c-block", "c-allow"]
    assert "repeated_exact_failure_block" in messages[0]["content"]
    assert json.loads(messages[1]["content"]) == {"ok": True}

    rows = _attempt_rows(db)
    assert [row["tool_call_id"] for row in rows] == ["c-allow"]
    assert rows[0]["status"] == "finished"
    assert agent._tool_worker_threads == set()


def _register_probe_tool(name: str) -> None:
    from tools.registry import registry

    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": "Probe attempt tool.",
            "parameters": {
                "type": "object",
                "properties": {"document_id": {"type": "string"}},
                "required": ["document_id"],
            },
        },
    }

    def _handler(args, task_id=None, **kwargs):
        return json.dumps({"ok": True, "invoked": True})

    registry.register(
        name=name,
        handler=_handler,
        schema=schema,
        toolset="probe-attempt",
    )


def test_sequential_tool_search_probe_does_not_record_attempt(db, monkeypatch):
    from agent import tool_executor as tool_executor_module
    from tools.registry import registry

    name = "probe_attempt_tool"
    _register_probe_tool(name)
    try:
        monkeypatch.setattr(
            tool_executor_module,
            "_tool_search_scoped_names",
            lambda agent: frozenset({name}),
        )
        agent = _make_agent(name, session_db=db, session_id="sess-r04")
        tc = _tool_call("tool_call", {"name": name, "arguments": {}}, "c-probe")

        with patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler:
            messages = _run_sequential(agent, [tc])

        handler.assert_not_called()
        assert _attempt_rows(db) == []
        assert messages[0]["tool_call_id"] == "c-probe"
        content = messages[0]["content"]
        assert "NOT invoked" in content
        assert "document_id" in content
    finally:
        registry.deregister(name)


def test_concurrent_tool_search_probe_does_not_record_attempt(db, monkeypatch):
    from agent import tool_executor as tool_executor_module
    from tools.registry import registry

    name = "probe_attempt_tool"
    _register_probe_tool(name)
    try:
        monkeypatch.setattr(
            tool_executor_module,
            "_tool_search_scoped_names",
            lambda agent: frozenset({name}),
        )
        agent = _make_agent(name, session_db=db, session_id="sess-r04")
        tc = _tool_call("tool_call", {"name": name, "arguments": {}}, "c-probe")

        with patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler:
            messages = _run_concurrent(agent, [tc])

        handler.assert_not_called()
        assert _attempt_rows(db) == []
        assert agent._tool_worker_threads == set()
        assert messages[0]["tool_call_id"] == "c-probe"
        assert "NOT invoked" in messages[0]["content"]
    finally:
        registry.deregister(name)


# ── Non-persistent sessions keep legacy execute-without-record behaviour ──


def test_sequential_without_session_db_runs_without_recording():
    agent = _make_agent("read_file", session_db=None, session_id="sess-r04")
    assert agent._session_db is None
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-legacy")

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_called_once()
    assert messages[0]["tool_call_id"] == "call-legacy"
    assert json.loads(messages[0]["content"]) == {"ok": True}


def test_concurrent_with_db_but_no_session_id_runs_without_recording(db):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    agent.session_id = ""
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-legacy")

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_concurrent(agent, [tc])

    handler.assert_called_once()
    assert messages[0]["tool_call_id"] == "call-legacy"
    assert json.loads(messages[0]["content"]) == {"ok": True}
    assert _attempt_rows(db) == []
    assert agent._tool_worker_threads == set()


# ── Finish is best-effort after the handler already ran ───────────────────


def test_sequential_finish_failure_keeps_completed_tool_result(db, monkeypatch):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")

    def _raising_complete(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "complete_tool_attempt", _raising_complete)
    tc = _tool_call("read_file", {"path": "a.txt"}, "call-finish-fail")

    with patch("run_agent.handle_function_call", return_value=json.dumps({"ok": True})) as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_called_once()
    assert json.loads(messages[0]["content"]) == {"ok": True}
    rows = _attempt_rows(db)
    assert len(rows) == 1
    assert rows[0]["status"] == "started"
    assert len(db.list_unresolved_tool_attempts("sess-r04")) == 1


# ── Attempt rows precede callbacks, checkpoints, activity and handler ─────


def _spy_attempt_lifecycle(db, monkeypatch, events):
    real_record = db.record_tool_attempt
    real_complete = db.complete_tool_attempt

    def _record(session_id, tool_call_id, tool_name, **kwargs):
        attempt_id = real_record(session_id, tool_call_id, tool_name, **kwargs)
        events.append(("attempt", tool_name, tool_call_id, attempt_id))
        return attempt_id

    def _complete(attempt_id, **kwargs):
        ok = real_complete(attempt_id, **kwargs)
        events.append(("finish", attempt_id, kwargs.get("outcome"), ok))
        return ok

    monkeypatch.setattr(db, "record_tool_attempt", _record)
    monkeypatch.setattr(db, "complete_tool_attempt", _complete)


def _first_event(events, *kinds):
    for index, event in enumerate(events):
        if event[0] in kinds:
            return index
    raise AssertionError(f"no {kinds} event in {events!r}")


def _enable_checkpoint_mgr(agent, tmp_path, events):
    checkpoint = MagicMock(enabled=True)
    checkpoint.get_working_dir_for_path.return_value = tmp_path
    checkpoint.ensure_checkpoint.side_effect = (
        lambda _work_dir, label: events.append(("checkpoint", label))
    )
    agent._checkpoint_mgr = checkpoint
    return checkpoint


def test_sequential_attempt_recorded_before_callbacks_checkpoint_and_activity(
    db, tmp_path, monkeypatch,
):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    events = []
    _spy_attempt_lifecycle(db, monkeypatch, events)
    checkpoint = _enable_checkpoint_mgr(agent, tmp_path, events)
    monkeypatch.setattr(
        agent, "_touch_activity", lambda desc: events.append(("activity", desc)),
    )
    agent.tool_progress_callback = (
        lambda event, *args, **kwargs: events.append(("progress", event))
    )
    agent.tool_start_callback = (
        lambda tool_call_id, name, args: events.append(("tool_start", name))
    )
    agent.tool_complete_callback = (
        lambda tool_call_id, name, args, result: events.append(("tool_complete", name))
    )

    def _fake_handler(name, args, task_id, **kwargs):
        events.append(("handler", name))
        return json.dumps({"ok": True})

    target = tmp_path / "ordered.txt"
    tc = _tool_call(
        "write_file", {"path": str(target), "content": "x"}, "c-order",
    )
    with patch("run_agent.handle_function_call", side_effect=_fake_handler):
        messages = _run_sequential(agent, [tc])

    attempt_idx = _first_event(events, "attempt")
    assert events[attempt_idx][1:] == ("write_file", "c-order", events[attempt_idx][3])
    assert attempt_idx < _first_event(events, "progress")
    assert attempt_idx < _first_event(events, "tool_start")
    assert attempt_idx < _first_event(events, "checkpoint")
    assert attempt_idx < _first_event(events, "handler")
    assert attempt_idx < _first_event(events, "activity")
    assert _first_event(events, "handler") < _first_event(events, "finish")
    assert checkpoint.ensure_checkpoint.call_count == 1
    assert json.loads(messages[0]["content"]) == {"ok": True}

    rows = _attempt_rows(db)
    assert len(rows) == 1
    assert rows[0]["tool_call_id"] == "c-order"
    assert rows[0]["status"] == "finished"
    assert rows[0]["outcome"] == "success"


def test_sequential_attempt_write_failure_skips_callbacks_checkpoint_and_activity(
    db, tmp_path, monkeypatch,
):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    agent._current_tool = "previous-tool"
    events = []
    checkpoint = _enable_checkpoint_mgr(agent, tmp_path, events)
    monkeypatch.setattr(
        agent, "_touch_activity", lambda desc: events.append(("activity", desc)),
    )
    agent.tool_progress_callback = (
        lambda event, *args, **kwargs: events.append(("progress", event))
    )
    agent.tool_start_callback = (
        lambda tool_call_id, name, args: events.append(("tool_start", name))
    )
    agent.tool_complete_callback = (
        lambda tool_call_id, name, args, result: events.append(("tool_complete", name))
    )
    monkeypatch.setattr(db, "record_tool_attempt", _raising_write)

    target = tmp_path / "no-checkpoint.txt"
    tc = _tool_call(
        "write_file", {"path": str(target), "content": "x"}, "c-no-side-effects",
    )
    with patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler:
        messages = _run_sequential(agent, [tc])

    handler.assert_not_called()
    assert events == []
    checkpoint.get_working_dir_for_path.assert_not_called()
    checkpoint.ensure_checkpoint.assert_not_called()
    assert agent._current_tool == "previous-tool"
    assert _attempt_rows(db) == []
    assert messages[0]["tool_call_id"] == "c-no-side-effects"
    content = messages[0]["content"]
    error = json.loads(content)["error"]
    assert "tool not started" in error
    assert "attempt record failed" in error
    assert "disk I/O" not in content
    assert "private" not in content


def test_concurrent_attempt_write_failure_skips_callbacks_checkpoint_and_activity(
    db, tmp_path, monkeypatch,
):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    agent._current_tool = "previous-tool"
    events = []
    checkpoint = _enable_checkpoint_mgr(agent, tmp_path, events)
    monkeypatch.setattr(
        agent, "_touch_activity", lambda desc: events.append(("activity", desc)),
    )
    agent.tool_progress_callback = (
        lambda event, *args, **kwargs: events.append(("progress", event))
    )
    agent.tool_start_callback = (
        lambda tool_call_id, name, args: events.append(("tool_start", name))
    )
    agent.tool_complete_callback = (
        lambda tool_call_id, name, args, result: events.append(("tool_complete", name))
    )
    monkeypatch.setattr(db, "record_tool_attempt", _raising_write)

    calls = [
        _tool_call(
            "write_file", {"path": str(tmp_path / "a.txt"), "content": "a"}, "c-fail-1",
        ),
        _tool_call(
            "write_file", {"path": str(tmp_path / "b.txt"), "content": "b"}, "c-fail-2",
        ),
    ]
    with (
        patch.object(agent, "_invoke_tool") as invoke,
        patch("run_agent.handle_function_call", return_value="SHOULD_NOT_RUN") as handler,
    ):
        messages = _run_concurrent(agent, calls)

    invoke.assert_not_called()
    handler.assert_not_called()
    assert events == []
    checkpoint.get_working_dir_for_path.assert_not_called()
    checkpoint.ensure_checkpoint.assert_not_called()
    assert agent._current_tool == "previous-tool"
    assert agent._tool_worker_threads == set()
    assert _attempt_rows(db) == []
    assert [m["tool_call_id"] for m in messages] == ["c-fail-1", "c-fail-2"]
    for message in messages:
        content = message["content"]
        error = json.loads(content)["error"]
        assert "tool not started" in error
        assert "attempt record failed" in error
        assert "disk I/O" not in content
        assert "private" not in content


def test_concurrent_attempts_recorded_before_callbacks_checkpoint_and_activity(
    db, tmp_path, monkeypatch,
):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    events = []
    _spy_attempt_lifecycle(db, monkeypatch, events)
    checkpoint = _enable_checkpoint_mgr(agent, tmp_path, events)
    monkeypatch.setattr(
        agent, "_touch_activity", lambda desc: events.append(("activity", desc)),
    )
    agent.tool_progress_callback = (
        lambda event, *args, **kwargs: events.append(("progress", event))
    )
    agent.tool_start_callback = (
        lambda tool_call_id, name, args: events.append(("tool_start", name))
    )
    agent.tool_complete_callback = (
        lambda tool_call_id, name, args, result: events.append(("tool_complete", name))
    )

    def _fake_handler(name, args, task_id, **kwargs):
        events.append(("handler", args["path"]))
        return json.dumps({"ok": True, "path": args["path"]})

    path_a = str(tmp_path / "a.txt")
    path_b = str(tmp_path / "b.txt")
    calls = [
        _tool_call("write_file", {"path": path_a, "content": "a"}, "c-batch-1"),
        _tool_call("write_file", {"path": path_b, "content": "b"}, "c-batch-2"),
    ]
    with patch("run_agent.handle_function_call", side_effect=_fake_handler):
        messages = _run_concurrent(agent, calls)

    attempts = [e for e in events if e[0] == "attempt"]
    assert len(attempts) == 2
    assert {e[1] for e in attempts} == {"write_file"}
    assert {e[2] for e in attempts} == {"c-batch-1", "c-batch-2"}
    first_other = _first_event(
        events, "checkpoint", "progress", "tool_start", "activity", "handler",
    )
    last_attempt = max(i for i, e in enumerate(events) if e[0] == "attempt")
    assert last_attempt < first_other
    assert checkpoint.ensure_checkpoint.call_count == 2
    assert agent._tool_worker_threads == set()
    assert [m["tool_call_id"] for m in messages] == ["c-batch-1", "c-batch-2"]
    assert [json.loads(m["content"])["path"] for m in messages] == [path_a, path_b]

    rows = _attempt_rows(db)
    assert sorted(row["tool_call_id"] for row in rows) == ["c-batch-1", "c-batch-2"]
    assert all(row["status"] == "finished" for row in rows)
    assert all(row["outcome"] == "success" for row in rows)


def test_concurrent_partial_attempt_write_failure_preserves_order_and_isolates_side_effects(
    db, tmp_path, monkeypatch,
):
    agent = _make_agent("write_file", session_db=db, session_id="sess-r04")
    events = []
    checkpoint = _enable_checkpoint_mgr(agent, tmp_path, events)
    monkeypatch.setattr(
        agent, "_touch_activity", lambda desc: events.append(("activity", desc)),
    )
    agent.tool_progress_callback = (
        lambda event, *args, **kwargs: events.append(("progress", event))
    )
    agent.tool_start_callback = (
        lambda tool_call_id, name, args: events.append(("tool_start", tool_call_id))
    )
    real_record = db.record_tool_attempt

    def _flaky_record(session_id, tool_call_id, tool_name, **kwargs):
        if tool_call_id == "c-fail":
            raise sqlite3.OperationalError("disk I/O error at /private/secret/state.db")
        return real_record(session_id, tool_call_id, tool_name, **kwargs)

    monkeypatch.setattr(db, "record_tool_attempt", _flaky_record)
    path_fail = str(tmp_path / "fail.txt")
    path_ok = str(tmp_path / "ok.txt")
    calls = [
        _tool_call("write_file", {"path": path_fail, "content": "x"}, "c-fail"),
        _tool_call("write_file", {"path": path_ok, "content": "y"}, "c-ok"),
    ]
    with patch(
        "run_agent.handle_function_call",
        return_value=json.dumps({"ok": True}),
    ) as handler:
        messages = _run_concurrent(agent, calls)

    handler.assert_called_once()
    assert handler.call_args.args[1] == {"path": path_ok, "content": "y"}
    checkpoint.get_working_dir_for_path.assert_called_once_with(path_ok)
    assert checkpoint.ensure_checkpoint.call_count == 1
    assert [e for e in events if e[0] == "progress"] == [
        ("progress", "tool.started"),
        ("progress", "tool.completed"),
    ]
    assert [e for e in events if e[0] == "tool_start"] == [("tool_start", "c-ok")]
    assert [m["tool_call_id"] for m in messages] == ["c-fail", "c-ok"]
    failed = json.loads(messages[0]["content"])
    assert "tool not started" in failed["error"]
    assert "attempt record failed" in failed["error"]
    assert "disk I/O" not in messages[0]["content"]
    assert json.loads(messages[1]["content"]) == {"ok": True}
    assert agent._tool_worker_threads == set()

    rows = _attempt_rows(db)
    assert [row["tool_call_id"] for row in rows] == ["c-ok"]
    assert rows[0]["status"] == "finished"
    assert rows[0]["outcome"] == "success"


# ── P3: validation failures leave no attempt row ──────────────────────────


@pytest.mark.parametrize("runner", [_run_sequential, _run_concurrent])
def test_unknown_tool_records_no_attempt(db, runner):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("r04_unknown_tool", {"x": 1}, "c-unknown")

    messages = runner(agent, [tc])

    assert len(messages) == 1
    payload = json.loads(messages[0]["content"])
    assert "Unknown tool" in payload["error"]
    assert _attempt_rows(db) == []
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert get_pending_tool_attempt_ids(agent) == []
    if runner is _run_concurrent:
        assert agent._tool_worker_threads == set()


@pytest.mark.parametrize("runner", [_run_sequential, _run_concurrent])
def test_malformed_tool_call_bridge_records_no_attempt(db, runner):
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("tool_call", {}, "c-malformed-bridge")

    messages = runner(agent, [tc])

    assert len(messages) == 1
    payload = json.loads(messages[0]["content"])
    assert "tool_call requires a 'name' argument" in payload["error"]
    assert _attempt_rows(db) == []
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    if runner is _run_concurrent:
        assert agent._tool_worker_threads == set()


# ── P3: cancelled-before-start futures are committed not_started ──────────


def _patch_fast_concurrent_wait(monkeypatch):
    """Shorten the concurrent executor's 5s poll so interrupt tests stay fast."""
    import agent.tool_executor as te

    real_wait = te.concurrent.futures.wait

    def _fast_wait(fs, timeout=None, return_when=te.concurrent.futures.ALL_COMPLETED):
        if timeout is not None:
            timeout = min(timeout, 0.05)
        return real_wait(fs, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(te.concurrent.futures, "wait", _fast_wait)


def test_concurrent_interrupt_marks_queued_attempt_not_started(db, monkeypatch):
    import threading
    import time
    import agent.tool_executor as te

    monkeypatch.setattr(te, "_MAX_TOOL_WORKERS", 1)
    _patch_fast_concurrent_wait(monkeypatch)

    agent = _make_agent("slow_tool", "queued_tool", session_db=db, session_id="sess-r04")
    slow_calls = []
    queued_calls = []
    slow_started = threading.Event()

    def _handler(name, args, task_id, **kwargs):
        if name == "slow_tool":
            slow_calls.append(dict(args))
            slow_started.set()
            # Trigger the interrupt from inside the only running tool so the
            # second future is still queued when the main loop cancels it.
            agent._interrupt_requested = True
            time.sleep(0.5)
            return json.dumps({"ok": True, "tool": "slow"})
        queued_calls.append(dict(args))
        return json.dumps({"ok": True, "tool": "queued"})

    calls = [
        _tool_call("slow_tool", {}, "c-slow"),
        _tool_call("queued_tool", {}, "c-queued"),
    ]
    with patch("run_agent.handle_function_call", side_effect=_handler):
        messages = _run_concurrent(agent, calls)

    assert slow_started.is_set()
    assert slow_calls == [{}]
    assert queued_calls == []
    assert agent._tool_worker_threads == set()
    by_call = {m["tool_call_id"]: m for m in messages}
    assert json.loads(by_call["c-slow"]["content"]) == {"ok": True, "tool": "slow"}
    assert "skipped due to user interrupt" in by_call["c-queued"]["content"]

    rows = {row["tool_call_id"]: row for row in _attempt_rows(db)}
    assert set(rows) == {"c-slow", "c-queued"}
    slow_row = rows["c-slow"]
    queued_row = rows["c-queued"]
    assert slow_row["status"] == "finished"
    assert slow_row["outcome"] == "success"
    assert slow_row["result_committed_at"] is None
    # The queued call never started: finished/not_started, committed at once,
    # so it must not show up as an unresolved "may have started" call.
    assert queued_row["status"] == "finished"
    assert queued_row["outcome"] == "not_started"
    assert queued_row["result_committed_at"] is not None
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("sess-r04")] == [
        slow_row["attempt_id"],
    ]
    assert get_pending_tool_attempt_ids(agent) == [slow_row["attempt_id"]]

    agent._flush_messages_to_session_db(messages)
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_concurrent_deadline_marks_queued_attempt_not_started(db, monkeypatch):
    import time
    import agent.tool_executor as te

    monkeypatch.setattr(te, "_MAX_TOOL_WORKERS", 1)
    monkeypatch.setattr(te, "_resolve_concurrent_batch_timeout", lambda: 0.02)
    _patch_fast_concurrent_wait(monkeypatch)

    agent = _make_agent("slow_tool", "queued_tool", session_db=db, session_id="sess-r04")
    calls_made = []

    def _handler(name, args, task_id, **kwargs):
        calls_made.append(name)
        if name == "slow_tool":
            time.sleep(0.5)
            return json.dumps({"ok": True, "tool": "slow"})
        return json.dumps({"ok": True, "tool": "queued"})

    calls = [
        _tool_call("slow_tool", {}, "c-slow-deadline"),
        _tool_call("queued_tool", {}, "c-queued-deadline"),
    ]
    with patch("run_agent.handle_function_call", side_effect=_handler):
        messages = _run_concurrent(agent, calls)

    assert calls_made == ["slow_tool"]
    assert agent._tool_worker_threads == set()
    by_call = {m["tool_call_id"]: m for m in messages}
    assert json.loads(by_call["c-slow-deadline"]["content"]) == {
        "ok": True, "tool": "slow",
    }
    assert "concurrent batch deadline" in by_call["c-queued-deadline"]["content"]
    assert "skipped due to user interrupt" not in by_call["c-queued-deadline"]["content"]

    rows = {row["tool_call_id"]: row for row in _attempt_rows(db)}
    slow_row = rows["c-slow-deadline"]
    queued_row = rows["c-queued-deadline"]
    assert slow_row["status"] == "finished"
    assert slow_row["outcome"] == "success"
    assert slow_row["result_committed_at"] is None
    assert queued_row["status"] == "finished"
    assert queued_row["outcome"] == "not_started"
    assert queued_row["result_committed_at"] is not None
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("sess-r04")] == [
        slow_row["attempt_id"],
    ]
    assert get_pending_tool_attempt_ids(agent) == [slow_row["attempt_id"]]


def test_concurrent_worker_base_exception_leaves_attempt_started(db):
    """A worker that dies before producing a result keeps conservative state."""
    agent = _make_agent("read_file", session_db=db, session_id="sess-r04")
    tc = _tool_call("read_file", {"path": "a.txt"}, "c-worker-crash")

    class _WorkerCrash(BaseException):
        pass

    with patch.object(agent, "_invoke_tool", side_effect=_WorkerCrash("boom")):
        messages = _run_concurrent(agent, [tc])

    assert len(messages) == 1
    assert "thread did not return a result" in messages[0]["content"]
    rows = _attempt_rows(db)
    assert len(rows) == 1
    row = rows[0]
    # The handler may have crashed mid-run: never finished, never committed.
    assert row["status"] == "started"
    assert row["outcome"] is None
    assert row["result_committed_at"] is None
    assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("sess-r04")] == [
        row["attempt_id"],
    ]
    assert get_pending_tool_attempt_ids(agent) == []

    # Flushing the synthetic "thread did not return" message must not commit
    # the attempt as if the handler had returned normally.
    agent._flush_messages_to_session_db(messages)
    assert len(db.list_unresolved_tool_attempts("sess-r04")) == 1
    assert _attempt_rows(db)[0]["result_committed_at"] is None
