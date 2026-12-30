"""Review fixes for gateway runner drain paths.

Covers:
* P1-3: queued / interrupt / steer / pending follow-ups must not start a new
  turn while an external drain (or shutdown draining) is active;
* P2-4: watcher reconciliation and control-socket callbacks serialise on the
  runner drain lock so stale snapshots cannot overwrite newer transitions;
* P2-2: watcher drain checks fail safe toward drain on errors;
* P2-6: /background and /review timeout cancellation interrupts the bound
  agent, notifies the chat, waits boundedly, and keeps tracking until the
  worker thread exits.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import threading
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.control_socket import ControlSocketServer, query_control_socket
from gateway.drain_control import (
    DRAIN_CANCEL_VERB,
    DRAIN_REQUEST_VERB,
    DrainControl,
)
from gateway.infrastructure_handlers import EXTERNAL_DRAIN_REFUSAL_MESSAGE
from gateway.platforms.base import (
    BasePlatformAdapter,
    MessageEvent,
    MessageType,
    SendResult,
)
from gateway.run import (
    GatewayRunner,
    _CronTickerDrainGate,
    _run_drain_control_watcher,
)
from gateway.session import SessionSource, build_session_key
from tests.gateway.restart_test_helpers import (
    make_restart_runner,
    make_restart_source,
)


class _RecordingAdapter(BasePlatformAdapter):
    def __init__(self):
        super().__init__(PlatformConfig(enabled=True, token="***"), Platform.TELEGRAM)
        self.sent: list[str] = []

    async def connect(self):
        return True

    async def disconnect(self):
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append(str(content))
        return SendResult(success=True, message_id="m1")

    async def send_typing(self, chat_id, metadata=None):
        return None

    async def get_chat_info(self, chat_id):
        return {"id": chat_id}


# ── P1-3: pending / queue / interrupt / steer follow-ups ─────────────────


def _make_agent_runner(adapter):
    gateway_run = importlib.import_module("gateway.run")
    GatewayRunner = gateway_run.GatewayRunner
    runner = object.__new__(GatewayRunner)
    runner.adapters = {adapter.platform: adapter}
    runner._voice_mode = {}
    runner._prefill_messages = []
    runner._ephemeral_system_prompt = ""
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._session_db = None
    runner._running_agents = {}
    runner._running_agents_ts = {}
    runner._session_run_generation = {}
    runner.hooks = SimpleNamespace(loaded_hooks=False)
    runner.config = SimpleNamespace(
        thread_sessions_per_user=False,
        group_sessions_per_user=False,
        stt_enabled=False,
    )
    runner._external_drain_active = False
    runner._draining = False
    runner._restart_requested = False
    runner._busy_input_mode = "interrupt"
    runner._queued_events = {}
    runner._background_work_tasks = {}
    runner._background_work_handles = {}
    runner._background_work_lock = threading.RLock()
    runner._background_tasks = set()
    runner._running = True
    return runner


def _fake_agent_cls(results):
    class _FakeAgent:
        instances: list = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.model = kwargs.get("model", "")
            self._interrupt_requested = False
            self.is_interrupted = False
            self.user_message = None
            type(self).instances.append(self)

        def interrupt(self, message=None):
            self._interrupt_requested = True
            self.is_interrupted = True

        def run_conversation(self, user_message=None, task_id=None, **kwargs):
            self.user_message = user_message
            if results:
                return results.pop(0)
            return {"final_response": "done", "messages": [], "api_calls": 1}

    return _FakeAgent


async def _run_agent_once(
    monkeypatch,
    tmp_path,
    results,
    *,
    external_drain=False,
    draining=False,
    pending_text=None,
    overflow_texts=None,
    interrupt_message=None,
):
    monkeypatch.setenv("intellect_TOOL_PROGRESS_MODE", "off")
    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    agent_cls = _fake_agent_cls(results)
    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = agent_cls
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = _RecordingAdapter()
    runner = _make_agent_runner(adapter)
    runner._external_drain_active = external_drain
    runner._draining = draining

    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_intellect_home", tmp_path)
    monkeypatch.setattr(
        gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "fake"}
    )

    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="42",
        chat_type="dm",
    )
    sk = build_session_key(source)
    if pending_text is not None:
        adapter._pending_messages[sk] = MessageEvent(
            text=pending_text,
            message_type=MessageType.TEXT,
            source=source,
            message_id="pending-1",
        )
    if overflow_texts:
        runner._queued_events[sk] = [
            MessageEvent(
                text=t,
                message_type=MessageType.TEXT,
                source=source,
                message_id=f"overflow-{i}",
            )
            for i, t in enumerate(overflow_texts)
        ]
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-drain",
        session_key=sk,
    )
    return runner, adapter, result, sk, agent_cls


@pytest.mark.asyncio
async def test_external_drain_discards_pending_followup_and_queue_overflow(
    monkeypatch, tmp_path
):
    runner, adapter, result, sk, agent_cls = await _run_agent_once(
        monkeypatch,
        tmp_path,
        [{"final_response": "first", "messages": [], "api_calls": 1}],
        external_drain=True,
        pending_text="queued follow up",
        overflow_texts=["overflow one", "overflow two"],
    )
    assert len(agent_cls.instances) == 1, "pending follow-up started a new turn"
    assert result["final_response"] == "first"
    assert sk not in adapter._pending_messages
    assert sk not in runner._queued_events


@pytest.mark.asyncio
async def test_external_drain_discards_interrupt_and_steer_followups(
    monkeypatch, tmp_path
):
    # Interrupt-absorbed follow-up (`interrupt_message`) would recurse.
    _r1, _a1, result1, _sk1, cls1 = await _run_agent_once(
        monkeypatch,
        tmp_path,
        [
            {
                "final_response": "",
                "messages": [],
                "api_calls": 1,
                "interrupted": True,
                "interrupt_message": "follow up after interrupt",
            }
        ],
        external_drain=True,
    )
    assert len(cls1.instances) == 1
    assert result1.get("final_response", "") == ""

    # Leftover /steer (`pending_steer`) would also recurse as a new turn.
    _r2, _a2, result2, _sk2, cls2 = await _run_agent_once(
        monkeypatch,
        tmp_path,
        [
            {
                "final_response": "",
                "messages": [],
                "api_calls": 1,
                "pending_steer": "steer follow up",
            }
        ],
        external_drain=True,
    )
    assert len(cls2.instances) == 1
    assert result2.get("final_response", "") == ""


@pytest.mark.asyncio
async def test_shutdown_draining_discards_pending_followup(monkeypatch, tmp_path):
    _runner, _adapter, _result, _sk, agent_cls = await _run_agent_once(
        monkeypatch,
        tmp_path,
        [{"final_response": "first", "messages": [], "api_calls": 1}],
        draining=True,
        pending_text="queued follow up",
    )
    assert len(agent_cls.instances) == 1


@pytest.mark.asyncio
async def test_pending_followup_still_runs_without_drain(monkeypatch, tmp_path):
    runner, adapter, result, sk, agent_cls = await _run_agent_once(
        monkeypatch,
        tmp_path,
        [
            {"final_response": "first", "messages": [], "api_calls": 1},
            {"final_response": "second", "messages": [], "api_calls": 1},
        ],
        pending_text="queued follow up",
    )
    assert len(agent_cls.instances) == 2
    assert agent_cls.instances[1].user_message == "queued follow up"
    assert result["final_response"] == "second"
    assert sk not in adapter._pending_messages


@pytest.mark.asyncio
async def test_background_and_review_handlers_refused_during_shutdown_draining():
    runner = _make_bg_runner(_RecordingAdapter())
    runner._draining = True
    event = MessageEvent(
        text="/background do work",
        message_type=MessageType.TEXT,
        source=make_restart_source("bg-chat"),
        message_id="m1",
    )
    bg = await runner._handle_background_command(event)
    assert "not accepting new work" in bg
    review_event = MessageEvent(
        text="/review",
        message_type=MessageType.TEXT,
        source=make_restart_source("bg-chat"),
        message_id="m2",
    )
    rv = await runner._handle_review_command(review_event)
    assert "not accepting new work" in rv
    assert runner._active_background_work_tasks() == []
    assert runner._active_background_work_handles() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("busy_mode", ["queue", "steer", "interrupt"])
async def test_busy_handler_refuses_steer_queue_and_interrupt_under_external_drain(
    busy_mode,
):
    runner, adapter = make_restart_runner()
    runner._external_drain_active = True
    runner._draining = False
    runner._busy_input_mode = busy_mode
    source = make_restart_source("busy-drain")
    sk = build_session_key(source)
    running_agent = MagicMock()
    runner._running_agents[sk] = running_agent
    adapter._send_with_retry = AsyncMock(return_value=MagicMock(success=True))
    event = MessageEvent(
        text="follow up",
        message_type=MessageType.TEXT,
        source=source,
        message_id="busy-1",
    )
    handled = await runner._handle_active_session_busy_message(event, sk)
    assert handled is True
    running_agent.interrupt.assert_not_called()
    running_agent.steer.assert_not_called()
    assert sk not in adapter._pending_messages
    assert (
        adapter._send_with_retry.await_args.kwargs["content"]
        == EXTERNAL_DRAIN_REFUSAL_MESSAGE
    )


# ── P2-4: runner drain lock / reconcile / fail-safe watcher ──────────────
# ── P2-4: runner drain lock / reconcile / fail-safe watcher ──────────────


class _WatcherRunner:
    """Minimal runner without the reconcile method (legacy fallback path)."""

    def __init__(self, active: bool = False) -> None:
        self._external_drain_active = active
        self.applied: list[bool] = []

    def _apply_external_drain_state(self, active: bool) -> None:
        self.applied.append(bool(active))
        self._external_drain_active = bool(active)


def test_runner_apply_external_drain_state_is_serialised_and_bumps_generation():
    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()

    runner._apply_external_drain_state(True)
    assert runner._external_drain_active is True
    assert runner._external_drain_generation == 1
    runner._apply_external_drain_state(True)  # idempotent, no extra bump
    assert runner._external_drain_generation == 1
    runner._apply_external_drain_state(False)
    assert runner._external_drain_active is False
    assert runner._external_drain_generation == 2

    # A concurrent apply waits for the runner drain lock.
    thread = threading.Thread(
        target=lambda: runner._apply_external_drain_state(True), daemon=True
    )
    with runner._get_external_drain_lock():
        thread.start()
        time.sleep(0.1)
        assert thread.is_alive()  # still blocked on the lock
        assert runner._external_drain_active is False
    thread.join(timeout=2.0)
    assert runner._external_drain_active is True
    assert runner._external_drain_generation == 3


def test_reconcile_serialises_watcher_and_socket_callback_no_stale_overwrite():
    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()

    read_entered = threading.Event()
    proceed = threading.Event()
    calls: list[int] = []

    def fake_read():
        calls.append(1)
        if len(calls) == 1:
            # Watcher captured a pre-drain snapshot, then stalls.
            read_entered.set()
            assert proceed.wait(2.0)
            return False
        return True  # socket drain is now on disk

    runner._read_external_drain_marker_active = fake_read
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        assert read_entered.wait(1.0)
        callback_done = threading.Event()

        def socket_callback():
            runner._reconcile_external_drain_from_marker(True)
            callback_done.set()

        cb_thread = threading.Thread(target=socket_callback, daemon=True)
        cb_thread.start()
        # Watcher holds the runner drain lock across "read marker + apply";
        # the socket callback must wait instead of racing ahead.
        assert not callback_done.wait(0.15), (
            "socket callback ran while watcher held the drain lock"
        )
        proceed.set()
        assert callback_done.wait(2.0), "socket callback did not complete"
        cb_thread.join(timeout=2.0)
        deadline = time.monotonic() + 2.0
        while not runner._external_drain_active and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runner._external_drain_active is True
        assert runner._external_drain_generation >= 1
    finally:
        stop.set()
        watcher.join(timeout=2.0)


def test_watcher_fallback_fails_safe_on_marker_read_error(monkeypatch):
    runner = _WatcherRunner(active=False)
    monkeypatch.setattr(
        "gateway.drain_control.drain_requested",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("marker unreadable")),
    )
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        deadline = time.monotonic() + 2.0
        while not runner._external_drain_active and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runner._external_drain_active is True
        assert runner.applied == [True]
    finally:
        stop.set()
        watcher.join(timeout=2.0)


def test_watcher_reconcile_fails_safe_on_read_error():
    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()
    runner._read_external_drain_marker_active = lambda: (_ for _ in ()).throw(
        RuntimeError("marker read exploded")
    )
    stop = threading.Event()
    watcher = threading.Thread(
        target=_run_drain_control_watcher,
        args=(stop, runner),
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    watcher.start()
    try:
        deadline = time.monotonic() + 2.0
        while not runner._external_drain_active and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runner._external_drain_active is True
    finally:
        stop.set()
        watcher.join(timeout=2.0)


def test_socket_drain_wired_to_reconciler_updates_real_runner(tmp_path):
    """Production wiring: on_change -> runner reconciler -> marker read + lock."""
    runner, _adapter = make_restart_runner()
    runner._running = True
    runner._draining = False
    runner._external_drain_active = False
    runner._update_runtime_status = MagicMock()
    server = ControlSocketServer(
        path=tmp_path / "ctl.sock",
        drain_control=DrainControl(
            on_change=runner._reconcile_external_drain_from_marker
        ),
    )
    assert server.start()
    try:
        req = query_control_socket(
            DRAIN_REQUEST_VERB, timeout=2.0, path=server.path
        )
        assert req["ok"] is True and req["draining"] is True
        assert runner._external_drain_active is True
        assert runner._external_drain_generation == 1

        cancel = query_control_socket(
            DRAIN_CANCEL_VERB, timeout=2.0, path=server.path
        )
        assert cancel["ok"] is True and cancel["draining"] is False
        assert runner._external_drain_active is False
        assert runner._external_drain_generation == 2
    finally:
        server.stop()


def test_cron_ticker_drain_gate_fails_safe_toward_holding():
    def boom():
        raise RuntimeError("marker read exploded")

    gate = _CronTickerDrainGate(boom)
    assert gate.allow_tick() is False
    # Once the check recovers, ticks resume.
    state = {"drained": False}
    gate2 = _CronTickerDrainGate(lambda: state["drained"])
    assert gate2.allow_tick() is True


# ── P2-6: background / review cancellation ───────────────────────────────


def _make_bg_runner(adapter=None):
    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: adapter} if adapter else {}
    runner._voice_mode = {}
    runner._session_db = None
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._running_agents = {}
    runner._running_agents_ts = {}
    runner._background_tasks = set()
    runner._background_work_tasks = {}
    runner._background_work_handles = {}
    runner._background_work_lock = threading.RLock()
    runner._external_drain_active = False
    runner._draining = False
    runner._running = True
    runner._update_runtime_status = MagicMock()
    runner._thread_metadata_for_source = MagicMock(return_value=None)
    runner.session_store = MagicMock()
    return runner


@pytest.mark.asyncio
async def test_cancel_background_work_interrupts_agents_notifies_and_keeps_tracking(
    monkeypatch,
):
    import gateway.agent_runner as agent_runner_mod

    monkeypatch.setattr(agent_runner_mod, "_BACKGROUND_CANCEL_WAIT_SECONDS", 1.0)
    adapter = _RecordingAdapter()
    runner = _make_bg_runner(adapter)
    source = make_restart_source("bg-chat")

    handles = {}
    agents = {}
    tasks = {}
    for tid, kind in (("bg_fake", "background"), ("rev_fake", "review")):
        handle = runner._ensure_background_work_handle(tid)
        handle.update({"kind": kind, "source": source, "adapter": adapter})
        agent = MagicMock()
        handle["agent"] = agent
        handle["submitted"] = True
        handle["thread_started"] = True
        handle["thread_finished"] = False
        task = asyncio.create_task(asyncio.sleep(10))
        runner._track_background_work_task(tid, task)
        handles[tid] = handle
        agents[tid] = agent
        tasks[tid] = task

    loop = asyncio.get_running_loop()
    seen_active_counts: list[int] = []
    loop.call_later(
        0.15, lambda: seen_active_counts.append(len(runner._active_background_work_handles()))
    )
    loop.call_later(
        0.35, lambda: runner._finish_background_worker("bg_fake", handles["bg_fake"])
    )
    loop.call_later(
        0.45, lambda: runner._finish_background_worker("rev_fake", handles["rev_fake"])
    )

    count = await runner._cancel_background_work_tasks("Gateway shutting down")

    assert count == 2
    assert seen_active_counts == [2], "handles must stay tracked until worker threads exit"
    for tid, handle in handles.items():
        assert handle["cancel_event"].is_set()
        assert handle["cancelled"] is True
        assert agents[tid].interrupt.call_args.args == ("Gateway shutting down",)
        assert handle["thread_finished"] is True
    assert "bg_fake" not in runner._background_work_handles
    assert "rev_fake" not in runner._background_work_handles
    assert all(
        "cancelled after drain timeout" in m for m in adapter.sent
    ), adapter.sent
    assert any("Background task bg_fake" in m for m in adapter.sent)
    assert any("Code review rev_fake" in m for m in adapter.sent)
    assert all(t.cancelled() for t in tasks.values())


@pytest.mark.asyncio
async def test_unresponsive_background_thread_stays_tracked(monkeypatch):
    import gateway.agent_runner as agent_runner_mod

    monkeypatch.setattr(agent_runner_mod, "_BACKGROUND_CANCEL_WAIT_SECONDS", 0.15)
    adapter = _RecordingAdapter()
    runner = _make_bg_runner(adapter)
    source = make_restart_source("bg-stuck")

    handle = runner._ensure_background_work_handle("bg_stuck")
    handle.update({"kind": "background", "source": source, "adapter": adapter})
    agent = MagicMock()
    handle["agent"] = agent
    handle["submitted"] = True
    handle["thread_started"] = True
    handle["thread_finished"] = False
    task = asyncio.create_task(asyncio.sleep(10))
    runner._track_background_work_task("bg_stuck", task)

    count = await runner._cancel_background_work_tasks("Gateway restarting")

    assert count == 1
    assert task.cancelled()
    assert agent.interrupt.call_args.args == ("Gateway restarting",)
    # Sync thread still running: handle remains visible/tracked.
    assert "bg_stuck" in runner._background_work_handles
    assert runner._background_work_count() == 1
    assert len(runner._active_background_work_handles()) == 1
    assert adapter.sent and "drain timeout" in adapter.sent[0]

    # Once the worker thread finally exits, tracking is released.
    runner._finish_background_worker("bg_stuck", handle)
    assert "bg_stuck" not in runner._background_work_handles
    assert runner._background_work_count() == 0


@pytest.mark.asyncio
async def test_run_background_task_binds_agent_and_cancel_interrupts_it(monkeypatch):
    import gateway.agent_runner as agent_runner_mod

    monkeypatch.setattr(agent_runner_mod, "_BACKGROUND_CANCEL_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(
        agent_runner_mod, "_load_gateway_config", lambda: {"agent": {}}, raising=False
    )
    monkeypatch.setattr(
        agent_runner_mod, "_platform_config_key", lambda platform: "telegram", raising=False
    )
    monkeypatch.setattr(
        "intellect_cli.tools_config._get_platform_tools",
        lambda user_config, platform_key: set(),
    )

    class _BlockingAgent:
        started = threading.Event()
        interrupted = threading.Event()
        reason = None

        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def interrupt(self, message=None):
            type(self).reason = message
            type(self).interrupted.set()

        def run_conversation(self, user_message=None, task_id=None):
            type(self).started.set()
            assert type(self).interrupted.wait(3.0)
            return {"final_response": "", "messages": [], "api_calls": 1}

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = _BlockingAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = _RecordingAdapter()
    runner = _make_bg_runner(adapter)
    runner._resolve_session_agent_runtime = lambda source, user_config: (
        "fake-model",
        {"api_key": "fake"},
    )
    runner._resolve_session_reasoning_config = lambda source: None
    runner._load_service_tier = lambda: None
    runner._resolve_turn_agent_config = lambda prompt, model, runtime: {
        "model": model,
        "runtime": runtime,
        "request_overrides": None,
    }
    runner._cleanup_agent_resources = MagicMock()
    source = make_restart_source("bg-live")

    task = asyncio.create_task(
        runner._run_background_task("do the thing", source, "bg_live")
    )
    runner._track_background_work_task("bg_live", task)
    try:
        started = await asyncio.to_thread(_BlockingAgent.started.wait, 2.0)
        assert started, "background worker thread never started"
        handle = runner._background_work_handles["bg_live"]
        assert handle["agent"] is not None

        count = await runner._cancel_background_work_tasks("Gateway shutting down")
        assert count == 1
        assert _BlockingAgent.reason == "Gateway shutting down"
        assert _BlockingAgent.interrupted.is_set()
        assert adapter.sent and "drain timeout" in adapter.sent[0]
        # The asyncio wrapper was cancelled; worker thread unwinds and cleanup
        # runs, then the handle is finalized.
        deadline = asyncio.get_running_loop().time() + 2.0
        while "bg_live" in runner._background_work_handles and (
            asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.02)
        assert "bg_live" not in runner._background_work_handles
        assert runner._background_work_count() == 0
    finally:
        if not task.done():
            task.cancel()
        try:
            await task
        except BaseException:
            pass
