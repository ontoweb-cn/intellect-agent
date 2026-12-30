"""Review fixes: drain marker robustness, safe writes, locking and conditional API.

Covers review P2-2 (robust reads / fail-safe status), P2-3 (no symlink
following + permissions), P2-4 (cross-process lock + stale-owner recheck
under lock), and the conditional API consumed by CLI/update (P2-5):
``only_if_inactive`` / ``expected_requested_at`` / ``expected_owner_pid`` with
``removed`` / ``superseded`` semantics.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from gateway import drain_control
from gateway.control_socket import ControlSocketServer, query_control_socket
from gateway.drain_control import (
    DRAIN_CANCEL_VERB,
    DRAIN_REQUEST_VERB,
    DrainControl,
    _clear_stale_owner_marker,
    _marker_lock,
    cancel_drain,
    clear_drain_request,
    drain_lock_path,
    drain_request_path,
    drain_requested,
    drain_status,
    read_drain_request,
    request_drain,
    write_drain_request,
)
from gateway.supervisor import Supervisor, SupervisorDrainControl


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    return proc.pid


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# ── P2-2: robust reads / expiration ──────────────────────────────────────


def test_non_utf8_marker_fails_safe_and_is_cleanable():
    path = drain_request_path()
    path.write_bytes(b'\xff\xfe{"action":"drain","principal":"x"}')

    assert read_drain_request() == {}
    state = drain_status()
    assert state["draining"] is True
    assert state["marker_present"] is True
    assert state["marker_error"] == "invalid_encoding"
    assert state["timestamp_source"] == "mtime"
    assert drain_requested() is True

    # Bounded by mtime: an old corrupt marker expires instead of wedging.
    old = time.time() - 10_000
    os.utime(path, (old, old))
    state = drain_status()
    assert state["draining"] is False
    assert state["expired"] is True
    assert drain_requested() is False

    # A fresh corrupt marker can be cleaned by unconditional cancel.
    os.utime(path, None)
    result = cancel_drain()
    assert result["ok"] is True
    assert result["removed"] is True
    assert result["superseded"] is False
    assert result["draining"] is False
    assert not path.exists()


def test_oversized_marker_fails_safe_and_can_be_overwritten():
    path = drain_request_path()
    path.write_bytes(b'{"pad":"' + b"a" * 20_000 + b'"}')

    state = drain_status()
    assert state["draining"] is True
    assert state["marker_error"] == "too_large"
    assert state["timestamp_source"] == "mtime"
    assert drain_requested() is True
    assert read_drain_request() == {}

    # A conditional create must not overwrite an active (corrupt) marker.
    cond = request_drain(principal="updater", only_if_inactive=True)
    assert cond["ok"] is True
    assert cond["already_draining"] is True
    assert cond["not_modified"] is True
    assert path.read_bytes().startswith(b'{"pad"')

    # An unconditional request replaces the corrupt marker cleanly.
    fresh = request_drain(principal="cli", reason="maintenance")
    assert fresh["ok"] is True
    assert fresh["draining"] is True
    assert read_drain_request()["principal"] == "cli"
    assert _mode(path) == 0o600


def test_symlink_marker_is_not_followed_and_is_removed_safely(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-touch", encoding="utf-8")
    path = drain_request_path()
    path.symlink_to(victim)

    state = drain_status()
    assert state["draining"] is True
    assert state["marker_error"] == "symlink"

    with pytest.raises(OSError, match="non-regular"):
        write_drain_request(principal="attacker")
    with pytest.raises(OSError, match="non-regular"):
        request_drain(principal="attacker")
    assert victim.read_text(encoding="utf-8") == "do-not-touch"
    assert path.is_symlink()

    # Unconditional cancel unlinks the link itself, never the target.
    assert clear_drain_request() is True
    assert not path.exists()
    assert not path.is_symlink()
    assert victim.read_text(encoding="utf-8") == "do-not-touch"
    assert drain_status()["marker_present"] is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
def test_fifo_marker_is_present_corrupt_and_refuses_overwrite():
    path = drain_request_path()
    os.mkfifo(path)
    try:
        state = drain_status()
        assert state["marker_present"] is True
        assert state["marker_error"] == "not_regular_file"
        assert state["draining"] is True
        with pytest.raises(OSError, match="non-regular"):
            write_drain_request(principal="cli")
        # Unconditional cancel can unlink the FIFO.
        result = cancel_drain()
        assert result["ok"] is True
        assert result["removed"] is True
        assert not path.exists()
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def test_directory_marker_is_present_corrupt_and_clearable_when_empty():
    path = drain_request_path()
    path.mkdir()
    try:
        state = drain_status()
        assert state["marker_present"] is True
        assert state["marker_error"] == "not_regular_file"
        assert state["draining"] is True
        with pytest.raises(OSError, match="non-regular"):
            write_drain_request(principal="cli")
        result = cancel_drain()
        assert result["ok"] is True
        assert result["removed"] is True
        assert not path.exists()
    finally:
        if path.exists():
            try:
                path.rmdir()
            except OSError:
                pass


def test_future_requested_at_is_clamped_and_cannot_bypass_max_age(monkeypatch):
    path = drain_request_path()
    real_now = drain_control._utc_now()
    slightly_future = (real_now + timedelta(seconds=10)).isoformat()
    path.write_text(
        json.dumps(
            {
                "action": "drain",
                "requested_at": slightly_future,
                "principal": "future",
            }
        ),
        encoding="utf-8",
    )
    state = drain_status()
    assert state["draining"] is True
    assert state["requested_at_clamped"] is True
    assert state["age_seconds"] is not None and state["age_seconds"] >= 0
    assert state["expires_at"] is not None
    # Clamped to now => expires within one max-age window.
    expires = drain_control._parse_iso(state["expires_at"])
    assert expires is not None
    assert (
        expires - real_now
    ).total_seconds() <= drain_control.DRAIN_REQUEST_MAX_AGE_SECONDS + 5

    # Advancing the clock beyond max-age expires the clamped marker.
    monkeypatch.setattr(
        drain_control,
        "_utc_now",
        lambda: real_now + timedelta(seconds=4000),
    )
    state = drain_status()
    assert state["expired"] is True
    assert state["draining"] is False
    assert drain_requested() is False

    # An extreme year-9999 timestamp is clamped too (no ValueError/overflow).
    path.write_text(
        json.dumps(
            {
                "action": "drain",
                "requested_at": "9999-12-31T23:59:59+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(drain_control, "_utc_now", lambda: real_now)
    state = drain_status()
    assert state["draining"] is True
    assert state["requested_at_clamped"] is True


def test_extreme_past_and_malformed_timestamps_do_not_raise():
    path = drain_request_path()
    path.write_text(
        json.dumps({"action": "drain", "requested_at": "0001-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    state = drain_status()
    assert state["draining"] is False
    assert state["expired"] is True
    assert drain_status()["drain_requested"] is False

    # Absurdly long / non-ISO timestamps fall back to mtime with no exception.
    for bad in ("9" * 500, "not-a-date", 12345, {"nested": True}):
        path.write_text(
            json.dumps({"action": "drain", "requested_at": bad}), encoding="utf-8"
        )
        state = drain_status()
        assert state["draining"] is True
        assert state["timestamp_source"] == "mtime"


def test_corrupt_json_and_non_object_payload_fail_safe():
    path = drain_request_path()
    for raw, expected_error in ((b"not-json", "invalid_json"), (b"[1,2,3]", "invalid_payload")):
        path.write_bytes(raw)
        state = drain_status()
        assert state["draining"] is True
        assert state["marker_error"] == expected_error
        assert read_drain_request() == {}
        assert drain_requested() is True
    result = cancel_drain()
    assert result["ok"] is True
    assert result["removed"] is True


def test_read_permission_oserror_is_present_corrupt(monkeypatch):
    path = drain_request_path()
    write_drain_request(principal="user")
    real_open = os.open

    def deny_marker_open(p, flags, *args, **kwargs):
        if Path(p) == path:
            raise PermissionError(13, "Permission denied", str(p))
        return real_open(p, flags, *args, **kwargs)

    monkeypatch.setattr(drain_control.os, "open", deny_marker_open)
    assert read_drain_request() == {}
    state = drain_status()
    assert state["draining"] is True
    assert state["marker_present"] is True
    assert state["marker_error"] == "read_error"
    assert state["timestamp_source"] == "mtime"
    assert drain_requested() is True
    # The marker can still be removed even though reading it failed.
    result = cancel_drain()
    assert result["ok"] is True
    assert result["removed"] is True
    assert not path.exists()


def test_invalid_epoch_type_is_not_treated_as_reboot():
    path = drain_request_path()
    path.write_text(
        json.dumps(
            {
                "action": "drain",
                "requested_at": drain_control._utc_now().isoformat(),
                "epoch": ["bogus"],
            }
        ),
        encoding="utf-8",
    )
    state = drain_status()
    assert state["epoch_stale"] is False
    assert state["draining"] is True
    assert state["marker_error"] == "invalid_epoch"


def test_read_functions_never_raise_on_unexpected_errors(monkeypatch):
    path = drain_request_path()
    path.write_text("{}", encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(drain_control, "_read_marker_unlocked", boom)
    state = drain_status()
    # Fail-safe: unknown marker state must report draining, never not-draining.
    assert state["draining"] is True
    assert state["drain_requested"] is True
    assert state["marker_error"] == "status_error"
    assert drain_requested() is True

    def os_boom(*_args, **_kwargs):
        raise OSError("io")

    monkeypatch.setattr(drain_control, "_read_marker_unlocked", os_boom)
    assert read_drain_request() == {}


def test_absent_home_reads_are_side_effect_free(tmp_path):
    home = tmp_path / "nope"
    assert read_drain_request(home=home) is None
    state = drain_status(home=home)
    assert state["marker_present"] is False
    assert state["draining"] is False
    assert not home.exists()


# ── P2-3: safe atomic write + permissions ────────────────────────────────


def test_write_permissions_atomic_replace_and_no_tmp_leftovers(tmp_path):
    home = tmp_path / "home"
    path = drain_request_path(home=home)
    payload = write_drain_request(principal="ops", reason="maint", home=home)
    assert payload["principal"] == "ops"
    assert _mode(path) == 0o600
    assert _mode(home) == 0o700
    assert not list(home.glob("*.tmp"))
    assert not list(home.glob(".drain_request.*.tmp"))
    assert _mode(drain_lock_path(home=home)) == 0o600

    # Pre-existing broad permissions are not preserved on rewrite.
    os.chmod(path, 0o644)
    assert _mode(path) == 0o644
    write_drain_request(principal="ops2", home=home)
    assert _mode(path) == 0o600
    assert read_drain_request(home=home)["principal"] == "ops2"


def test_existing_home_dir_is_tightened_to_0700_on_write(tmp_path):
    home = tmp_path / "legacy_home"
    home.mkdir(mode=0o755)
    os.chmod(home, 0o755)
    assert _mode(home) == 0o755
    write_drain_request(principal="cli", home=home)
    assert _mode(home) == 0o700
    assert _mode(drain_request_path(home=home)) == 0o600


def test_read_only_home_does_not_chmod_parent(tmp_path):
    home = tmp_path / "read_home"
    home.mkdir(mode=0o755)
    os.chmod(home, 0o755)
    drain_request_path(home=home).write_text(
        json.dumps({"action": "drain", "requested_at": drain_control._utc_now().isoformat()}),
        encoding="utf-8",
    )
    state = drain_status(home=home)
    assert state["draining"] is True
    assert _mode(home) == 0o755  # reads must not mutate permissions
    assert drain_lock_path(home=home).exists()


# ── P2-4: locking + stale-owner cleanup recheck ──────────────────────────


def test_marker_lock_is_reentrant_for_same_thread(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    with _marker_lock(home, create=True, required=True) as outer:
        assert outer is True
        with _marker_lock(home, create=True, required=True) as inner:
            assert inner is True


def test_marker_lock_serialises_across_processes(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    repo_root = Path(__file__).resolve().parents[2]
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from gateway.drain_control import _marker_lock\n"
        "home, ready, release = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])\n"
        "with _marker_lock(home, create=True, required=True):\n"
        "    ready.write_text('1')\n"
        "    while not release.exists():\n"
        "        time.sleep(0.02)\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(home), str(ready), str(release)],
        cwd=str(repo_root),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    acquired = threading.Event()
    errors: list[BaseException] = []

    def contender():
        try:
            with _marker_lock(home, create=True, required=True):
                acquired.set()
        except BaseException as exc:  # pragma: no cover - defensive
            errors.append(exc)

    try:
        deadline = time.monotonic() + 5.0
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists(), "child did not acquire the marker lock"
        thread = threading.Thread(target=contender, daemon=True)
        thread.start()
        # The child holds the lock; our contender must block (cross-process).
        assert not acquired.wait(0.25), "lock was not exclusive across processes"
        release.write_text("1")
        assert acquired.wait(3.0), "contender did not acquire lock after child exit"
        thread.join(timeout=1.0)
        assert not errors
        child.wait(timeout=5.0)
    finally:
        release.write_text("1")
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)


def test_stale_owner_cleanup_rechecks_inside_lock_and_preserves_replacement(
    monkeypatch,
):
    path = drain_request_path()
    # Replacement marker that is active/live (the "concurrent new request").
    write_drain_request(principal="new-user", owner_pid=os.getpid())
    replacement = read_drain_request()
    observed = {
        "action": "drain",
        "requested_at": "2020-01-01T00:00:00+00:00",
        "owner_pid": _dead_pid(),
        "principal": "old-dead-owner",
    }
    real_read = drain_control._read_marker_unlocked
    calls = {"n": 0}

    def interleaved_read(p):
        calls["n"] += 1
        if calls["n"] == 1:
            return True, dict(observed), None, os.lstat(p)
        return real_read(p)

    monkeypatch.setattr(drain_control, "_read_marker_unlocked", interleaved_read)
    state = drain_status()
    # Observed marker looked owner-stale, but cleanup re-read a replacement
    # inside the lock and refused to unlink it — and did not claim it cleared.
    assert state["owner_stale"] is True
    assert state["stale_owner_marker_cleared"] is False
    assert path.exists()
    assert read_drain_request() == replacement
    assert drain_requested() is True


def test_stale_owner_cleanup_reports_false_when_marker_already_gone():
    path = drain_request_path()
    observed = {"requested_at": "2020-01-01T00:00:00+00:00", "owner_pid": 999999}
    assert _clear_stale_owner_marker(path, observed) is False
    write_drain_request(principal="other", owner_pid=os.getpid())
    assert _clear_stale_owner_marker(path, observed) is False
    assert path.exists()


# ── P2-5 conditional core API ────────────────────────────────────────────


def test_only_if_inactive_does_not_overwrite_active_marker():
    owner = drain_control.current_owner_identity()
    first = request_drain(
        principal="user", reason="maintenance", owner_pid=owner["owner_pid"],
        owner_start_time=owner["owner_start_time"],
    )
    assert first["ok"] is True and first["already_draining"] is False

    second = request_drain(
        principal="updater", reason="update", only_if_inactive=True
    )
    assert second["ok"] is True
    assert second["already_draining"] is True
    assert second["not_modified"] is True
    assert second["principal"] == "user"
    assert second["reason"] == "maintenance"
    assert second["requested_at"] == first["requested_at"]
    assert second["owner_pid"] == owner["owner_pid"]
    on_disk = read_drain_request()
    assert on_disk["principal"] == "user"
    assert on_disk["requested_at"] == first["requested_at"]

    # Conditional cancel with a wrong expectation leaves the marker in place.
    wrong = cancel_drain(home=None, expected_requested_at="1999-01-01T00:00:00+00:00")
    assert wrong["ok"] is True
    assert wrong["removed"] is False
    assert wrong["superseded"] is True
    assert wrong["draining"] is True
    assert read_drain_request()["principal"] == "user"

    wrong_pid = cancel_drain(
        home=None,
        expected_requested_at=first["requested_at"],
        expected_owner_pid=os.getpid() + 1,
    )
    assert wrong_pid["ok"] is True
    assert wrong_pid["removed"] is False
    assert wrong_pid["superseded"] is True
    assert drain_request_path().exists()

    matched = cancel_drain(
        home=None,
        expected_requested_at=first["requested_at"],
        expected_owner_pid=owner["owner_pid"],
    )
    assert matched["ok"] is True
    assert matched["removed"] is True
    assert matched["superseded"] is False
    assert matched["draining"] is False
    assert not drain_request_path().exists()

    # Conditional cancel with no marker is an idempotent success.
    absent = cancel_drain(
        expected_requested_at=first["requested_at"],
        expected_owner_pid=owner["owner_pid"],
    )
    assert absent["ok"] is True
    assert absent["removed"] is False
    assert absent["superseded"] is False


def test_clear_drain_request_conditional_contract():
    write_drain_request(principal="user")
    marker = read_drain_request()
    assert clear_drain_request(expected_requested_at="nope") is False
    assert drain_request_path().exists()
    assert clear_drain_request(expected_owner_pid=os.getpid() + 1) is False
    assert drain_request_path().exists()
    assert (
        clear_drain_request(
            expected_requested_at=marker["requested_at"],
            expected_owner_pid=os.getpid() + 1,
        )
        is False
    )
    assert drain_request_path().exists()
    assert (
        clear_drain_request(
            expected_requested_at=marker["requested_at"],
            expected_owner_pid=None,
        )
        is True
    )
    assert not drain_request_path().exists()
    assert clear_drain_request(expected_requested_at=marker["requested_at"]) is False

    # Corrupt markers are only cleared by unconditional calls.
    drain_request_path().write_bytes(b"\xff\xfe")
    assert clear_drain_request(expected_requested_at=marker["requested_at"]) is False
    assert drain_request_path().exists()
    assert clear_drain_request() is True
    assert not drain_request_path().exists()


def test_expected_field_validation_rejects_bad_types():
    with pytest.raises(ValueError, match="expected_requested_at"):
        clear_drain_request(expected_requested_at=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="expected_owner_pid"):
        clear_drain_request(expected_owner_pid=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="only_if_inactive"):
        request_drain(only_if_inactive="yes")  # type: ignore[arg-type]


# ── control socket conditional API + fail-safe status ────────────────────


def test_socket_conditional_drain_request_and_cancel(tmp_path):
    owner = drain_control.current_owner_identity()
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    try:
        first = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={
                "principal": "user",
                "reason": "maintenance",
                "owner_pid": owner["owner_pid"],
                "owner_start_time": owner["owner_start_time"],
            },
        )
        assert first["ok"] is True and first["already_draining"] is False

        second = query_control_socket(
            DRAIN_REQUEST_VERB,
            timeout=2.0,
            path=server.path,
            params={
                "principal": "updater",
                "reason": "update",
                "only_if_inactive": True,
            },
        )
        assert second["ok"] is True
        assert second["already_draining"] is True
        assert second["not_modified"] is True
        assert second["principal"] == "user"
        assert second["reason"] == "maintenance"
        assert second["requested_at"] == first["requested_at"]
        assert second["owner_pid"] == owner["owner_pid"]
        assert read_drain_request()["principal"] == "user"

        # Mismatched expectation -> superseded, marker preserved, ok=True.
        mismatched = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={"expected_requested_at": "1999-01-01T00:00:00+00:00"},
        )
        assert mismatched["ok"] is True
        assert mismatched["removed"] is False
        assert mismatched["superseded"] is True
        assert mismatched["draining"] is True
        assert drain_request_path().exists()

        wrong_pid = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={
                "expected_requested_at": first["requested_at"],
                "expected_owner_pid": owner["owner_pid"] + 1,
            },
        )
        assert wrong_pid["ok"] is True
        assert wrong_pid["removed"] is False
        assert wrong_pid["superseded"] is True
        assert drain_request_path().exists()

        matched = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={
                "expected_requested_at": first["requested_at"],
                "expected_owner_pid": owner["owner_pid"],
            },
        )
        assert matched["ok"] is True
        assert matched["removed"] is True
        assert matched["superseded"] is False
        assert matched["draining"] is False
        assert not drain_request_path().exists()

        # Invalid conditional parameters are rejected with clear errors.
        for params, needle in (
            ({"only_if_inactive": "yes"}, "only_if_inactive"),
            ({"only_if_inactive": 1}, "only_if_inactive"),
            ({"expected_requested_at": 123}, "expected_requested_at"),
            ({"expected_requested_at": ""}, "expected_requested_at"),
            ({"expected_requested_at": "a" * 65}, "expected_requested_at"),
            ({"expected_requested_at": "x\ny"}, "expected_requested_at"),
            ({"expected_owner_pid": True}, "expected_owner_pid"),
            ({"expected_owner_pid": 0}, "expected_owner_pid"),
            ({"expected_owner_pid": "12"}, "expected_owner_pid"),
            ({"expected_owner_pid": 2**31}, "expected_owner_pid"),
        ):
            op = DRAIN_REQUEST_VERB if "only_if_inactive" in params else DRAIN_CANCEL_VERB
            resp = query_control_socket(
                op, timeout=2.0, path=server.path, params=params
            )
            assert resp["ok"] is False, (op, params, resp)
            assert needle in resp["error"], (op, params, resp)

        # drain-cancel still rejects owner_pid (not an allowed cancel param).
        legacy = query_control_socket(
            DRAIN_CANCEL_VERB,
            timeout=2.0,
            path=server.path,
            params={"owner_pid": os.getpid()},
        )
        assert legacy["ok"] is False
        assert "unexpected" in legacy["error"]
    finally:
        server.stop()


def test_socket_fail_safe_drain_status(tmp_path):
    class _BoomControl:
        def status(self):
            raise RuntimeError("drain state unavailable")

    server = ControlSocketServer(
        path=tmp_path / "ctl.sock", drain_control=_BoomControl()
    )
    assert server.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=server.path)
        assert status["ok"] is True
        # Fail-safe: unknown marker state must not report draining=false.
        assert status["draining"] is True
        assert status["drain_requested"] is True
        assert status["drain"]["marker_error"] == "status_error"
        assert status["drain"]["status_error"] is True
    finally:
        server.stop()

    class _EmptyControl:
        def status(self):
            return {}

    server2 = ControlSocketServer(
        path=tmp_path / "ctl2.sock", drain_control=_EmptyControl()
    )
    assert server2.start()
    try:
        status = query_control_socket("status", timeout=2.0, path=server2.path)
        assert status["draining"] is True
        assert status["drain_requested"] is True
        assert status["drain"]["marker_error"] == "status_error"
    finally:
        server2.stop()


# ── supervisor conditional fan-out ───────────────────────────────────────


def test_supervisor_conditional_request_and_cancel(tmp_path):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    owner = drain_control.current_owner_identity()
    stale = write_drain_request(
        principal="user",
        reason="maintenance",
        home=home_a,
        owner_pid=owner["owner_pid"],
        owner_start_time=owner["owner_start_time"],
    )
    sup = Supervisor([("a", home_a), ("b", home_b)])
    ctl = SupervisorDrainControl(sup)

    req = ctl.request(
        principal="updater",
        reason="update",
        owner_pid=owner["owner_pid"],
        owner_start_time=owner["owner_start_time"],
        only_if_inactive=True,
    )
    assert req["ok"] is True
    assert req["already_draining"] is True
    assert req["profiles"]["a"]["already_draining"] is True
    assert req["profiles"]["a"]["not_modified"] is True
    assert req["profiles"]["b"]["already_draining"] is False
    assert req["profiles"]["b"]["not_modified"] is False
    a_marker = read_drain_request(home=home_a)
    b_marker = read_drain_request(home=home_b)
    assert a_marker["principal"] == "user"
    assert a_marker["requested_at"] == stale["requested_at"]
    assert b_marker["principal"] == "updater"
    assert b_marker["reason"] == "update"
    assert b_marker["owner_pid"] == owner["owner_pid"]

    # Conditional cancel for b only: a's marker must be preserved as superseded.
    cancel = ctl.cancel(
        principal="updater",
        expected_requested_at=b_marker["requested_at"],
        expected_owner_pid=owner["owner_pid"],
    )
    assert cancel["ok"] is True
    assert cancel["removed"] is True
    assert cancel["superseded"] is True
    assert cancel["profiles"]["a"]["removed"] is False
    assert cancel["profiles"]["a"]["superseded"] is True
    assert cancel["profiles"]["b"]["removed"] is True
    assert cancel["profiles"]["b"]["superseded"] is False
    assert read_drain_request(home=home_a)["principal"] == "user"
    assert read_drain_request(home=home_b) is None
    assert cancel["draining"] is True

    # Unconditional cancel clears everything.
    cleared = ctl.cancel(principal="cli")
    assert cleared["ok"] is True
    assert cleared["removed"] is True
    assert cleared["draining"] is False
    assert read_drain_request(home=home_a) is None
    assert read_drain_request(home=home_b) is None
