"""R-06 hardening: /background + /review under external drain and shutdown drain.

Covers:
- external drain blocks NEW background/review work commands (registry check +
  handler-level guard), while already-running background work keeps running;
- /background and /review tasks are tracked in ``_background_work_tasks``
  (with ``_background_tasks`` kept in sync for compatibility);
- graceful shutdown/restart drain waits for background work until the drain
  timeout; only on timeout are lingering tasks cancelled/reaped.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import Platform
from gateway.hooks import HookRegistry
from gateway.infrastructure_handlers import EXTERNAL_DRAIN_REFUSAL_MESSAGE
from gateway.platforms.base import MessageEvent
from gateway.run import GatewayRunner
from gateway.session import SessionSource
from tests.gateway.restart_test_helpers import make_restart_runner


def _event(text: str) -> MessageEvent:
    return MessageEvent(
        text=text,
        source=SessionSource(
            platform=Platform.TELEGRAM,
            user_id="12345",
            chat_id="67890",
            user_name="testuser",
        ),
        message_id="m1",
    )


def _make_bg_runner() -> GatewayRunner:
    runner = object.__new__(GatewayRunner)
    runner.adapters = {}
    runner._voice_mode = {}
    runner._session_db = None
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._running_agents = {}
    runner._background_tasks = set()
    runner._background_work_tasks = {}
    runner._external_drain_active = False
    runner.session_store = MagicMock()
    runner.hooks = HookRegistry()
    return runner


# ── external drain gating ────────────────────────────────────────────────


def test_external_drain_blocks_new_background_and_review_commands():
    runner = _make_bg_runner()
    runner._external_drain_active = True
    for text in (
        "/background do work",
        "/bg do work",
        "/btw do work",
        "/review focus area",
        "/rev focus area",
        "/queue later",
        "/steer nudge",
        "/retry",
    ):
        assert runner._is_external_drain_blocked_command(_event(text)) is True, text
    for text in (
        "/status",
        "/stop",
        "/approve",
        "/deny",
        "/new",
        "/help",
        "/agents",
        "/delegations list",
    ):
        assert runner._is_external_drain_blocked_command(_event(text)) is False, text


@pytest.mark.asyncio
async def test_background_and_review_handlers_refuse_under_external_drain():
    runner = _make_bg_runner()
    runner._external_drain_active = True

    bg = await runner._handle_background_command(_event("/background do work"))
    assert bg == EXTERNAL_DRAIN_REFUSAL_MESSAGE
    rv = await runner._handle_review_command(_event("/review"))
    assert rv == EXTERNAL_DRAIN_REFUSAL_MESSAGE
    assert runner._active_background_work_tasks() == []
    assert runner._background_tasks == set()


@pytest.mark.asyncio
async def test_external_drain_keeps_running_background_work_alive():
    runner = _make_bg_runner()
    started = asyncio.Event()
    release = asyncio.Event()

    async def work():
        started.set()
        await release.wait()
        return "done"

    task = asyncio.create_task(work())
    runner._track_background_work_task("bg_keep", task)
    await started.wait()

    runner._enter_external_drain()
    assert runner._external_drain_active is True
    assert not task.done() and not task.cancelled()
    assert runner._background_work_count() == 1

    release.set()
    assert await task == "done"
    await asyncio.sleep(0)
    assert runner._background_work_tasks == {}
    assert runner._background_work_count() == 0


# ── tracking ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_background_and_review_tasks_are_tracked_and_cleaned():
    runner = _make_bg_runner()
    release = asyncio.Event()
    seen: list[str] = []

    async def fake_bg(*args, **kwargs):
        seen.append("bg")
        await release.wait()

    async def fake_review(*args, **kwargs):
        seen.append("review")
        await release.wait()

    runner._run_background_task = fake_bg
    runner._run_review_task = fake_review

    bg_reply = await runner._handle_background_command(
        _event("/background summarize the logs")
    )
    rv_reply = await runner._handle_review_command(_event("/review security"))
    assert "Background task started" in bg_reply
    assert "Starting code review" in rv_reply

    assert len(runner._background_work_tasks) == 2
    assert len(runner._background_tasks) == 2
    assert runner._background_work_count() == 2
    ids = list(runner._background_work_tasks)
    assert any(tid.startswith("bg_") for tid in ids)
    assert any(tid.startswith("review_") for tid in ids)

    release.set()
    await asyncio.gather(*list(runner._background_work_tasks.values()))
    await asyncio.sleep(0)
    assert runner._background_work_tasks == {}
    assert runner._background_tasks == set()
    assert sorted(seen) == ["bg", "review"]


# ── drain wait / timeout semantics ────────────────────────────────────────


@pytest.mark.asyncio
async def test_drain_active_agents_waits_for_background_work():
    runner, _adapter = make_restart_runner()
    runner._background_work_tasks = {}
    runner._update_runtime_status = MagicMock()
    finished = asyncio.Event()

    async def work():
        await asyncio.sleep(0.12)
        finished.set()
        return "ok"

    task = asyncio.create_task(work())
    runner._track_background_work_task("bg_slow", task)

    snapshot, timed_out = await runner._drain_active_agents(1.0)

    assert snapshot == {}
    assert timed_out is False
    assert finished.is_set()
    assert task.done() and not task.cancelled()
    assert await task == "ok"


@pytest.mark.asyncio
async def test_drain_active_agents_times_out_for_stuck_background_work():
    runner, _adapter = make_restart_runner()
    runner._background_work_tasks = {}
    task = asyncio.create_task(asyncio.sleep(10))
    runner._track_background_work_task("bg_stuck", task)
    try:
        _snapshot, timed_out = await runner._drain_active_agents(0.03)
        assert timed_out is True
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_gateway_stop_waits_for_background_work_then_completes():
    runner, adapter = make_restart_runner()
    runner._background_work_tasks = {}
    runner._restart_drain_timeout = 1.0
    adapter.disconnect = AsyncMock()
    completed = asyncio.Event()

    async def work():
        await asyncio.sleep(0.12)
        completed.set()
        return "bg-done"

    task = asyncio.create_task(work())
    runner._track_background_work_task("bg_stop", task)

    with (
        patch("gateway.status.remove_pid_file"),
        patch("gateway.status.write_runtime_status"),
        patch.object(runner, "_interrupt_running_agents") as interrupt_mock,
    ):
        await runner.stop()

    assert completed.is_set()
    assert task.done() and not task.cancelled()
    assert await task == "bg-done"
    interrupt_mock.assert_not_called()
    assert runner._shutdown_event.is_set() is True


@pytest.mark.asyncio
async def test_gateway_stop_cancels_background_work_after_drain_timeout():
    runner, adapter = make_restart_runner()
    runner._background_work_tasks = {}
    runner._restart_drain_timeout = 0.05
    adapter.disconnect = AsyncMock()

    task = asyncio.create_task(asyncio.sleep(10))
    runner._track_background_work_task("bg_timeout", task)

    with (
        patch("gateway.status.remove_pid_file"),
        patch("gateway.status.write_runtime_status"),
    ):
        await runner.stop()

    assert task.cancelled()
    assert task.done()
    assert runner._background_work_tasks == {}
    assert runner._shutdown_event.is_set() is True
