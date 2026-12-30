"""Review P2-1: kanban dispatcher and /kanban write commands respect drain.

Covers:
* the embedded dispatcher skips auto-decompose + new worker dispatch while an
  external drain marker (or shutdown draining) is active, while the zombie
  reaper keeps running; work resumes after the drain clears;
* read-only /kanban actions remain available; mutating/dispatching actions are
  refused during external drain and shutdown draining (handler-level gate so
  the busy-path /kanban bypass cannot sidestep it);
* the external-drain command classifier treats /kanban action-aware.
"""

from __future__ import annotations

import asyncio
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.infrastructure_handlers import (
    EXTERNAL_DRAIN_REFUSAL_MESSAGE,
    kanban_command_is_read_only,
)
from gateway.platforms.base import BasePlatformAdapter, MessageEvent, MessageType, SendResult
from gateway.run import GatewayRunner
from gateway.session import SessionSource
from tests.gateway.restart_test_helpers import make_restart_runner, make_restart_source


# ── action classifier ────────────────────────────────────────────────────


READ_ONLY_COMMANDS = [
    "",
    "help",
    "--help",
    "list",
    "ls",
    "show t_abc",
    "context t_abc",
    "tail t_abc",
    "stats",
    "log t_abc",
    "runs t_abc",
    "assignees",
    "diagnostics",
    "diag t_abc",
    "notify-list",
    "boards list",
    "boards show default",
    "--board beta list",
    "--board=beta show t_abc",
    "create -h",
]

WRITE_COMMANDS = [
    "create Fix the bug",
    "swarm build feature",
    "assign t_abc beta",
    "reclaim t_abc",
    "reassign t_abc beta",
    "link t_a t_b",
    "unlink t_a t_b",
    "claim t_abc",
    "comment t_abc hello",
    "complete t_abc",
    "edit t_abc --status done",
    "block t_abc waiting",
    "schedule t_abc tomorrow",
    "unblock t_abc",
    "promote t_abc",
    "archive t_abc",
    "dispatch",
    "daemon",
    "heartbeat t_abc",
    "notify-subscribe t_abc --platform telegram --chat-id 1",
    "notify-unsubscribe t_abc --platform telegram --chat-id 1",
    "specify t_abc",
    "decompose t_abc",
    "gc",
    "init",
    "boards create beta",
    "boards rm beta",
    "boards switch beta",
    "boards rename beta gamma",
    "unknown-action t_abc",
    "--board beta create Fix",
]


@pytest.mark.parametrize("args", READ_ONLY_COMMANDS)
def test_kanban_read_only_classification(args):
    assert kanban_command_is_read_only(args) is True, args


@pytest.mark.parametrize("args", WRITE_COMMANDS)
def test_kanban_write_classification(args):
    assert kanban_command_is_read_only(args) is False, args


def test_external_drain_command_classifier_is_kanban_action_aware():
    runner, _adapter = make_restart_runner()
    runner._external_drain_active = True

    def event(text: str) -> MessageEvent:
        return MessageEvent(
            text=text,
            message_type=MessageType.TEXT,
            source=make_restart_source("kanban"),
            message_id="m1",
        )

    for text in (
        "/kanban create Fix the bug",
        "/kanban assign t_1 beta",
        "/kanban dispatch",
        "/kanban complete t_1",
        "/kanban block t_1 why",
        "/kanban notify-subscribe t_1 --platform telegram --chat-id 1",
        "/kanban boards create beta",
    ):
        assert runner._is_external_drain_blocked_command(event(text)) is True, text

    for text in (
        "/kanban",
        "/kanban help",
        "/kanban list",
        "/kanban show t_1",
        "/kanban context t_1",
        "/kanban tail t_1",
        "/kanban boards list",
        "/kanban --board beta list",
    ):
        assert runner._is_external_drain_blocked_command(event(text)) is False, text

    # Existing blocked commands still blocked; control commands still allowed.
    for text in ("/queue later", "/q later", "/steer nudge", "/background x", "/review", "/retry"):
        assert runner._is_external_drain_blocked_command(event(text)) is True, text
    for text in ("/status", "/stop", "/approve", "/deny", "/new", "/help"):
        assert runner._is_external_drain_blocked_command(event(text)) is False, text


# ── /kanban handler gate ─────────────────────────────────────────────────


def _make_runner_with_kanban_stub():
    runner, _adapter = make_restart_runner()
    runner._external_drain_active = False
    runner._draining = False
    runner._restart_requested = False
    runner._busy_input_mode = "interrupt"
    return runner


def _kanban_event(text: str) -> MessageEvent:
    return MessageEvent(
        text=text,
        message_type=MessageType.TEXT,
        source=make_restart_source("kanban"),
        message_id="m1",
    )


@pytest.mark.asyncio
async def test_kanban_handler_refuses_mutations_during_external_drain(monkeypatch):
    runner = _make_runner_with_kanban_stub()
    runner._external_drain_active = True
    calls: list[str] = []

    def fake_slash(rest: str) -> str:
        calls.append(rest)
        return "should not run"

    monkeypatch.setattr("intellect_cli.kanban.run_slash", fake_slash)

    for text in (
        "/kanban create Fix the bug",
        "/kanban assign t_1 beta",
        "/kanban dispatch",
        "/kanban complete t_1",
        "/kanban block t_1 why",
        "/kanban unblock t_1",
        "/kanban notify-subscribe t_1 --platform telegram --chat-id 1",
        "/kanban boards create beta",
    ):
        reply = await runner._handle_kanban_command(_kanban_event(text))
        assert reply == EXTERNAL_DRAIN_REFUSAL_MESSAGE, text
    assert calls == []

    # Read-only actions still pass through to the CLI.
    for text in (
        "/kanban list",
        "/kanban show t_1",
        "/kanban context t_1",
        "/kanban tail t_1",
        "/kanban boards list",
    ):
        reply = await runner._handle_kanban_command(_kanban_event(text))
        assert reply == "should not run", text
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_kanban_handler_refuses_mutations_during_shutdown_draining(monkeypatch):
    runner = _make_runner_with_kanban_stub()
    runner._external_drain_active = False
    runner._draining = True
    calls: list[str] = []
    monkeypatch.setattr(
        "intellect_cli.kanban.run_slash",
        lambda rest: calls.append(rest) or "ok",
    )

    reply = await runner._handle_kanban_command(_kanban_event("/kanban create x"))
    assert "not accepting new kanban work" in reply
    assert calls == []

    # Read-only remains available during shutdown draining.
    reply = await runner._handle_kanban_command(_kanban_event("/kanban list"))
    assert reply == "ok"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_busy_path_kanban_handler_still_reaches_drain_gate(monkeypatch):
    """The busy-path /kanban bypass calls the same handler; drain still wins."""
    runner = _make_runner_with_kanban_stub()
    runner._external_drain_active = True
    # Busy running agent present for a session.
    runner._running_agents["agent:main:telegram:dm:kanban"] = MagicMock()
    run_calls: list[str] = []
    monkeypatch.setattr(
        "intellect_cli.kanban.run_slash",
        lambda rest: run_calls.append(rest) or "mutated",
    )
    reply = await runner._handle_kanban_command(_kanban_event("/kanban create x"))
    assert reply == EXTERNAL_DRAIN_REFUSAL_MESSAGE
    assert run_calls == []


# ── embedded dispatcher watcher ──────────────────────────────────────────


class _FakeConn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_kanban_dispatcher_skips_dispatch_during_drain_and_reaps_zombies(
    monkeypatch, tmp_path
):
    import intellect_cli.kanban_db as kb
    import intellect_cli.kanban_decompose as kd
    import gateway.infrastructure_handlers as infra_mod
    from gateway.drain_control import clear_drain_request, write_drain_request

    counters = {"reap": 0, "dispatch": 0, "triage": 0, "has_ready": 0}

    monkeypatch.delenv("intellect_KANBAN_DISPATCH_IN_GATEWAY", raising=False)
    monkeypatch.setattr(
        "intellect_cli.config.load_config",
        lambda: {
            "kanban": {
                "dispatch_in_gateway": True,
                "dispatch_interval_seconds": 1,
                "auto_decompose": True,
                "auto_decompose_per_tick": 1,
            }
        },
    )

    def fake_reap():
        counters["reap"] += 1
        return []

    def fake_list_boards(include_archived=False):
        return [{"slug": "default"}]

    def fake_connect(board=None):
        return _FakeConn()

    def fake_dispatch_once(conn, **kwargs):
        counters["dispatch"] += 1
        return SimpleNamespace(
            spawned=[], reclaimed=0, crashed=[], timed_out=[], promoted=0, auto_blocked=[]
        )

    def fake_has_ready(conn):
        counters["has_ready"] += 1
        return False

    monkeypatch.setattr(kb, "DEFAULT_BOARD", "default")
    monkeypatch.setattr(kb, "DEFAULT_FAILURE_LIMIT", 2)
    monkeypatch.setattr(kb, "reap_worker_zombies", fake_reap)
    monkeypatch.setattr(kb, "list_boards", fake_list_boards)
    monkeypatch.setattr(kb, "connect", fake_connect)
    monkeypatch.setattr(kb, "dispatch_once", fake_dispatch_once)
    monkeypatch.setattr(kb, "has_spawnable_ready", fake_has_ready)
    monkeypatch.setattr(kb, "has_spawnable_review", lambda conn: False)
    monkeypatch.setattr(kb, "read_board_metadata", lambda slug="default": {"slug": slug})
    monkeypatch.setattr(kb, "kanban_db_path", lambda slug: tmp_path / f"{slug}.db")

    def fake_list_triage():
        counters["triage"] += 1
        return []

    monkeypatch.setattr(kd, "list_triage_ids", fake_list_triage)

    # Replace the asyncio module reference inside infrastructure_handlers with
    # a fast-sleep shim so the watcher's initial 5s delay and interval sleeps
    # don't slow the test down.
    real_asyncio = asyncio
    real_sleep = asyncio.sleep
    real_to_thread = asyncio.to_thread

    class _FastAsyncio:
        CancelledError = real_asyncio.CancelledError

        @staticmethod
        async def sleep(_seconds):
            await real_sleep(0.01)

        @staticmethod
        async def to_thread(fn, *args, **kwargs):
            return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(infra_mod, "asyncio", _FastAsyncio)

    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False

    # Marker active from the start: no dispatch, no auto-decompose, but
    # zombie reaping continues on every tick.
    write_drain_request(principal="updater")
    watcher = real_asyncio.create_task(runner._kanban_dispatcher_watcher())
    await real_sleep(0.25)
    try:
        assert counters["reap"] >= 1
        assert counters["dispatch"] == 0
        assert counters["triage"] == 0

        # Clearing the marker resumes both auto-decompose and dispatch.
        clear_drain_request()
        deadline = real_asyncio.get_running_loop().time() + 3.0
        while counters["dispatch"] < 1 and real_asyncio.get_running_loop().time() < deadline:
            await real_sleep(0.02)
        assert counters["dispatch"] >= 1
        assert counters["triage"] >= 1

        # Shutdown draining (self._draining) also pauses new work.
        runner._draining = True
        await real_sleep(0.08)  # let any in-flight tick finish
        paused_at = counters["dispatch"]
        paused_triage = counters["triage"]
        await real_sleep(0.2)
        assert counters["dispatch"] == paused_at
        assert counters["triage"] == paused_triage
        assert counters["reap"] >= 2
    finally:
        watcher.cancel()
        with pytest.raises(asyncio.CancelledError):
            await watcher
        clear_drain_request()


def test_kanban_dispatcher_drain_gate_fails_safe(monkeypatch):
    runner, _adapter = make_restart_runner()
    runner._draining = False
    runner._external_drain_active = False
    monkeypatch.setattr(
        "gateway.drain_control.drain_requested",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    # Unreadable marker -> skip new dispatch (fail-safe).
    assert runner._kanban_dispatcher_drain_blocked() is True

    monkeypatch.setattr(
        "gateway.drain_control.drain_requested", lambda *a, **k: False
    )
    assert runner._kanban_dispatcher_drain_blocked() is False
    runner._draining = True
    assert runner._kanban_dispatcher_drain_blocked() is True
    runner._draining = False
    runner._external_drain_active = True
    assert runner._kanban_dispatcher_drain_blocked() is True
