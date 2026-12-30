"""R-04 attempt coverage for direct/nested tool dispatches.

``model_tools.handle_function_call`` is a second dispatch entry point used by
execute_code RPC threads and by handlers that invoke tools directly.  These
tests exercise that entry point inside a real executor context:

* direct/nested calls record and finish their own attempt row (real inner tool
  name, no duplicate for the executor-managed outer call);
* a nested attempt write failure is fail-closed and the inner handler never
  runs;
* plugin-blocked, validation-failing and Tool Search probe-failing direct
  calls write no attempt, while a successful Tool Search unwrap records the
  underlying tool exactly once;
* real ``execute_code`` local RPC propagation: embedded calls record attempts
  in the RPC thread via ``propagate_context_to_thread``;
* outside any agent/session context (e.g. standalone MCP transport),
  ``handle_function_call`` keeps legacy unrecorded behaviour.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.tool_executor import (
    execute_tool_calls_concurrent,
    execute_tool_calls_sequential,
)
from agent.tool_attempts import get_pending_tool_attempt_ids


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


def _make_agent(*tool_names: str, session_db=None, session_id=None, quiet_mode=True):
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
        patch("intellect_cli.config.load_config", return_value={}),
        patch("run_agent.OpenAI"),
    ):
        agent = AIAgent(
            api_key="test-key-1234567890",
            base_url="https://openrouter.ai/api/v1",
            max_iterations=10,
            quiet_mode=quiet_mode,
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


def _schema(name: str, *, properties=None, required=None) -> dict:
    parameters = {"type": "object", "properties": properties or {}}
    if required:
        parameters["required"] = list(required)
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} test tool",
            "parameters": parameters,
        },
    }


def _register_tool(name: str, handler, *, schema=None) -> str:
    from tools.registry import registry

    registry.register(
        name=name,
        handler=handler,
        schema=schema or _schema(name),
        toolset="r04-attempt-test",
    )
    return name


def _deregister_tools(*names: str) -> None:
    from tools.registry import registry

    for name in names:
        try:
            registry.deregister(name)
        except Exception:
            pass


def test_nested_handle_function_call_in_sequential_handler_records_both_attempts_once(db):
    outer_name = "r04_outer_seq_tool"
    inner_name = "r04_inner_seq_tool"
    outer_calls = []
    inner_calls = []

    def _inner(args, task_id=None, **kwargs):
        inner_calls.append(dict(args))
        return json.dumps({"ok": True, "value": args.get("value")})

    def _outer(args, task_id=None, **kwargs):
        from model_tools import handle_function_call

        outer_calls.append(dict(args))
        nested = handle_function_call(
            inner_name, {"value": args.get("value", 0) + 1}, task_id=task_id,
        )
        return json.dumps({"nested": json.loads(nested)})

    _register_tool(inner_name, _inner)
    _register_tool(outer_name, _outer)
    try:
        agent = _make_agent(
            outer_name, inner_name, session_db=db, session_id="sess-r04",
            quiet_mode=False,
        )
        messages = _run_sequential(
            agent, [_tool_call(outer_name, {"value": 41}, "c-outer-seq")],
        )
    finally:
        _deregister_tools(inner_name, outer_name)

    assert outer_calls == [{"value": 41}]
    assert inner_calls == [{"value": 42}]
    assert json.loads(messages[0]["content"]) == {
        "nested": {"ok": True, "value": 42},
    }

    rows = _attempt_rows(db)
    assert len(rows) == 2
    by_name = {row["tool_name"]: row for row in rows}
    assert set(by_name) == {outer_name, inner_name}
    outer_row = by_name[outer_name]
    inner_row = by_name[inner_name]
    assert outer_row["tool_call_id"] == "c-outer-seq"
    assert outer_row["status"] == "finished"
    assert outer_row["outcome"] == "success"
    # Direct nested calls have no model tool_call_id.
    assert inner_row["tool_call_id"] is None
    assert inner_row["status"] == "finished"
    assert inner_row["outcome"] == "success"
    assert inner_row["attempt_id"] != outer_row["attempt_id"]
    assert inner_row["started_at"] >= outer_row["started_at"]
    # Both rows are finished-uncommitted until the tool result is flushed.
    assert outer_row["result_committed_at"] is None
    assert inner_row["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in pending} == {
        outer_row["attempt_id"], inner_row["attempt_id"],
    }
    assert set(get_pending_tool_attempt_ids(agent)) == {
        outer_row["attempt_id"], inner_row["attempt_id"],
    }

    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert get_pending_tool_attempt_ids(agent) == []


def test_nested_handle_function_call_in_concurrent_handler_records_both_attempts_once(db):
    outer_name = "r04_outer_conc_tool"
    inner_name = "r04_inner_conc_tool"
    outer_calls = []
    inner_calls = []

    def _inner(args, task_id=None, **kwargs):
        inner_calls.append(dict(args))
        return json.dumps({"ok": True, "value": args.get("value")})

    def _outer(args, task_id=None, **kwargs):
        from model_tools import handle_function_call

        outer_calls.append(dict(args))
        nested = handle_function_call(
            inner_name, {"value": args.get("value", 0) + 1}, task_id=task_id,
        )
        return json.dumps({"nested": json.loads(nested)})

    _register_tool(inner_name, _inner)
    _register_tool(outer_name, _outer)
    try:
        agent = _make_agent(outer_name, inner_name, session_db=db, session_id="sess-r04")
        messages = _run_concurrent(
            agent, [_tool_call(outer_name, {"value": 41}, "c-outer-conc")],
        )
    finally:
        _deregister_tools(inner_name, outer_name)

    assert outer_calls == [{"value": 41}]
    assert inner_calls == [{"value": 42}]
    assert json.loads(messages[0]["content"]) == {
        "nested": {"ok": True, "value": 42},
    }
    assert agent._tool_worker_threads == set()

    rows = _attempt_rows(db)
    assert len(rows) == 2
    by_name = {row["tool_name"]: row for row in rows}
    assert set(by_name) == {outer_name, inner_name}
    assert by_name[outer_name]["tool_call_id"] == "c-outer-conc"
    assert by_name[outer_name]["status"] == "finished"
    assert by_name[outer_name]["outcome"] == "success"
    assert by_name[inner_name]["tool_call_id"] is None
    assert by_name[inner_name]["status"] == "finished"
    assert by_name[inner_name]["outcome"] == "success"
    assert by_name[inner_name]["attempt_id"] != by_name[outer_name]["attempt_id"]
    assert by_name[outer_name]["result_committed_at"] is None
    assert by_name[inner_name]["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in pending} == {
        by_name[outer_name]["attempt_id"], by_name[inner_name]["attempt_id"],
    }

    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_nested_attempt_write_failure_fails_closed_and_skips_inner_handler(db, monkeypatch):
    outer_name = "r04_outer_fail_tool"
    inner_name = "r04_inner_fail_tool"
    outer_calls = []
    inner_calls = []

    def _inner(args, task_id=None, **kwargs):
        inner_calls.append(dict(args))
        return json.dumps({"ok": True})

    def _outer(args, task_id=None, **kwargs):
        from model_tools import handle_function_call

        outer_calls.append(dict(args))
        nested = handle_function_call(inner_name, {"x": 1}, task_id=task_id)
        return json.dumps({"nested": nested})

    _register_tool(inner_name, _inner)
    _register_tool(outer_name, _outer)
    real_record = db.record_tool_attempt

    def _flaky_record(session_id, tool_call_id, tool_name, **kwargs):
        if tool_name == inner_name:
            raise sqlite3.OperationalError(
                "disk I/O error at /private/secret/state.db"
            )
        return real_record(session_id, tool_call_id, tool_name, **kwargs)

    monkeypatch.setattr(db, "record_tool_attempt", _flaky_record)
    try:
        agent = _make_agent(outer_name, inner_name, session_db=db, session_id="sess-r04")
        messages = _run_sequential(
            agent, [_tool_call(outer_name, {"x": 0}, "c-outer-fail")],
        )
    finally:
        _deregister_tools(inner_name, outer_name)

    assert outer_calls == [{"x": 0}]
    assert inner_calls == []
    payload = json.loads(messages[0]["content"])
    nested_error = payload["nested"]
    assert "tool not started" in nested_error
    assert "attempt record failed" in nested_error
    assert inner_name in nested_error
    assert "disk I/O" not in nested_error
    assert "private" not in nested_error

    rows = _attempt_rows(db)
    assert [row["tool_name"] for row in rows] == [outer_name]
    assert rows[0]["tool_call_id"] == "c-outer-fail"
    assert rows[0]["status"] == "finished"
    assert rows[0]["outcome"] == "success"
    assert rows[0]["result_committed_at"] is None
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("sess-r04")] == [
        rows[0]["attempt_id"],
    ]
    agent._flush_messages_to_session_db(messages)
    assert _attempt_rows(db)[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_nested_blocked_and_validation_failing_calls_record_no_attempts(db, monkeypatch):
    outer_name = "r04_outer_block_tool"
    blocked_name = "r04_inner_blocked_tool"
    probe_name = "r04_inner_probe_tool"
    blocked_calls = []
    probe_calls = []

    def _blocked(args, task_id=None, **kwargs):
        blocked_calls.append(dict(args))
        return json.dumps({"ok": True})

    def _probe(args, task_id=None, **kwargs):
        probe_calls.append(dict(args))
        return json.dumps({"ok": True})

    def _outer(args, task_id=None, **kwargs):
        from model_tools import handle_function_call

        blocked = handle_function_call(blocked_name, {"x": 1}, task_id=task_id)
        probe = handle_function_call(
            "tool_call", {"name": probe_name, "arguments": {}}, task_id=task_id,
        )
        loop_tool = handle_function_call("todo", {}, task_id=task_id)
        unknown = handle_function_call("r04_inner_unknown_tool", {}, task_id=task_id)
        return json.dumps({
            "blocked": json.loads(blocked),
            "probe": json.loads(probe),
            "loop_tool": json.loads(loop_tool),
            "unknown": json.loads(unknown),
        })

    probe_schema = _schema(
        probe_name,
        properties={"document_id": {"type": "string"}},
        required=["document_id"],
    )
    _register_tool(blocked_name, _blocked)
    _register_tool(probe_name, _probe, schema=probe_schema)
    _register_tool(outer_name, _outer)

    def _plugin_block(name, args, task_id="", **kwargs):
        if name == blocked_name:
            return "blocked nested tool"
        return None

    try:
        with (
            patch(
                "intellect_cli.plugins.get_pre_tool_call_block_message",
                side_effect=_plugin_block,
            ),
            patch("model_tools.get_tool_definitions", return_value=[probe_schema]),
        ):
            agent = _make_agent(outer_name, session_db=db, session_id="sess-r04")
            messages = _run_sequential(
                agent, [_tool_call(outer_name, {}, "c-outer-block")],
            )
    finally:
        _deregister_tools(blocked_name, probe_name, outer_name)

    assert blocked_calls == []
    assert probe_calls == []
    payload = json.loads(messages[0]["content"])
    assert payload["blocked"] == {"error": "blocked nested tool"}
    assert "NOT invoked" in payload["probe"]["error"]
    assert "document_id" in payload["probe"]["error"]
    assert "must be handled by the agent loop" in payload["loop_tool"]["error"]
    assert "Unknown tool" in payload["unknown"]["error"]

    rows = _attempt_rows(db)
    assert [row["tool_name"] for row in rows] == [outer_name]
    assert rows[0]["tool_call_id"] == "c-outer-block"
    assert rows[0]["status"] == "finished"


def test_nested_tool_search_unwrap_records_underlying_tool_once(db):
    outer_name = "r04_outer_bridge_tool"
    deferred_name = "r04_deferred_tool"
    deferred_calls = []

    def _deferred(args, task_id=None, **kwargs):
        deferred_calls.append(dict(args))
        return json.dumps({"ok": True, "document_id": args.get("document_id")})

    def _outer(args, task_id=None, **kwargs):
        from model_tools import handle_function_call

        nested = handle_function_call(
            "tool_call",
            {"name": deferred_name, "arguments": {"document_id": "doc-1"}},
            task_id=task_id,
        )
        return json.dumps({"nested": json.loads(nested)})

    deferred_schema = _schema(
        deferred_name,
        properties={"document_id": {"type": "string"}},
        required=["document_id"],
    )
    _register_tool(deferred_name, _deferred, schema=deferred_schema)
    _register_tool(outer_name, _outer)
    try:
        with patch("model_tools.get_tool_definitions", return_value=[deferred_schema]):
            agent = _make_agent(outer_name, session_db=db, session_id="sess-r04")
            messages = _run_sequential(
                agent, [_tool_call(outer_name, {}, "c-outer-bridge")],
            )
    finally:
        _deregister_tools(deferred_name, outer_name)

    assert deferred_calls == [{"document_id": "doc-1"}]
    assert json.loads(messages[0]["content"]) == {
        "nested": {"ok": True, "document_id": "doc-1"},
    }
    rows = _attempt_rows(db)
    assert sorted(row["tool_name"] for row in rows) == sorted([outer_name, deferred_name])
    by_name = {row["tool_name"]: row for row in rows}
    assert by_name[outer_name]["tool_call_id"] == "c-outer-bridge"
    assert by_name[deferred_name]["tool_call_id"] is None
    assert by_name[deferred_name]["status"] == "finished"
    assert by_name[deferred_name]["outcome"] == "success"
    # The bridge name itself must never be recorded.
    assert "tool_call" not in by_name
    assert by_name[outer_name]["result_committed_at"] is None
    assert by_name[deferred_name]["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in pending} == {
        by_name[outer_name]["attempt_id"], by_name[deferred_name]["attempt_id"],
    }
    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_direct_handle_function_call_without_context_keeps_legacy_behaviour():
    from model_tools import handle_function_call

    name = "r04_no_context_tool"
    calls = []

    def _handler(args, task_id=None, **kwargs):
        calls.append(dict(args))
        return json.dumps({"ok": True, "args": args})

    _register_tool(name, _handler)
    try:
        with (
            patch(
                "agent.tool_attempts.start_tool_attempt",
                side_effect=AssertionError("must not record without context"),
            ) as start_spy,
            patch("agent.tool_attempts.finish_tool_attempt") as finish_spy,
        ):
            result = json.loads(handle_function_call(name, {"x": 1}))
    finally:
        _deregister_tools(name)

    assert result == {"ok": True, "args": {"x": 1}}
    assert calls == [{"x": 1}]
    start_spy.assert_not_called()
    finish_spy.assert_not_called()
    from agent.tool_attempts import get_tool_attempt_context

    assert get_tool_attempt_context() is None


def test_top_level_tool_search_unwrap_records_underlying_tool_once(db, monkeypatch):
    from agent import tool_executor as tool_executor_module

    name = "r04_top_level_deferred_tool"
    calls = []

    def _handler(args, task_id=None, **kwargs):
        calls.append(dict(args))
        return json.dumps({"ok": True, "document_id": args.get("document_id")})

    schema = _schema(
        name,
        properties={"document_id": {"type": "string"}},
        required=["document_id"],
    )
    _register_tool(name, _handler, schema=schema)
    try:
        monkeypatch.setattr(
            tool_executor_module,
            "_tool_search_scoped_names",
            lambda agent: frozenset({name}),
        )
        agent = _make_agent(name, session_db=db, session_id="sess-r04")
        tc = _tool_call(
            "tool_call",
            {"name": name, "arguments": {"document_id": "doc-top"}},
            "c-top-bridge",
        )
        messages = _run_sequential(agent, [tc])
    finally:
        _deregister_tools(name)

    assert calls == [{"document_id": "doc-top"}]
    assert json.loads(messages[0]["content"]) == {
        "ok": True, "document_id": "doc-top",
    }
    rows = _attempt_rows(db)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == name
    assert rows[0]["tool_call_id"] == "c-top-bridge"
    assert rows[0]["status"] == "finished"
    assert rows[0]["outcome"] == "success"
    assert rows[0]["result_committed_at"] is None
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("sess-r04")] == [
        rows[0]["attempt_id"],
    ]
    agent._flush_messages_to_session_db(messages)
    assert _attempt_rows(db)[0]["result_committed_at"] is not None
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_execute_code_local_rpc_call_records_child_attempt(db, tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINAL_ENV", "local")
    target = tmp_path / "r04_execute_code.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    code = (
        "from intellect_tools import read_file\n"
        f"result = read_file({str(target)!r})\n"
        "print(result.get('content', ''))\n"
    )
    agent = _make_agent(
        "execute_code", "read_file", session_db=db, session_id="sess-r04",
    )
    messages = _run_sequential(
        agent, [_tool_call("execute_code", {"code": code}, "c-exec")],
    )

    payload = json.loads(messages[0]["content"])
    assert payload["status"] == "success", payload
    assert "alpha" in payload.get("output", "")
    rows = _attempt_rows(db)
    by_name = {}
    for row in rows:
        by_name.setdefault(row["tool_name"], []).append(row)
    assert set(by_name) == {"execute_code", "read_file"}
    assert len(by_name["execute_code"]) == 1
    assert by_name["execute_code"][0]["tool_call_id"] == "c-exec"
    assert by_name["execute_code"][0]["status"] == "finished"
    assert by_name["execute_code"][0]["outcome"] == "success"
    assert len(by_name["read_file"]) == 1
    assert by_name["read_file"][0]["tool_call_id"] is None
    assert by_name["read_file"][0]["status"] == "finished"
    assert by_name["read_file"][0]["outcome"] == "success"
    assert by_name["execute_code"][0]["result_committed_at"] is None
    assert by_name["read_file"][0]["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in pending} == {
        by_name["execute_code"][0]["attempt_id"], by_name["read_file"][0]["attempt_id"],
    }
    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []


def test_execute_code_local_rpc_call_in_concurrent_path_records_child_attempt(
    db, tmp_path, monkeypatch,
):
    monkeypatch.setenv("TERMINAL_ENV", "local")
    target = tmp_path / "r04_execute_code_concurrent.txt"
    target.write_text("gamma\ndelta\n", encoding="utf-8")
    code = (
        "from intellect_tools import read_file\n"
        f"result = read_file({str(target)!r})\n"
        "print(result.get('content', ''))\n"
    )
    agent = _make_agent(
        "execute_code", "read_file", session_db=db, session_id="sess-r04",
    )
    messages = _run_concurrent(
        agent, [_tool_call("execute_code", {"code": code}, "c-exec-conc")],
    )

    payload = json.loads(messages[0]["content"])
    assert payload["status"] == "success", payload
    assert "gamma" in payload.get("output", "")
    rows = _attempt_rows(db)
    by_name = {}
    for row in rows:
        by_name.setdefault(row["tool_name"], []).append(row)
    assert set(by_name) == {"execute_code", "read_file"}
    assert by_name["execute_code"][0]["tool_call_id"] == "c-exec-conc"
    assert by_name["execute_code"][0]["status"] == "finished"
    assert by_name["read_file"][0]["status"] == "finished"
    assert by_name["read_file"][0]["tool_call_id"] is None
    assert by_name["execute_code"][0]["result_committed_at"] is None
    assert by_name["read_file"][0]["result_committed_at"] is None
    pending = db.list_unresolved_tool_attempts("sess-r04")
    assert {row["attempt_id"] for row in pending} == {
        by_name["execute_code"][0]["attempt_id"], by_name["read_file"][0]["attempt_id"],
    }
    agent._flush_messages_to_session_db(messages)
    rows = _attempt_rows(db)
    assert all(row["result_committed_at"] is not None for row in rows)
    assert db.list_unresolved_tool_attempts("sess-r04") == []
    assert agent._tool_worker_threads == set()


def test_run_async_propagates_attempt_context_from_running_loop(db):
    """``_run_async`` must carry the attempt ContextVar into its worker thread.

    When a sync caller already has a running event loop (gateway / async
    stack), ``_run_async`` runs the coroutine in a disposable ThreadPoolExecutor
    thread.  Without copying the caller's context, an async tool handler that
    makes nested/direct ``handle_function_call`` calls would silently lose the
    R-04 attempt scope and record nothing.
    """
    import asyncio

    from agent.tool_attempts import get_tool_attempt_context, tool_attempt_context
    from model_tools import _run_async

    agent = SimpleNamespace(_session_db=db, session_id="sess-async")

    async def _probe():
        ctx = get_tool_attempt_context()
        if ctx is None:
            return None
        return (ctx.agent, ctx._session_db, ctx.session_id)

    async def _main():
        with tool_attempt_context(agent):
            return _run_async(_probe())

    result = asyncio.run(_main())
    assert result is not None
    assert result[0] is agent
    assert result[1] is db
    assert result[2] == "sess-async"
