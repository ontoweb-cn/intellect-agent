"""Tests for R-06: control socket drain-request/drain-cancel + status.

Covers the cross-process drain marker contract (expiry, epoch staleness,
malformed-marker self-heal, restart persistence), the v1-compatible control
socket verbs, runner refusal/restore semantics without interrupting
in-flight work, the marker watcher, and multiplex supervisor fan-out.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway import drain_control
from gateway.control_socket import ControlSocketServer, query_control_socket
from gateway.drain_control import (
    DRAIN_CANCEL_VERB,
    DRAIN_REQUEST_VERB,
    DrainControl,
    clear_drain_request,
    current_owner_identity,
    drain_request_path,
    drain_requested,
    drain_status,
    owner_process_alive,
    read_drain_request,
    request_drain,
    write_drain_request,
)
from gateway.infrastructure_handlers import EXTERNAL_DRAIN_REFUSAL_MESSAGE
from gateway.platforms.base import MessageEvent, MessageType
from gateway.run import (
    _CronTickerDrainGate,
    _run_drain_control_watcher,
    _start_cron_ticker,
)
from gateway.session import build_session_key
from gateway.supervisor import Supervisor, SupervisorDrainControl
from gateway.status import write_runtime_status
from intellect_constants import get_intellect_home
from tests.gateway.restart_test_helpers import (
    make_restart_runner,
    make_restart_source,
)


def _wait_until(predicate, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _text_event(text: str, chat_id: str = "fresh") -> MessageEvent:
    return MessageEvent(
        text=text,
        message_type=MessageType.TEXT,
        source=make_restart_source(chat_id),
        message_id="m1",
    )


class _WatcherRunner:
    """Minimal runner exposing only what the drain watcher touches."""

    def __init__(self, active: bool = False) -> None:
        self._external_drain_active = active
        self.applied: list[bool] = []

    def _apply_external_drain_state(self, active: bool) -> None:
        self.applied.append(bool(active))
        self._external_drain_active = bool(active)


# ── control socket protocol ───────────────────────────────────────────────


def test_status_remains_v1_compatible_and_reports_not_draining(tmp_path):
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        ident = query_control_socket("identify", timeout=2.0, path=server.path)
        assert ident is not None and ident["ok"] is True
        assert ident["kind"] == "intellect-gateway"
        assert ident["op"] == "identify"
        assert "pid" in ident and "start_time" in ident
        assert "argv" not in ident
        # identify stays lean; drain fields are status-only and additive.
        assert "draining" not in ident and "drain" not in ident

        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["ok"] is True
        assert "runtime_status" in status
        assert status["draining"] is False
        assert status["drain_requested"] is False
        assert status["drain"]["marker_present"] is False
    finally:
        server.stop()


def test_drain_request_and_cancel_roundtrip_is_idempotent(tmp_path):
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        req = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"principal": "cli", "reason": "maintenance"},
        )
        assert req["ok"] is True
        assert req["op"] == DRAIN_REQUEST_VERB
        assert req["action"] == "drain"
        assert req["draining"] is True
        assert req["drain_requested"] is True
        assert req["already_draining"] is False
        assert req["principal"] == "cli"
        assert req["reason"] == "maintenance"
        assert req["requested_at"] and req["expires_at"]
        assert req["drain"]["marker_present"] is True
        assert drain_request_path().exists()
        assert drain_requested() is True

        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is True
        assert status["drain_requested"] is True
        assert status["drain"]["principal"] == "cli"
        assert status["drain"]["reason"] == "maintenance"

        # Repeated drain-request is idempotent (and refreshes the marker TTL).
        again = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=server.path
        )
        assert again["ok"] is True
        assert again["action"] == "drain"
        assert again["draining"] is True
        assert again["already_draining"] is True

        cancel = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={"principal": "cli"},
        )
        assert cancel["ok"] is True
        assert cancel["op"] == DRAIN_CANCEL_VERB
        assert cancel["action"] == "cancel"
        assert cancel["was_draining"] is True
        assert cancel["marker_removed"] is True
        assert cancel["draining"] is False
        assert cancel["drain_requested"] is False
        assert not drain_request_path().exists()
        assert drain_requested() is False

        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is False
        assert status["drain_requested"] is False

        # Repeated drain-cancel is idempotent too.
        cancel2 = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=server.path
        )
        assert cancel2["ok"] is True
        assert cancel2["was_draining"] is False
        assert cancel2["marker_removed"] is False
        assert cancel2["draining"] is False
    finally:
        server.stop()


def test_status_reports_shutdown_draining_separately_from_drain_request(tmp_path):
    # An in-progress shutdown writes gateway_state="draining" without a drain
    # marker: status must say draining=True but drain_requested=False.
    write_runtime_status(gateway_state="draining")
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is True
        assert status["drain_requested"] is False
        assert status["drain"]["draining"] is False

        query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=server.path
        )
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is True
        assert status["drain_requested"] is True

        # Cancelling the external marker cannot un-drain a shutting-down
        # gateway; the aggregate status stays honest.
        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=server.path
        )
        assert cancel["ok"] is True
        assert cancel["drain_requested"] is False
        assert cancel["draining"] is True
    finally:
        server.stop()


def test_drain_request_validates_parameters(tmp_path):
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        bad_extra = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"bogus": 1},
        )
        assert bad_extra["ok"] is False
        assert "unexpected" in bad_extra["error"]

        bad_principal = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"principal": 123},
        )
        assert bad_principal["ok"] is False
        assert "principal" in bad_principal["error"]

        bad_reason = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"reason": "x" * 300},
        )
        assert bad_reason["ok"] is False
        assert "reason" in bad_reason["error"]

        cancel_extra = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={"reason": "nope"},
        )
        assert cancel_extra["ok"] is False
        assert "unexpected" in cancel_extra["error"]

        assert not drain_request_path().exists()
        assert drain_requested() is False
    finally:
        server.stop()


# ── marker staleness / cross-process persistence ─────────────────────────


def test_expired_marker_is_inactive_and_new_request_replaces_it(tmp_path):
    write_drain_request(principal="stale", max_age_seconds=0.01)
    time.sleep(0.05)
    state = drain_status()
    assert state["marker_present"] is True
    assert state["expired"] is True
    assert state["draining"] is False
    assert state["drain_requested"] is False
    assert drain_requested() is False

    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is False
        assert status["drain_requested"] is False

        resp = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=server.path
        )
        assert resp["ok"] is True and resp["draining"] is True
        assert drain_status()["expired"] is False
        assert drain_requested() is True
    finally:
        server.stop()


def test_corrupt_marker_reads_active_then_expires_by_mtime():
    path = drain_request_path()
    path.write_text("not-json", encoding="utf-8")
    state = drain_status()
    # Fail safe toward quiescing while fresh...
    assert state["draining"] is True
    assert state["timestamp_source"] == "mtime"
    # ...but a malformed marker cannot lock the gateway forever.
    old = time.time() - 10_000
    os.utime(path, (old, old))
    state = drain_status()
    assert state["draining"] is False
    assert state["expired"] is True
    assert drain_requested() is False


def test_marker_is_stale_across_instantiation_epochs(monkeypatch):
    monkeypatch.setattr(
        drain_control, "current_instantiation_epoch", lambda: "boot-1"
    )
    request_drain(principal="ops")
    assert drain_requested() is True

    # Same epoch = same host instantiation: a gateway restart still honors it.
    assert drain_status()["epoch_stale"] is False
    assert drain_requested() is True

    # A reboot/container recreation changes the epoch: stale, not draining.
    monkeypatch.setattr(
        drain_control, "current_instantiation_epoch", lambda: "boot-2"
    )
    state = drain_status()
    assert state["epoch_stale"] is True
    assert state["draining"] is False
    assert drain_requested() is False


def test_marker_survives_process_restart_for_a_fresh_control_socket(tmp_path):
    first = ControlSocketServer(path=tmp_path / "first.sock")
    second = ControlSocketServer(path=tmp_path / "second.sock")
    assert first.start()
    try:
        resp = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=first.path
        )
        assert resp["ok"] is True and resp["draining"] is True
    finally:
        # Stopping the server simulates the gateway process exiting; the
        # marker in INTELLECT_HOME is what the next process reads.
        first.stop()

    assert drain_requested() is True
    assert second.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=second.path)
        assert status["draining"] is True
        assert status["drain_requested"] is True
        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=second.path
        )
        assert cancel["ok"] is True and cancel["was_draining"] is True
        status = query_control_socket("status", timeout=2.0, path=second.path)
        assert status["draining"] is False
        assert status["drain_requested"] is False
    finally:
        second.stop()


# ── watcher ───────────────────────────────────────────────────────────────


def test_watcher_engages_and_releases_on_marker_changes():
    runner = _WatcherRunner()
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        time.sleep(0.1)
        assert runner.applied == []
        assert runner._external_drain_active is False

        # Simulates another process writing the marker directly.
        write_drain_request(principal="updater")
        assert _wait_until(lambda: runner._external_drain_active is True)
        assert runner.applied[-1] is True

        clear_drain_request()
        assert _wait_until(lambda: runner._external_drain_active is False)
        assert runner.applied[-1] is False
    finally:
        stop.set()
        watcher.join(timeout=2.0)
    assert not watcher.is_alive()


def test_watcher_engages_for_marker_present_at_startup():
    # Marker written before process/thread start (the restart case).
    write_drain_request(principal="updater")
    runner = _WatcherRunner(active=False)
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        assert _wait_until(lambda: runner._external_drain_active is True)
        assert runner.applied == [True]
    finally:
        stop.set()
        watcher.join(timeout=2.0)
    assert not watcher.is_alive()


# ── runner behavior ───────────────────────────────────────────────────────


def test_external_drain_blocks_only_new_work_commands():
    runner, _adapter = make_restart_runner()
    runner._external_drain_active = True
    for text in ("/queue do later", "/q do later", "/steer nudge", "/background bg"):
        assert runner._is_external_drain_blocked_command(_text_event(text)) is True
    for text in ("/status", "/stop", "/approve", "/deny", "/new", "/help"):
        assert runner._is_external_drain_blocked_command(_text_event(text)) is False


def test_enter_exit_external_drain_respects_shutdown_precedence():
    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()

    runner._enter_external_drain()
    assert runner._external_drain_active is True
    runner._update_runtime_status.assert_called_once_with("draining")

    # Idempotent re-entry does not rewrite status.
    runner._enter_external_drain()
    assert runner._update_runtime_status.call_count == 1

    runner._exit_external_drain()
    assert runner._external_drain_active is False
    runner._update_runtime_status.assert_called_with("running")
    calls = runner._update_runtime_status.call_count

    # A real shutdown drain wins: releasing the marker must not stamp running.
    runner._draining = True
    runner._enter_external_drain()
    runner._exit_external_drain()
    assert runner._external_drain_active is False
    assert runner._update_runtime_status.call_count == calls


@pytest.mark.asyncio
async def test_socket_drain_refuses_new_turn_keeps_inflight_and_cancel_restores(
    tmp_path,
):
    runner, adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()

    ctl = ControlSocketServer(
        path=tmp_path / "ctl.sock",
        drain_control=DrainControl(on_change=runner._apply_external_drain_state),
    )
    assert ctl.start()
    try:
        # Start an in-flight turn before draining.
        started = asyncio.Event()
        release = asyncio.Event()

        async def in_flight_turn():
            started.set()
            await release.wait()
            return "done"

        task = asyncio.create_task(in_flight_turn())
        await started.wait()

        req = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=ctl.path,
            params={"principal": "cli"},
        )
        assert req["ok"] is True and req["draining"] is True
        assert runner._external_drain_active is True
        runner._update_runtime_status.assert_called_with("draining")
        # The in-flight turn was not interrupted/cancelled.
        assert not task.done() and not task.cancelled()

        # Idle new turn refused.
        assert (
            await runner._handle_message(_text_event("hello", "fresh"))
            == EXTERNAL_DRAIN_REFUSAL_MESSAGE
        )
        # Explicit new-work command refused.
        assert (
            await runner._handle_message(_text_event("/queue later", "fresh"))
            == EXTERNAL_DRAIN_REFUSAL_MESSAGE
        )

        # Message for the active session: refused via the busy-session guard,
        # without touching the running agent.
        busy_source = make_restart_source("busy")
        session_key = build_session_key(busy_source)
        running_agent = MagicMock()
        runner._running_agents[session_key] = running_agent
        adapter._send_with_retry = AsyncMock(return_value=MagicMock(success=True))
        busy_event = MessageEvent(
            text="follow up",
            message_type=MessageType.TEXT,
            source=busy_source,
            message_id="busy-1",
        )
        handled = await runner._handle_active_session_busy_message(
            busy_event, session_key
        )
        assert handled is True
        assert running_agent.interrupt.call_count == 0
        assert runner._running_agents[session_key] is running_agent
        assert (
            adapter._send_with_retry.await_args.kwargs["content"]
            == EXTERNAL_DRAIN_REFUSAL_MESSAGE
        )

        # In-flight turn completes normally while drain stays active.
        release.set()
        assert await asyncio.wait_for(task, timeout=2.0) == "done"
        assert not task.cancelled()
        assert runner._external_drain_active is True

        # Cancel restores acceptance.
        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=ctl.path
        )
        assert cancel["ok"] is True
        assert cancel["was_draining"] is True
        assert cancel["draining"] is False
        assert cancel["drain_requested"] is False
        assert runner._external_drain_active is False
        runner._update_runtime_status.assert_called_with("running")
        assert runner._is_external_drain_blocked_command(
            _text_event("/queue later", "fresh")
        ) is False
    finally:
        ctl.stop()


# ── multiplex supervisor ──────────────────────────────────────────────────


class _LiveProc:
    pid = 4242

    def poll(self):
        return None


def test_supervisor_control_socket_fans_drain_out_to_children(tmp_path):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    sup = Supervisor([("a", home_a), ("b", home_b)])
    callbacks: list[tuple[str, bool]] = []
    child_servers: list[ControlSocketServer] = []
    sup_ctl: ControlSocketServer | None = None
    try:
        for name, home in (("a", home_a), ("b", home_b)):
            child = sup.children[name]
            child.proc = _LiveProc()
            child.ready = True
            child.control_sock = home / "gateway.control.sock"
            child_server = ControlSocketServer(
                path=child.control_sock,
                drain_control=DrainControl(
                    home=home,
                    on_change=lambda active, n=name: callbacks.append(
                        (n, bool(active))
                    ),
                ),
            )
            assert child_server.start()
            child_servers.append(child_server)

        sup_ctl = ControlSocketServer(
            path=tmp_path / "sup.sock",
            extra_provider=lambda: {
                "role": "supervisor",
                "served_profiles": sup.observability_snapshot(),
            },
            drain_control=SupervisorDrainControl(sup),
        )
        assert sup_ctl.start()

        ident = query_control_socket("identify", timeout=2.0, path=sup_ctl.path)
        assert ident["ok"] is True and ident["role"] == "supervisor"

        before = query_control_socket("status", timeout=2.0, path=sup_ctl.path)
        assert before["draining"] is False
        assert before["drain_requested"] is False

        req = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=4.0,
            path=sup_ctl.path,
            params={"principal": "operator", "reason": "update"},
        )
        assert req["ok"] is True
        assert req["action"] == "drain"
        assert req["draining"] is True and req["drain_requested"] is True
        assert req["profiles"]["a"]["ok"] is True
        assert req["profiles"]["b"]["ok"] is True
        assert drain_request_path(home=home_a).exists()
        assert drain_request_path(home=home_b).exists()
        assert ("a", True) in callbacks and ("b", True) in callbacks

        status = query_control_socket("status", timeout=2.0, path=sup_ctl.path)
        assert status["draining"] is True
        assert status["drain_requested"] is True
        assert status["drain"]["profiles"]["a"]["draining"] is True
        assert status["drain"]["profiles"]["b"]["draining"] is True

        again = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=4.0, path=sup_ctl.path
        )
        assert again["ok"] is True
        assert again["draining"] is True
        assert again["already_draining"] is True

        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=4.0, path=sup_ctl.path
        )
        assert cancel["ok"] is True
        assert cancel["action"] == "cancel"
        assert cancel["was_draining"] is True
        assert cancel["draining"] is False
        assert cancel["drain_requested"] is False
        assert not drain_request_path(home=home_a).exists()
        assert not drain_request_path(home=home_b).exists()
        assert ("a", False) in callbacks and ("b", False) in callbacks

        cancel2 = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=4.0, path=sup_ctl.path
        )
        assert cancel2["ok"] is True
        assert cancel2["was_draining"] is False
        assert cancel2["draining"] is False
    finally:
        if sup_ctl is not None:
            sup_ctl.stop()
        for child_server in child_servers:
            child_server.stop()


def test_supervisor_drain_uses_marker_for_non_ready_child_and_skips_own_home(
    tmp_path,
):
    child_home = tmp_path / "child"
    child_home.mkdir()
    own_home = get_intellect_home()
    sup = Supervisor([("child", child_home), ("own", own_home)])
    control = SupervisorDrainControl(sup)

    resp = control.request(principal="ops", reason="maintenance")
    assert resp["ok"] is True
    assert set(resp["profiles"]) == {"child"}
    assert resp["profiles"]["child"]["via"] == "marker"
    assert resp["draining"] is True and resp["drain_requested"] is True
    assert drain_request_path(home=child_home).exists()
    assert not drain_request_path(home=own_home).exists()

    status = control.status()
    assert status["draining"] is True
    assert set(status["profiles"]) == {"child"}
    assert status["profiles"]["child"]["draining"] is True

    cancel = control.cancel(principal="ops")
    assert cancel["ok"] is True
    assert cancel["was_draining"] is True
    assert cancel["draining"] is False
    assert cancel["drain_requested"] is False
    assert not drain_request_path(home=child_home).exists()


# ── cron ticker pause ─────────────────────────────────────────────────────


def test_cron_ticker_pauses_while_drain_active_and_resumes(monkeypatch):
    monkeypatch.setattr(
        "intellect_cli.vault_build.maybe_run_vault_scheduled_builds",
        lambda: None,
    )
    ticks: list[dict] = []
    stop = threading.Event()
    write_drain_request(principal="updater")
    thread = threading.Thread(
        target=_start_cron_ticker,
        args=(stop,),
        kwargs={
            "interval": 0.01,
            "cron_tick_fn": lambda **kwargs: ticks.append(kwargs),
        },
        daemon=True,
    )
    thread.start()
    try:
        time.sleep(0.1)
        assert ticks == []
        clear_drain_request()
        assert _wait_until(lambda: len(ticks) >= 2, timeout=2.0)
        assert ticks[0] == {
            "verbose": False,
            "adapters": None,
            "loop": None,
        }
    finally:
        stop.set()
        thread.join(timeout=2.0)
    assert not thread.is_alive()


def test_cron_ticker_stops_promptly_while_drained(monkeypatch):
    monkeypatch.setattr(
        "intellect_cli.vault_build.maybe_run_vault_scheduled_builds",
        lambda: None,
    )
    ticks: list[dict] = []
    stop = threading.Event()
    write_drain_request(principal="updater")
    thread = threading.Thread(
        target=_start_cron_ticker,
        args=(stop,),
        kwargs={
            "interval": 30,
            "cron_tick_fn": lambda **kwargs: ticks.append(kwargs),
        },
        daemon=True,
    )
    thread.start()
    try:
        time.sleep(0.05)
        assert thread.is_alive()
        assert ticks == []
    finally:
        stop.set()
        thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert ticks == []


def test_cron_ticker_drain_gate_injected_check():
    state = {"drained": True}
    gate = _CronTickerDrainGate(lambda: state["drained"])
    assert gate.allow_tick() is False
    assert gate.allow_tick() is False
    state["drained"] = False
    assert gate.allow_tick() is True
    assert gate.allow_tick() is True

    def boom():
        raise RuntimeError("marker read exploded")

    # Review P2-2: a broken marker read fails safe toward *holding* ticks
    # (an unreadable marker may mean an update/drain is in progress).
    assert _CronTickerDrainGate(boom).allow_tick() is False


def test_cron_ticker_drain_gate_logs_transition_once(caplog):
    import logging

    state = {"drained": True}
    gate = _CronTickerDrainGate(lambda: state["drained"])
    with caplog.at_level(logging.INFO, logger="gateway.run"):
        assert gate.allow_tick() is False
        assert gate.allow_tick() is False
        state["drained"] = False
        assert gate.allow_tick() is True
        assert gate.allow_tick() is True
    pause = [
        record
        for record in caplog.records
        if "pausing cron ticker" in record.getMessage()
    ]
    resume = [
        record
        for record in caplog.records
        if "resuming cron ticker" in record.getMessage()
    ]
    assert len(pause) == 1
    assert len(resume) == 1


# ── owner liveness (R-06 hardening) ───────────────────────────────────────


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    return proc.pid


def test_live_owner_marker_is_active():
    owner = current_owner_identity()
    assert owner["owner_pid"] == os.getpid()
    assert isinstance(owner["owner_start_time"], int)
    assert owner_process_alive(owner["owner_pid"], owner["owner_start_time"]) is True

    resp = request_drain(principal="updater", reason="update", **owner)
    assert resp["ok"] is True
    assert resp["already_draining"] is False
    assert resp["owner_pid"] == os.getpid()
    assert resp["owner_start_time"] == owner["owner_start_time"]
    assert resp["owner_alive"] is True
    assert resp["owner_stale"] is False

    state = drain_status()
    assert state["draining"] is True
    assert state["drain_requested"] is True
    assert state["owner_pid"] == os.getpid()
    assert state["owner_start_time"] == owner["owner_start_time"]
    assert state["owner_alive"] is True
    assert state["owner_stale"] is False
    assert drain_requested() is True


def test_dead_owner_marker_is_inactive_and_auto_cleaned():
    dead = _dead_pid()
    assert owner_process_alive(dead) is False
    write_drain_request(
        principal="updater", reason="updater SIGKILL", owner_pid=dead
    )
    path = drain_request_path()
    assert path.exists()
    state = drain_status()
    assert state["marker_present"] is True
    assert state["owner_pid"] == dead
    assert state["owner_alive"] is False
    assert state["owner_stale"] is True
    assert state["draining"] is False
    assert state["drain_requested"] is False
    assert state["stale_owner_marker_cleared"] is True
    assert not path.exists()
    assert drain_requested() is False
    # Following reads observe an absent marker (not stuck draining).
    again = drain_status()
    assert again["marker_present"] is False
    assert again["draining"] is False


def test_dead_owner_marker_kept_when_cleanup_disabled():
    dead = _dead_pid()
    write_drain_request(principal="updater", owner_pid=dead)
    state = drain_status(cleanup_stale_owner=False)
    assert state["owner_stale"] is True
    assert state["draining"] is False
    assert state["stale_owner_marker_cleared"] is False
    assert drain_request_path().exists()


def test_dead_owner_marker_does_not_block_new_request():
    dead = _dead_pid()
    write_drain_request(principal="updater", reason="old", owner_pid=dead)
    owner = current_owner_identity()
    resp = request_drain(principal="updater", reason="new", **owner)
    assert resp["ok"] is True
    assert resp["already_draining"] is False
    assert resp["owner_pid"] == os.getpid()
    state = drain_status()
    assert state["draining"] is True
    assert state["owner_pid"] == os.getpid()
    assert state["owner_alive"] is True


def test_owner_start_time_mismatch_is_treated_as_pid_reuse():
    owner = current_owner_identity()
    write_drain_request(
        principal="updater",
        owner_pid=os.getpid(),
        owner_start_time=owner["owner_start_time"] + 100000,
    )
    state = drain_status()
    assert state["owner_pid"] == os.getpid()
    assert state["owner_alive"] is False
    assert state["owner_stale"] is True
    assert state["draining"] is False
    assert not drain_request_path().exists()


def test_legacy_marker_without_owner_is_unchanged():
    write_drain_request(principal="cli", reason="legacy")
    marker = json.loads(drain_request_path().read_text(encoding="utf-8"))
    assert "owner_pid" not in marker
    assert "owner_start_time" not in marker
    state = drain_status()
    assert state["draining"] is True
    assert state["owner_pid"] is None
    assert state["owner_start_time"] is None
    assert state["owner_alive"] is None
    assert state["owner_stale"] is False
    assert drain_requested() is True


def test_owner_field_validation_rejects_bad_values():
    for bad_pid in (0, -1, "123", True, 1.5):
        with pytest.raises(ValueError, match="owner_pid"):
            request_drain(owner_pid=bad_pid)
    with pytest.raises(ValueError, match="owner_start_time"):
        request_drain(owner_pid=os.getpid(), owner_start_time="yesterday")
    with pytest.raises(ValueError, match="requires owner_pid"):
        request_drain(owner_start_time=123)
    assert not drain_request_path().exists()


def test_socket_drain_request_passes_owner_fields(tmp_path):
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        owner = current_owner_identity()
        resp = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={
                "principal": "updater",
                "reason": "update",
                "owner_pid": owner["owner_pid"],
                "owner_start_time": owner["owner_start_time"],
            },
        )
        assert resp["ok"] is True
        assert resp["owner_pid"] == owner["owner_pid"]
        assert resp["owner_start_time"] == owner["owner_start_time"]
        assert resp["owner_alive"] is True
        assert resp["owner_stale"] is False

        marker = read_drain_request()
        assert marker["owner_pid"] == owner["owner_pid"]
        assert marker["owner_start_time"] == owner["owner_start_time"]

        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is True
        assert status["owner_pid"] == owner["owner_pid"]
        assert status["owner_alive"] is True
        assert status["owner_stale"] is False
        assert status["drain"]["owner_pid"] == owner["owner_pid"]
        assert status["drain"]["owner_alive"] is True
        assert status["drain"]["owner_stale"] is False
    finally:
        server.stop()


def test_socket_status_treats_dead_owner_marker_as_inactive(tmp_path):
    dead = _dead_pid()
    write_drain_request(principal="updater", owner_pid=dead)
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["draining"] is False
        assert status["drain_requested"] is False
        assert status["owner_pid"] == dead
        assert status["owner_alive"] is False
        assert status["owner_stale"] is True
        assert status["drain"]["draining"] is False
        assert status["drain"]["owner_stale"] is True
        assert status["drain"]["stale_owner_marker_cleared"] is True
        assert not drain_request_path().exists()
    finally:
        server.stop()


def test_socket_rejects_invalid_owner_params(tmp_path):
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        bad_pid = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"owner_pid": 0},
        )
        assert bad_pid["ok"] is False
        assert "owner_pid" in bad_pid["error"]

        bad_start = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"owner_pid": os.getpid(), "owner_start_time": "soon"},
        )
        assert bad_start["ok"] is False
        assert "owner_start_time" in bad_start["error"]

        orphan_start = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={"owner_start_time": 123},
        )
        assert orphan_start["ok"] is False
        assert "requires owner_pid" in orphan_start["error"]

        cancel_owner = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={"owner_pid": os.getpid()},
        )
        assert cancel_owner["ok"] is False
        assert "unexpected" in cancel_owner["error"]

        assert not drain_request_path().exists()
    finally:
        server.stop()


def test_watcher_ignores_dead_owner_marker_and_cleans_it():
    dead = _dead_pid()
    write_drain_request(principal="updater", owner_pid=dead)
    runner = _WatcherRunner()
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        assert _wait_until(lambda: not drain_request_path().exists(), timeout=2.0)
        time.sleep(0.05)
        assert runner.applied == []
        assert runner._external_drain_active is False
    finally:
        stop.set()
        watcher.join(timeout=2.0)
    assert not watcher.is_alive()


def test_watcher_releases_socket_engaged_drain_when_owner_dies():
    # Race: a control-socket drain-request engaged the runner (on_change
    # callback), then the updater owner died before the watcher's next tick.
    dead = _dead_pid()
    write_drain_request(principal="updater", owner_pid=dead)
    runner = _WatcherRunner(active=True)
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        assert _wait_until(lambda: runner.applied == [False], timeout=2.0)
        assert runner._external_drain_active is False
        assert not drain_request_path().exists()
    finally:
        stop.set()
        watcher.join(timeout=2.0)
    assert not watcher.is_alive()


def test_supervisor_fans_out_owner_fields_and_dead_owner_is_inactive(tmp_path):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    sup = Supervisor([("a", home_a), ("b", home_b)])
    sup_ctl = ControlSocketServer(
        path=tmp_path / "sup.sock",
        drain_control=SupervisorDrainControl(sup),
    )
    assert sup_ctl.start()
    try:
        owner = current_owner_identity()
        req = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=4.0,
            path=sup_ctl.path,
            params={
                "principal": "updater",
                "reason": "update",
                "owner_pid": owner["owner_pid"],
                "owner_start_time": owner["owner_start_time"],
            },
        )
        assert req["ok"] is True
        assert req["draining"] is True
        assert req["owner_pid"] == owner["owner_pid"]
        assert req["owner_start_time"] == owner["owner_start_time"]
        for home in (home_a, home_b):
            marker = read_drain_request(home=home)
            assert marker["owner_pid"] == owner["owner_pid"]
            assert marker["owner_start_time"] == owner["owner_start_time"]

        status = query_control_socket("status", timeout=2.0, path=sup_ctl.path)
        assert status["drain_requested"] is True
        assert status["drain"]["profiles"]["a"]["owner_pid"] == owner["owner_pid"]
        assert status["drain"]["profiles"]["a"]["owner_alive"] is True

        # Simulate the owner dying after fan-out: one child's marker goes stale.
        dead = _dead_pid()
        write_drain_request(
            principal="updater", reason="dead", home=home_a, owner_pid=dead
        )
        status = query_control_socket("status", timeout=2.0, path=sup_ctl.path)
        # Child b still has the live-owner marker, so the aggregate stays active.
        assert status["drain_requested"] is True
        assert status["drain"]["profiles"]["a"]["draining"] is False
        assert status["drain"]["profiles"]["a"]["owner_stale"] is True
        assert not drain_request_path(home=home_a).exists()

        write_drain_request(
            principal="updater", reason="dead", home=home_b, owner_pid=dead
        )
        status = query_control_socket("status", timeout=2.0, path=sup_ctl.path)
        assert status["drain_requested"] is False
        assert status["drain"]["profiles"]["b"]["draining"] is False
        assert status["drain"]["profiles"]["b"]["owner_stale"] is True
        assert not drain_request_path(home=home_b).exists()
    finally:
        sup_ctl.stop()


def test_status_provider_exposes_active_background_tasks(tmp_path):
    server = ControlSocketServer(
        path=tmp_path / "ctl.sock",
        status_provider=lambda: {"active_background_tasks": 3},
    )
    assert server.start()
    try:
        ident = query_control_socket("identify", timeout=2.0, path=server.path)
        assert "active_background_tasks" not in ident
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["active_background_tasks"] == 3
        req = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=server.path
        )
        assert req["ok"] is True
        assert req["active_background_tasks"] == 3
        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=server.path
        )
        assert cancel["ok"] is True
        assert cancel["active_background_tasks"] == 3
    finally:
        server.stop()
