"""Per-job ``jitter_seconds``: cron slots start a deterministic 0..N seconds late."""

from __future__ import annotations

import importlib
import json
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

# One fixed nominal slot used by every spread test (UTC; run_tests sets TZ=UTC).
SLOT = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
FIXED_SALT = "cron-jitter-test-salt"


@pytest.fixture()
def cron_home(tmp_path, monkeypatch):
    """Isolated Intellect root + cron store for one test."""
    root = tmp_path / "intellect-root"
    cron_dir = root / "cron"
    cron_dir.mkdir(parents=True)
    monkeypatch.setenv("INTELLECT_HOME", str(root))
    monkeypatch.setattr("cron.jobs.CRON_DIR", cron_dir)
    monkeypatch.setattr("cron.jobs.JOBS_FILE", cron_dir / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", cron_dir / "output")
    return root


@pytest.fixture()
def fixed_salt(cron_home):
    """Pre-seed the profile salt so fixed job ids yield deterministic offsets."""
    salt = cron_home / "cron" / "spread_salt"
    salt.write_text(FIXED_SALT, encoding="utf-8")
    return FIXED_SALT


@pytest.fixture()
def clock(monkeypatch):
    """Mutable clock patched into cron.jobs (the scheduler's _intellect_now only logs)."""
    state = {"now": SLOT - timedelta(minutes=2)}
    monkeypatch.setattr("cron.jobs._intellect_now", lambda: state["now"])
    return state


def _raw_cron_job(job_id: str, *, jitter_seconds: int = 300) -> dict:
    """Complete persisted cron job record with a fixed id (for deterministic hashes)."""
    return {
        "id": job_id,
        "name": job_id,
        "prompt": f"digest {job_id}",
        "skills": [],
        "skill": None,
        "model": None,
        "provider": None,
        "base_url": None,
        "script": None,
        "no_agent": False,
        "context_from": None,
        "schedule": {"kind": "cron", "expr": "0 9 * * *", "display": "0 9 * * *"},
        "schedule_display": "0 9 * * *",
        "repeat": {"times": None, "completed": 0},
        "enabled": True,
        "state": "scheduled",
        "paused_at": None,
        "paused_reason": None,
        "created_at": (SLOT - timedelta(minutes=2)).isoformat(),
        "next_run_at": SLOT.isoformat(),
        "last_run_at": None,
        "last_status": None,
        "last_error": None,
        "last_delivery_error": None,
        "deliver": "local",
        "origin": None,
        "enabled_toolsets": None,
        "workdir": None,
        "profile": None,
        "blueprint_id": None,
        "jitter_seconds": jitter_seconds,
    }


def _cron_job_for_schedule(
    job_id: str,
    expr: str,
    first_slot: datetime,
    *,
    jitter_seconds: int,
) -> dict:
    """Raw cron job with a fixed id/schedule/first slot for deterministic simulations."""
    job = _raw_cron_job(job_id, jitter_seconds=jitter_seconds)
    job["schedule"] = {"kind": "cron", "expr": expr, "display": expr}
    job["schedule_display"] = expr
    job["next_run_at"] = first_slot.isoformat()
    job["created_at"] = (first_slot - timedelta(minutes=2)).isoformat()
    return job


def _slot_sequence(expr: str, first_slot: datetime, count: int) -> list[datetime]:
    """Nominal cron occurrences starting at *first_slot*."""
    from croniter import croniter

    cron = croniter(expr, first_slot)
    slots = [first_slot]
    for _ in range(count - 1):
        slots.append(cron.get_next(datetime))
    return slots


def _simulate_ticks(clock, job: dict, desired: list[datetime]):
    """Drive the real due-scan/advance/mark functions at a 60s tick cadence.

    Ticks are aligned +30s after nominal minute slots (the review's reproducer
    phase). Idle gaps between slots are skipped to keep multi-day simulations
    fast; every tick around a slot (including the hold window) is evaluated.
    """
    from croniter import croniter
    from cron.jobs import (
        advance_next_run,
        get_due_jobs,
        get_job,
        mark_job_run,
        save_jobs,
    )
    from cron.occurrences import spread_offset_seconds

    save_jobs([job])
    job_id = job["id"]
    expr = job["schedule"]["expr"]
    desired_iso = [slot.isoformat() for slot in desired]
    desired_set = set(desired_iso)
    last_offset = spread_offset_seconds(job, desired_iso[-1])
    horizon = desired[-1] + timedelta(seconds=last_offset + 120)

    fired: list[tuple[str, datetime, int]] = []
    fired_iso: list[str] = []
    tick = desired[0] + timedelta(seconds=30)
    while tick <= horizon and set(desired_iso) - set(fired_iso):
        clock["now"] = tick
        due = get_due_jobs()
        for due_job in due:
            assert due_job["id"] == job_id
            fired.append(
                (
                    due_job["next_run_at"],
                    tick,
                    due_job.get("_spread_seconds", 0),
                )
            )
            fired_iso.append(due_job["next_run_at"])
            advance_next_run(job_id)
            mark_job_run(job_id, True)
        next_run = datetime.fromisoformat(get_job(job_id)["next_run_at"])
        if not due and next_run > tick:
            # Nothing due/held now; jump to the first tick of the next slot.
            tick = next_run + timedelta(seconds=30)
        else:
            tick += timedelta(seconds=60)

    for slot_iso, fired_at, spread in fired:
        assert spread >= 0
        nxt = croniter(expr, datetime.fromisoformat(slot_iso)).get_next(datetime)
        assert fired_at < nxt, (
            f"slot {slot_iso} fired at {fired_at}, at/after next occurrence {nxt}"
        )
    for slot_iso in desired_iso:
        assert fired_iso.count(slot_iso) == 1, (
            f"slot {slot_iso} fired {fired_iso.count(slot_iso)} times; all={fired_iso}"
        )
    assert set(fired_iso) == desired_set, f"unexpected fired slots: {fired_iso}"
    assert len(fired_iso) == len(set(fired_iso))
    return fired


# -- validation ----------------------------------------------------------------------------------


class TestJitterValidation:
    @pytest.mark.parametrize("value", [None, "", "  ", 0, "0"])
    def test_empty_or_zero_means_no_jitter(self, value):
        from cron.jobs_time import normalize_jitter_seconds

        assert normalize_jitter_seconds(value) is None

    @pytest.mark.parametrize("value, expected", [(1, 1), ("120", 120), (3600, 3600), (300.0, 300)])
    def test_whole_seconds_are_accepted(self, value, expected):
        from cron.jobs_time import normalize_jitter_seconds

        assert normalize_jitter_seconds(value) == expected

    @pytest.mark.parametrize("value", [3601, -1, "-5", "5m", 1.5, True, False, [], "abc"])
    def test_invalid_values_are_rejected(self, value):
        from cron.jobs_time import normalize_jitter_seconds

        with pytest.raises(ValueError, match="jitter_seconds"):
            normalize_jitter_seconds(value)


# -- storage / tool plumbing ---------------------------------------------------------------------


class TestJitterStorageAndTool:
    def test_create_stores_jitter_and_omits_it_when_unset(self, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_job

        with_jitter = create_job(prompt="digest", schedule="0 9 * * *", jitter_seconds=300)
        without = create_job(prompt="digest", schedule="0 9 * * *")
        zero = create_job(prompt="digest", schedule="0 9 * * *", jitter_seconds=0)

        assert get_job(with_jitter["id"])["jitter_seconds"] == 300
        assert "jitter_seconds" not in get_job(without["id"])
        assert "jitter_seconds" not in get_job(zero["id"])

    def test_create_rejects_invalid_jitter_without_saving(self, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, load_jobs

        with pytest.raises(ValueError, match="jitter_seconds"):
            create_job(prompt="digest", schedule="0 9 * * *", jitter_seconds=7200)
        assert load_jobs() == []

    def test_update_sets_clears_and_validates_jitter(self, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_job, update_job

        job = create_job(prompt="digest", schedule="0 9 * * *")
        update_job(job["id"], {"jitter_seconds": "90"})
        assert get_job(job["id"])["jitter_seconds"] == 90

        update_job(job["id"], {"jitter_seconds": 0})
        assert "jitter_seconds" not in get_job(job["id"])

        update_job(job["id"], {"jitter_seconds": 300})
        with pytest.raises(ValueError, match="jitter_seconds"):
            update_job(job["id"], {"jitter_seconds": 3601})
        assert get_job(job["id"])["jitter_seconds"] == 300

    def test_cronjob_tool_create_update_and_schema(self, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import get_job
        from tools.cronjob_tools import CRONJOB_SCHEMA, cronjob

        prop = CRONJOB_SCHEMA["parameters"]["properties"]["jitter_seconds"]
        assert prop["type"] == "integer"
        assert prop["minimum"] == 0
        assert prop["maximum"] == 3600
        assert "jitter_seconds" in prop["description"] or "3600" in prop["description"]

        created = json.loads(
            cronjob(
                action="create",
                prompt="digest",
                schedule="0 9 * * *",
                jitter_seconds=120,
            )
        )
        assert created["success"] is True
        job_id = created["job_id"]
        assert get_job(job_id)["jitter_seconds"] == 120
        assert created["job"]["jitter_seconds"] == 120

        listed = json.loads(cronjob(action="list"))
        assert listed["jobs"][0]["jitter_seconds"] == 120

        updated = json.loads(cronjob(action="update", job_id=job_id, jitter_seconds=0))
        assert updated["success"] is True
        assert "jitter_seconds" not in get_job(job_id)
        assert "jitter_seconds" not in updated["job"]

        invalid = json.loads(cronjob(action="update", job_id=job_id, jitter_seconds=7200))
        assert invalid["success"] is False
        assert "jitter_seconds" in invalid["error"]
        assert "jitter_seconds" not in get_job(job_id)


# -- deterministic spread ------------------------------------------------------------------------


class TestDeterministicSpread:
    def test_jitter_zero_and_omitted_never_delay(self, clock, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_due_jobs

        jobs = [
            create_job(prompt="omitted", schedule="0 9 * * *"),
            create_job(prompt="zero", schedule="0 9 * * *", jitter_seconds=0),
        ]
        clock["now"] = SLOT

        due = get_due_jobs()

        assert {j["id"] for j in due} == {j["id"] for j in jobs}
        # Pre-jitter jobs keep their exact shape and are never held or stamped.
        assert all("_spread_seconds" not in j for j in due)
        assert all(j["next_run_at"] == SLOT.isoformat() for j in due)
        assert not (cron_home / "cron" / "spread_salt").exists()

    def test_offsets_are_late_only_stable_across_restart_and_fire_once(
        self, clock, cron_home, monkeypatch
    ):
        pytest.importorskip("croniter")
        import cron.jobs as jobs_mod
        import cron.occurrences as occ_mod
        from cron.occurrences import spread_offset_seconds

        fleet = [
            jobs_mod.create_job(
                prompt=f"digest {i}", schedule="0 9 * * *", jitter_seconds=300
            )
            for i in range(8)
        ]
        offsets = {
            j["id"]: spread_offset_seconds(jobs_mod.get_job(j["id"]), SLOT.isoformat())
            for j in fleet
        }
        assert all(0 <= o <= 300 for o in offsets.values())
        assert len(set(offsets.values())) > 1, "a synchronized slot should not collapse to one offset"

        salt_path = cron_home / "cron" / "spread_salt"
        salt_before = salt_path.read_text(encoding="utf-8")
        assert salt_before
        assert stat.S_IMODE(os.stat(salt_path).st_mode) == 0o600

        # Simulated restart: fresh module state over the same persisted store.
        occ_mod = importlib.reload(occ_mod)
        jobs_mod = importlib.reload(jobs_mod)
        clock["now"] = SLOT - timedelta(minutes=2)
        monkeypatch.setattr(jobs_mod, "_intellect_now", lambda: clock["now"])
        after_restart = {
            jid: occ_mod.spread_offset_seconds(jobs_mod.get_job(jid), SLOT.isoformat())
            for jid in offsets
        }
        assert after_restart == offsets
        assert salt_path.read_text(encoding="utf-8") == salt_before

        fired: dict[str, list[int]] = {}
        for step in range(-15, 331, 15):
            clock["now"] = SLOT + timedelta(seconds=step)
            for job in jobs_mod.get_due_jobs():
                fired.setdefault(job["id"], []).append(step)
                assert job["_spread_seconds"] == offsets[job["id"]]
                assert job["_scheduled_instant"] == SLOT.isoformat()
                assert job["next_run_at"] == SLOT.isoformat()
                # What run_due() does before executing: advance the slot so it
                # can never fire twice.
                assert jobs_mod.advance_next_run(job["id"]) is True

        assert set(fired) == set(offsets)
        for jid, steps in fired.items():
            assert len(steps) == 1, f"{jid} fired {steps}"
            assert offsets[jid] <= steps[0] < offsets[jid] + 15

    def test_manual_trigger_one_shot_and_interval_are_not_delayed(self, clock, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import advance_next_run, create_job, get_due_jobs, get_job, trigger_job

        # Manual trigger: stamped now, never held even though jitter is set.
        manual = create_job(
            prompt="manual", schedule="0 9 * * *", jitter_seconds=300, name="manual"
        )
        clock["now"] = SLOT - timedelta(seconds=10)
        triggered = trigger_job(manual["id"])
        assert triggered["manual_run_at"] == triggered["next_run_at"]
        assert triggered["next_run_at"] == (SLOT - timedelta(seconds=10)).isoformat()

        due = get_due_jobs()
        assert [j["id"] for j in due] == [manual["id"]]
        assert due[0]["_spread_seconds"] == 0

        # Advancing the manual fire (just after the nominal slot, so the next
        # run is tomorrow) clears the marker.
        clock["now"] = SLOT + timedelta(seconds=1)
        assert advance_next_run(manual["id"]) is True
        assert "manual_run_at" not in get_job(manual["id"])

        # One-shot: exact at its timestamp, no spread.
        once = create_job(
            prompt="once", schedule=SLOT.isoformat(), jitter_seconds=300, name="once"
        )
        # Interval: due slot is exact, no spread.
        clock["now"] = SLOT - timedelta(hours=1)
        interval = create_job(
            prompt="interval", schedule="every 1h", jitter_seconds=300, name="interval"
        )
        assert interval["next_run_at"] == SLOT.isoformat()

        clock["now"] = SLOT
        due = {j["id"]: j for j in get_due_jobs()}
        assert manual["id"] not in due
        assert once["id"] in due and interval["id"] in due
        assert due[once["id"]]["_spread_seconds"] == 0
        assert due[interval["id"]]["_spread_seconds"] == 0

    def test_offset_boundary_holds_before_and_fires_at_offset(self, clock, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_due_jobs, get_job
        from cron.occurrences import spread_offset_seconds

        clock["now"] = SLOT - timedelta(minutes=2)
        for _ in range(20):
            job = create_job(prompt="boundary", schedule="0 9 * * *", jitter_seconds=300)
            offset = spread_offset_seconds(get_job(job["id"]), SLOT.isoformat())
            if offset > 0:
                break
            # A zero hash is possible (~1/301); drop it and retry with a fresh id.
            from cron.jobs import remove_job

            remove_job(job["id"])
        else:
            pytest.fail("could not create a cron job with a non-zero spread offset")
        assert 0 < offset <= 300

        clock["now"] = SLOT + timedelta(seconds=offset - 1)
        assert job["id"] not in {j["id"] for j in get_due_jobs()}
        assert get_job(job["id"])["next_run_at"] == SLOT.isoformat(), (
            "a held slot must keep its nominal identity (not be fast-forwarded)"
        )

        # catch_up=True (external trigger) fires exactly, never held.
        catch_up_due = get_due_jobs(catch_up=True)
        assert [j["id"] for j in catch_up_due] == [job["id"]]
        assert catch_up_due[0]["_spread_seconds"] == 0
        assert get_job(job["id"])["next_run_at"] == SLOT.isoformat()

        clock["now"] = SLOT + timedelta(seconds=offset)
        due = get_due_jobs()
        assert [j["id"] for j in due] == [job["id"]]
        assert due[0]["_spread_seconds"] == offset
        assert due[0]["_scheduled_instant"] == SLOT.isoformat()
        assert get_job(job["id"])["next_run_at"] == SLOT.isoformat()

    def test_spread_is_capped_below_catch_up_window(self, clock, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_due_jobs, get_job
        from cron.occurrences import spread_offset_seconds

        # Create 30s before SLOT so the next every-minute slot is exactly SLOT.
        clock["now"] = SLOT - timedelta(seconds=30)
        # every-minute cron has interval 60s: there is no room for a delay that
        # still fires before the next occurrence, so the bound is 0.
        job = create_job(prompt="every minute", schedule="* * * * *", jitter_seconds=3600)
        assert get_job(job["id"])["next_run_at"] == SLOT.isoformat()
        offset = spread_offset_seconds(get_job(job["id"]), SLOT.isoformat())
        assert offset == 0

        # The slot fires on the first tick with no hold and is not booked as missed.
        clock["now"] = SLOT + timedelta(seconds=61)
        due = get_due_jobs()
        assert [j["id"] for j in due] == [job["id"]]
        assert due[0]["_spread_seconds"] == offset
        stored = get_job(job["id"])
        assert stored["next_run_at"] == SLOT.isoformat()
        assert stored.get("state") == "scheduled"

    def test_genuinely_missed_jittered_job_still_fast_forwards(self, clock, cron_home):
        pytest.importorskip("croniter")
        from cron.jobs import create_job, get_due_jobs, get_job

        clock["now"] = SLOT - timedelta(minutes=2)
        job = create_job(prompt="daily", schedule="0 9 * * *", jitter_seconds=300)

        # Daily grace = 7200s. Delayed by 2h+1s: genuinely missed, so it must
        # fast-forward exactly as it did before jitter existed.
        clock["now"] = SLOT + timedelta(seconds=7201)
        assert get_due_jobs() == []
        stored = get_job(job["id"])
        assert stored["next_run_at"] != SLOT.isoformat()
        assert stored["state"] == "scheduled"


class TestSchedulerBatchSpread:
    def test_batch_due_at_one_slot_spreads_across_ticks(self, cron_home, fixed_salt, clock):
        """A 12-job batch due at one slot must not all start in the same tick."""
        pytest.importorskip("croniter")
        from cron.jobs import get_job, save_jobs
        from cron.occurrences import spread_offset_seconds
        from cron.scheduler import tick

        batch = [_raw_cron_job(f"job-{i:02d}") for i in range(12)]
        save_jobs(batch)
        offsets = {
            job["id"]: spread_offset_seconds(job, SLOT.isoformat()) for job in batch
        }
        # Fixed ids + fixed salt -> deterministic spread across several tick buckets.
        assert all(0 <= o <= 300 for o in offsets.values())
        assert len(set(offsets.values())) > 1

        clock["now"] = SLOT
        fired: dict[str, int] = {}
        step_state = {"step": 0}

        def mock_run_job(job):
            fired[job["id"]] = step_state["step"]
            return (True, "output", "response", None)

        lock_dir = cron_home / "cron"
        lock_file = lock_dir / ".tick.lock"
        with patch("cron.scheduler._intellect_now", lambda: clock["now"]), \
             patch("cron.scheduler.load_config", return_value={}), \
             patch("cron.scheduler._get_lock_paths", return_value=(lock_dir, lock_file)), \
             patch("cron.scheduler.run_job", side_effect=mock_run_job), \
             patch("cron.scheduler.save_job_output", return_value="/tmp/out.md"), \
             patch("cron.scheduler._deliver_result", return_value=None):
            for step in range(0, 301, 60):
                clock["now"] = SLOT + timedelta(seconds=step)
                step_state["step"] = step
                tick(verbose=False)

        ticks = list(range(0, 301, 60))
        expected = {
            jid: min(t for t in ticks if t >= offset) for jid, offset in offsets.items()
        }
        assert fired == expected
        assert len(fired) == len(batch)
        per_tick: dict[int, int] = {}
        for step in fired.values():
            per_tick[step] = per_tick.get(step, 0) + 1
        assert len(per_tick) > 1, f"the batch was not spread: {per_tick}"
        assert max(per_tick.values()) < len(batch), f"whole batch started in one tick: {per_tick}"

        for job in batch:
            stored = get_job(job["id"])
            assert stored["repeat"]["completed"] == 1
            assert stored["next_run_at"] != SLOT.isoformat()
        # No stale manual marker was introduced by the scheduled runs.
        assert all("manual_run_at" not in get_job(job["id"]) for job in batch)

    def test_every_minute_jittered_job_fires_ten_consecutive_slots_via_tick(
        self, cron_home, fixed_salt, clock
    ):
        """Review P1-4 reproducer: 10 consecutive ``* * * * *`` slots all fire."""
        pytest.importorskip("croniter")
        from cron.jobs import get_job, save_jobs
        from cron.scheduler import tick

        job = _cron_job_for_schedule(
            "every-minute", "* * * * *", SLOT, jitter_seconds=3600
        )
        save_jobs([job])
        fired: list[tuple[str, datetime]] = []

        def mock_run_job(job):
            fired.append((job["next_run_at"], clock["now"]))
            return (True, "output", "response", None)

        lock_dir = cron_home / "cron"
        lock_file = lock_dir / ".tick.lock"
        with patch("cron.scheduler._intellect_now", lambda: clock["now"]), \
             patch("cron.scheduler.load_config", return_value={}), \
             patch("cron.scheduler._get_lock_paths", return_value=(lock_dir, lock_file)), \
             patch("cron.scheduler.run_job", side_effect=mock_run_job), \
             patch("cron.scheduler.save_job_output", return_value="/tmp/out.md"), \
             patch("cron.scheduler._deliver_result", return_value=None):
            for step in range(10):
                clock["now"] = SLOT + timedelta(seconds=30 + 60 * step)
                tick(verbose=False)

        expected_slots = [
            (SLOT + timedelta(minutes=i)).isoformat() for i in range(10)
        ]
        assert [slot for slot, _ in fired] == expected_slots
        for slot_iso, fired_at in fired:
            assert fired_at == datetime.fromisoformat(slot_iso) + timedelta(seconds=30)
        stored = get_job("every-minute")
        assert stored["repeat"]["completed"] == 10
        assert stored["next_run_at"] == (SLOT + timedelta(minutes=10)).isoformat()


class TestIntervalBoundedSpread:
    def test_every_minute_and_short_periods_have_safe_bounds(
        self, cron_home, fixed_salt
    ):
        pytest.importorskip("croniter")
        from cron.occurrences import spread_offset_seconds, spread_slot_grace_seconds

        cases = [
            ("* * * * *", 3600, 0),
            ("*/2 * * * *", 3600, 59),
            ("*/5 * * * *", 3600, 90),
            ("0 9 * * *", 3600, 3600),
        ]
        for expr, jitter, max_expected in cases:
            grace = spread_slot_grace_seconds(
                {"kind": "cron", "expr": expr}, SLOT.isoformat()
            )
            for i in range(10):
                job = _cron_job_for_schedule(
                    f"bound-{expr.replace(' ', '_')}-{i}",
                    expr,
                    SLOT,
                    jitter_seconds=jitter,
                )
                offset = spread_offset_seconds(job, SLOT.isoformat())
                assert 0 <= offset <= max_expected, (
                    f"{expr} offset {offset} exceeds safe bound {max_expected}"
                )
                if expr == "* * * * *":
                    assert offset == 0
                    assert grace == 120
        # Grace is derived from the slot's own interval, clamped 120s..2h.
        assert spread_slot_grace_seconds(
            {"kind": "cron", "expr": "*/5 * * * *"}, SLOT.isoformat()
        ) == 150
        assert spread_slot_grace_seconds(
            {"kind": "cron", "expr": "0 9 * * *"}, SLOT.isoformat()
        ) == 7200

    @pytest.mark.parametrize(
        "expr, first_slot, slot_count, jitter, job_id",
        [
            ("* * * * *", SLOT, 10, 3600, "every-minute"),
            ("*/2 * * * *", SLOT, 6, 3600, "jitter-2min"),
            ("*/5 * * * *", SLOT, 4, 3600, "jitter-5min"),
            ("0 9 * * *", SLOT, 3, 300, "jitter-daily"),
            (
                "0 9 * * 1,2,4",
                datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc),
                4,
                600,
                "jitter-weekday",
            ),
        ],
    )
    def test_multi_slot_simulation_never_loses_a_slot(
        self, clock, cron_home, fixed_salt, expr, first_slot, slot_count, jitter, job_id
    ):
        pytest.importorskip("croniter")
        from croniter import croniter
        from cron.occurrences import spread_offset_seconds

        job = _cron_job_for_schedule(
            job_id, expr, first_slot, jitter_seconds=jitter
        )
        desired = _slot_sequence(expr, first_slot, slot_count)

        # Every slot's offset stays within the interval/grace-derived bound.
        for slot in desired:
            offset = spread_offset_seconds(job, slot.isoformat())
            nxt = croniter(expr, slot).get_next(datetime)
            interval = int((nxt - slot).total_seconds())
            grace = max(120, min(interval // 2, 7200))
            bound = min(
                jitter,
                max(0, grace - 60),
                max(0, interval - 60 - 1),
            )
            assert 0 <= offset <= bound, (
                f"{expr} slot {slot.isoformat()}: offset {offset} > bound {bound}"
            )

        fired = _simulate_ticks(clock, job, desired)
        assert [slot for slot, _, _ in fired] == [
            slot.isoformat() for slot in desired
        ]
        from cron.jobs import get_job

        assert get_job(job_id)["repeat"]["completed"] == slot_count

    def test_irregular_schedule_uses_slot_interval_and_grace(
        self, clock, cron_home, fixed_salt
    ):
        """10:50 is followed by ~22h; its bound/grace must not be sampled from now."""
        pytest.importorskip("croniter")
        from cron.jobs import get_due_jobs, get_job, save_jobs
        from cron.occurrences import spread_offset_seconds, spread_slot_grace_seconds

        expr = "*/10 9-10 * * *"
        ten_fifty = datetime(2026, 12, 17, 10, 50, tzinfo=timezone.utc)
        job = _cron_job_for_schedule(
            "irregular-1", expr, SLOT, jitter_seconds=600
        )
        assert spread_slot_grace_seconds({"kind": "cron", "expr": expr}, SLOT.isoformat()) == 300
        assert (
            spread_slot_grace_seconds(
                {"kind": "cron", "expr": expr}, ten_fifty.isoformat()
            )
            == 7200
        )
        offset = spread_offset_seconds(job, ten_fifty.isoformat())
        assert 300 < offset <= 600, (
            "the 10:50 slot should be allowed a spread beyond the 300s "
            f"now-sampled grace (got {offset})"
        )

        held_job = {**job, "next_run_at": ten_fifty.isoformat()}
        save_jobs([held_job])
        clock["now"] = ten_fifty + timedelta(seconds=301)
        assert get_due_jobs() == [], "held slot must not be fast-forwarded as missed"
        stored = get_job(job["id"])
        assert stored["next_run_at"] == ten_fifty.isoformat()
        assert stored["state"] == "scheduled"

        clock["now"] = ten_fifty + timedelta(seconds=offset)
        due = get_due_jobs()
        assert [j["id"] for j in due] == [job["id"]]
        assert due[0]["_spread_seconds"] == offset
        assert due[0]["_scheduled_instant"] == ten_fifty.isoformat()
        assert due[0]["next_run_at"] == ten_fifty.isoformat()

        # Multi-slot run across two mornings (12 slots day 1 + next day 09:00).
        desired = _slot_sequence(expr, SLOT, 13)
        fired = _simulate_ticks(clock, job, desired)
        assert [slot for slot, _, _ in fired] == [
            slot.isoformat() for slot in desired
        ]

    def test_missing_croniter_or_bad_expression_returns_zero_bound(
        self, cron_home, fixed_salt, monkeypatch
    ):
        from cron.occurrences import spread_offset_seconds

        job = _cron_job_for_schedule("daily", "0 9 * * *", SLOT, jitter_seconds=300)
        monkeypatch.setattr("cron.jobs.HAS_CRONITER", False)
        assert spread_offset_seconds(job, SLOT.isoformat()) == 0

        monkeypatch.setattr("cron.jobs.HAS_CRONITER", True)
        bad = dict(job)
        bad["schedule"] = {"kind": "cron", "expr": "not a cron expression", "display": "x"}
        assert spread_offset_seconds(bad, SLOT.isoformat()) == 0

    def test_same_slot_repeated_scans_keep_offset_and_identity(
        self, clock, cron_home, fixed_salt
    ):
        pytest.importorskip("croniter")
        from cron.jobs import get_due_jobs, get_job, save_jobs
        from cron.occurrences import spread_offset_seconds

        job = _cron_job_for_schedule(
            "stable-slot", "0 9 * * *", SLOT, jitter_seconds=300
        )
        offset = spread_offset_seconds(job, SLOT.isoformat())
        assert 0 < offset <= 300
        save_jobs([job])

        for seconds in (0, offset // 2, offset - 1, offset // 2):
            clock["now"] = SLOT + timedelta(seconds=seconds)
            assert get_due_jobs() == []
            assert get_job(job["id"])["next_run_at"] == SLOT.isoformat()
            assert spread_offset_seconds(job, SLOT.isoformat()) == offset

        clock["now"] = SLOT + timedelta(seconds=offset)
        due = get_due_jobs()
        assert len(due) == 1
        assert due[0]["_spread_seconds"] == offset
        assert due[0]["_scheduled_instant"] == SLOT.isoformat()
        assert due[0]["next_run_at"] == SLOT.isoformat()


class TestSpreadSaltAtomicity:
    def test_first_create_is_atomic_0600_and_leaves_no_temp_files(self, cron_home):
        from cron.occurrences import _spread_salt

        salt_path = cron_home / "cron" / "spread_salt"
        assert not salt_path.exists()
        salt = _spread_salt()
        assert salt and salt == salt_path.read_text(encoding="utf-8").strip()
        assert stat.S_IMODE(os.stat(salt_path).st_mode) == 0o600
        assert _spread_salt() == salt
        assert [p.name for p in salt_path.parent.iterdir() if p.name != "spread_salt"] == []

    @pytest.mark.parametrize(
        "corrupt",
        [b"", b"   \n", b"bad salt\nsecond line", b"\xff\xfe\x00"],
    )
    def test_empty_or_corrupt_salt_self_heals(self, cron_home, corrupt):
        from cron.occurrences import _spread_salt

        salt_path = cron_home / "cron" / "spread_salt"
        salt_path.write_bytes(corrupt)
        salt = _spread_salt()
        assert salt
        assert salt == salt_path.read_text(encoding="utf-8").strip()
        assert all(not ch.isspace() for ch in salt)
        assert stat.S_IMODE(os.stat(salt_path).st_mode) == 0o600
        assert _spread_salt() == salt
        assert [p.name for p in salt_path.parent.iterdir() if p.suffix == ".tmp"] == []

    def test_concurrent_creation_and_self_heal_converge(self, cron_home):
        from cron.occurrences import _spread_salt

        salt_path = cron_home / "cron" / "spread_salt"

        def run_concurrently():
            barrier = threading.Barrier(12)

            def worker(_index):
                barrier.wait()
                return _spread_salt()

            with ThreadPoolExecutor(max_workers=12) as pool:
                return list(pool.map(worker, range(12)))

        salts = run_concurrently()
        assert len(set(salts)) == 1 and salts[0]
        assert salts[0] == salt_path.read_text(encoding="utf-8").strip()
        assert stat.S_IMODE(os.stat(salt_path).st_mode) == 0o600

        # Empty legacy file + concurrent self-heal also converges on one salt.
        salt_path.write_bytes(b"")
        healed = run_concurrently()
        assert len(set(healed)) == 1 and healed[0]
        assert _spread_salt() == healed[0]
        assert stat.S_IMODE(os.stat(salt_path).st_mode) == 0o600
        assert [p.name for p in salt_path.parent.iterdir() if p.suffix == ".tmp"] == []
