#!/usr/bin/env python3
"""Updater-side driver for the R-06 real multi-process E2E.

This script runs in its OWN process (separate from the gateway and from the
orchestrator) and exercises the real update-side helpers from
``intellect_cli.gateway``:

  restart             begin_update_gateway_drain() -> real detached restart
                      watcher + real SIGUSR1 graceful restart -> wait for the
                      replacement gateway -> end_update_gateway_drain().
  hold                begin_update_gateway_drain(), write a ready file, then
                      sleep until the orchestrator SIGKILLs this process
                      (simulates an updater killed mid-restart).
  write-owner-marker  request_gateway_drain() with explicit owner_pid/start
                      time while no gateway is running, then sleep until
                      SIGKILLed (simulates a dead-owner marker that a new
                      gateway must ignore/clean at startup).

The code-update steps of ``intellect update`` (git fetch/pull, pip/uv install)
are deliberately NOT executed here; only the update drain/restart helper path
runs against real gateway processes. See r06-multiprocess-e2e.py for the
orchestrator and report.

Safety guard: the driver refuses to start unless ``INTELLECT_HOME`` and
``HOME`` point at a disposable isolated temp location (or the caller sets
``R06_ALLOW_NON_TEMP_HOME=1`` for an explicitly non-real home). It never
runs against the real ``~/.intellect`` or a real profile under it, and it
verifies the target PID against the isolated control socket before sending
SIGUSR1.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import intellect_cli.gateway as gateway_cli  # noqa: E402
from gateway.control_socket import query_control_socket  # noqa: E402
from gateway.drain_control import (  # noqa: E402
    current_owner_identity,
    drain_request_path,
    drain_status,
    read_drain_request,
    request_drain,
)


_ALLOW_NON_TEMP_HOME_ENV = "R06_ALLOW_NON_TEMP_HOME"
_TEMP_ROOT_CANDIDATES = (
    "/tmp",
    "/private/tmp",
    "/var/tmp",
    "/var/folders",
)


def _resolve_path(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return path


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _temp_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for raw in (*_TEMP_ROOT_CANDIDATES, tempfile.gettempdir(), os.environ.get("R06_TEMP_ROOT")):
        if not raw:
            continue
        resolved = _resolve_path(Path(raw))
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _is_under_temp_root(path: Path) -> bool:
    resolved = _resolve_path(path)
    return any(_is_within(resolved, root) and resolved != root for root in _temp_roots())


def _home_candidates() -> list[Path]:
    candidates: list[Path] = []
    for raw in (
        os.environ.get("HOME"),
        os.environ.get("R06_FAKE_HOME"),
        os.environ.get("R06_REAL_HOME"),
    ):
        if raw:
            candidates.append(_resolve_path(Path(raw)))
    try:
        import pwd

        candidates.append(_resolve_path(Path(pwd.getpwuid(os.getuid()).pw_dir)))
    except Exception:
        pass
    try:
        candidates.append(_resolve_path(Path.home()))
    except Exception:
        pass
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def _assert_isolated_driver_home(home: Path) -> None:
    """Hard guard: this driver may only run against a disposable isolated home.

    The driver writes real drain markers and sends real SIGUSR1 restart signals.
    Pointing it at the real ``~/.intellect`` (or a profile under it) would
    drain/restart production gateways. Refuse unless INTELLECT_HOME (and HOME,
    so profile discovery cannot see real agents) live in a temp directory, or
    the caller explicitly opts into a non-temp disposable home. Even with the
    override, a real ``<home>/.intellect`` path is always rejected.
    """
    raw_home = os.environ.get("INTELLECT_HOME", "").strip()
    if not raw_home:
        raise RuntimeError(
            "refusing to run: INTELLECT_HOME is not set (must point to a "
            "disposable isolated home under a temp directory)"
        )
    home_resolved = _resolve_path(home)
    allow_non_temp = os.environ.get(_ALLOW_NON_TEMP_HOME_ENV) == "1"
    candidates = _home_candidates()

    for candidate in candidates:
        forbidden = candidate / ".intellect"
        if home_resolved == candidate or _is_within(home_resolved, forbidden):
            raise RuntimeError(
                "refusing to run against the real user home/Intellect home "
                f"{home_resolved}; this driver must only touch an isolated "
                "temporary INTELLECT_HOME"
            )
    if not _is_under_temp_root(home_resolved):
        if ".intellect" in home_resolved.parts:
            raise RuntimeError(
                f"refusing to run against {home_resolved}: paths named "
                ".intellect are reserved for real homes"
            )
        if not allow_non_temp:
            raise RuntimeError(
                f"refusing to run against non-temp INTELLECT_HOME {home_resolved}; "
                "use a tmp_path-style home or set R06_ALLOW_NON_TEMP_HOME=1 for "
                "an explicitly disposable non-real home"
            )

    env_home = os.environ.get("HOME", "").strip()
    if env_home:
        resolved_env_home = _resolve_path(Path(env_home))
        forbidden_home = [candidate / ".intellect" for candidate in candidates]
        if any(
            resolved_env_home == forbidden or _is_within(resolved_env_home, forbidden)
            for forbidden in forbidden_home
        ):
            raise RuntimeError(
                f"refusing to run with HOME={resolved_env_home}: set HOME to "
                "a disposable fake home under a temp directory"
            )
        if not _is_under_temp_root(resolved_env_home) and not allow_non_temp:
            raise RuntimeError(
                f"refusing to run with non-temp HOME={resolved_env_home}; set "
                "HOME to a disposable fake home (the E2E orchestrator does) or "
                "set R06_ALLOW_NON_TEMP_HOME=1 only for an isolated disposable "
                "environment"
            )


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _summarize_status(status) -> dict:
    if not isinstance(status, dict):
        return {}
    runtime = status.get("runtime_status")
    runtime = runtime if isinstance(runtime, dict) else {}
    drain = status.get("drain")
    drain = drain if isinstance(drain, dict) else {}
    return {
        "ok": status.get("ok"),
        "op": status.get("op"),
        "pid": status.get("pid"),
        "draining": status.get("draining"),
        "drain_requested": status.get("drain_requested"),
        "owner_pid": status.get("owner_pid"),
        "owner_start_time": status.get("owner_start_time"),
        "owner_alive": status.get("owner_alive"),
        "owner_stale": status.get("owner_stale"),
        "active_background_tasks": status.get("active_background_tasks"),
        "gateway_state": runtime.get("gateway_state"),
        "active_agents": runtime.get("active_agents"),
        "marker_present": drain.get("marker_present"),
        "principal": drain.get("principal"),
        "reason": drain.get("reason"),
        "expires_at": drain.get("expires_at"),
    }


def _socket_status(home: Path, timeout: float = 1.5) -> dict:
    return (
        query_control_socket(
            "status",
            timeout=timeout,
            path=home / "gateway.control.sock",
        )
        or {}
    )


def _wait_for(predicate, timeout: float, interval: float = 0.2):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
        except Exception:
            last = None
        if last:
            return last
        time.sleep(interval)
    return last


def _mode_restart(home: Path, result_path: Path) -> dict:
    expected_pid = int(os.environ["R06_EXPECTED_PID"])
    result: dict = {
        "mode": "restart",
        "driver_pid": os.getpid(),
        "expected_old_pid": expected_pid,
        "home": str(home),
        "checks": {},
    }
    # Verify the PID we are about to signal belongs to the gateway serving the
    # isolated home (never signal an unrelated/reused PID). The control socket
    # identify response is authoritative for this isolated home.
    ident = query_control_socket(
        "identify", timeout=1.5, path=home / "gateway.control.sock"
    )
    if (
        not isinstance(ident, dict)
        or ident.get("ok") is not True
        or ident.get("pid") != expected_pid
    ):
        result["ok"] = False
        result["checks"]["expected_pid_matches_isolated_gateway"] = False
        result["error"] = (
            "refusing to signal pid "
            f"{expected_pid}: isolated gateway identify returned "
            f"pid={(ident or {}).get('pid') if isinstance(ident, dict) else None}"
        )
        return result
    try:
        from gateway.status import get_process_start_time

        observed_start = get_process_start_time(expected_pid)
        recorded_start = ident.get("start_time")
        if (
            observed_start is not None
            and recorded_start is not None
            and int(observed_start) != int(recorded_start)
        ):
            result["ok"] = False
            result["checks"]["expected_pid_matches_isolated_gateway"] = False
            result["error"] = (
                f"refusing to signal pid {expected_pid}: process start time "
                "does not match the isolated gateway identify record"
            )
            return result
    except Exception:
        pass
    result["checks"]["expected_pid_matches_isolated_gateway"] = True
    owner = current_owner_identity()
    result["owner_identity"] = owner

    token = gateway_cli.begin_update_gateway_drain()
    result["token"] = token
    result["checks"]["begin_returned_token"] = token is not None
    owned = (token or {}).get("owned") or []
    result["checks"]["token_owned_default"] = any(
        isinstance(entry, dict) and entry.get("home") == str(home)
        for entry in owned
    )
    result["checks"]["owner_pid_matches_driver"] = (
        (token or {}).get("owner_pid") == os.getpid()
    )

    marker = read_drain_request(home=home)
    result["marker_before_restart"] = marker
    result["checks"]["marker_has_owner"] = bool(
        isinstance(marker, dict)
        and marker.get("owner_pid") == os.getpid()
        and marker.get("owner_start_time") == owner.get("owner_start_time")
    )
    pre = _socket_status(home)
    result["pre_restart_status"] = _summarize_status(pre)
    result["checks"]["pre_restart_draining"] = (
        pre.get("draining") is True
        and pre.get("drain_requested") is True
        and pre.get("pid") == expected_pid
        and (pre.get("runtime_status") or {}).get("gateway_state") == "draining"
    )

    # Real update manual-gateway ordering: launch detached restart watcher
    # first, then send SIGUSR1 and wait for the old process to exit gracefully.
    from intellect_cli.gateway import (
        _graceful_restart_via_sigusr1,
        launch_detached_profile_gateway_restart,
    )

    launched = launch_detached_profile_gateway_restart("default", expected_pid)
    result["detached_restart_launched"] = bool(launched)
    result["checks"]["detached_restart_launched"] = bool(launched)

    graceful_ok = _graceful_restart_via_sigusr1(
        expected_pid, drain_timeout=30.0
    )
    result["graceful_sigusr1_ok"] = bool(graceful_ok)
    result["checks"]["graceful_sigusr1_ok"] = bool(graceful_ok)

    def _new_gateway_ident():
        ident = query_control_socket(
            "identify",
            timeout=1.0,
            path=home / "gateway.control.sock",
        )
        if not isinstance(ident, dict) or not ident.get("ok"):
            return None
        pid = ident.get("pid")
        if isinstance(pid, int) and pid > 0 and pid != expected_pid:
            return ident
        return None

    new_ident = _wait_for(_new_gateway_ident, timeout=90.0, interval=0.25)
    result["new_gateway_identify"] = new_ident
    result["checks"]["new_gateway_ready"] = bool(new_ident)
    new_pid = new_ident.get("pid") if isinstance(new_ident, dict) else None
    result["new_gateway_pid"] = new_pid

    during = {}
    if new_pid:
        def _during_ready():
            status = _socket_status(home)
            runtime = status.get("runtime_status") if isinstance(status, dict) else None
            if (
                status.get("ok")
                and status.get("pid") == new_pid
                and isinstance(runtime, dict)
                and runtime.get("gateway_state")
            ):
                return status
            return None

        during = _wait_for(_during_ready, timeout=15.0, interval=0.25) or {}
    result["new_gateway_during_drain"] = _summarize_status(during)
    result["checks"]["replacement_starts_drained"] = (
        during.get("pid") == new_pid
        and during.get("draining") is True
        and during.get("drain_requested") is True
        and during.get("owner_pid") == os.getpid()
        and during.get("owner_alive") is True
        and (during.get("runtime_status") or {}).get("gateway_state") == "draining"
        and during.get("active_background_tasks") == 0
    )
    result["checks"]["marker_survives_restart_until_release"] = (
        read_drain_request(home=home) is not None
    )

    gateway_cli.end_update_gateway_drain(token)

    def _post_release_ready():
        status = _socket_status(home)
        runtime = status.get("runtime_status") if isinstance(status, dict) else None
        if (
            status.get("ok")
            and status.get("drain_requested") is False
            and isinstance(runtime, dict)
            and runtime.get("gateway_state") == "running"
        ):
            return status
        return None

    post = _wait_for(_post_release_ready, timeout=15.0, interval=0.25) or {}
    result["new_gateway_after_release"] = _summarize_status(post)
    result["checks"]["replacement_resumes_running"] = (
        post.get("ok") is True
        and post.get("drain_requested") is False
        and (post.get("runtime_status") or {}).get("gateway_state") == "running"
        and post.get("active_background_tasks") == 0
    )
    result["checks"]["marker_removed_after_release"] = (
        not drain_request_path(home=home).exists()
    )
    result["ok"] = all(value is True for value in result["checks"].values())
    if not result["ok"]:
        failed = [k for k, v in result["checks"].items() if not v]
        result["failed_checks"] = failed
    return result


def _mode_hold(home: Path, ready_path: Path, result_path: Path) -> dict:
    owner = current_owner_identity()
    token = gateway_cli.begin_update_gateway_drain()
    marker = read_drain_request(home=home)
    status = _socket_status(home)
    payload = {
        "mode": "hold",
        "driver_pid": os.getpid(),
        "owner_identity": owner,
        "token": token,
        "marker": marker,
        "status": _summarize_status(status),
        "ready_at": time.time(),
    }
    _write_json(ready_path, payload)
    result = dict(payload)
    try:
        # Stay alive with the drain marker in place until the orchestrator
        # SIGKILLs us (or the guard deadline expires).
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            time.sleep(0.2)
        result["ok"] = False
        result["error"] = "hold mode timed out waiting for SIGKILL"
        gateway_cli.end_update_gateway_drain(token)
        return result
    except Exception as exc:  # pragma: no cover - defensive
        result["ok"] = False
        result["error"] = repr(exc)
        return result


def _mode_write_owner_marker(home: Path, ready_path: Path) -> dict:
    owner = current_owner_identity()
    resp = gateway_cli.request_gateway_drain(
        principal="updater",
        reason="intellect update gateway restart",
        owner_pid=owner["owner_pid"],
        owner_start_time=owner["owner_start_time"],
    )
    marker = read_drain_request(home=home)
    state = drain_status(home=home)
    payload = {
        "mode": "write-owner-marker",
        "driver_pid": os.getpid(),
        "owner_identity": owner,
        "response": resp,
        "marker": marker,
        "drain_status": state,
        "ready_at": time.time(),
    }
    _write_json(ready_path, payload)
    try:
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            time.sleep(0.2)
        payload["ok"] = False
        payload["error"] = "write-owner-marker mode timed out waiting for SIGKILL"
        return payload
    except Exception as exc:  # pragma: no cover
        payload["ok"] = False
        payload["error"] = repr(exc)
        return payload


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: r06-updater-driver.py <restart|hold|write-owner-marker>")
        return 2
    mode = sys.argv[1]
    raw_home = os.environ.get("INTELLECT_HOME", "")
    home = Path(raw_home) if raw_home else Path("")
    try:
        _assert_isolated_driver_home(home)
    except RuntimeError as exc:
        print(f"r06-updater-driver: {exc}", file=sys.stderr)
        return 2
    result_path = Path(os.environ.get("R06_RESULT_FILE", "/tmp/r06-driver-result.json"))
    ready_path = Path(os.environ.get("R06_READY_FILE", "/tmp/r06-driver-ready.json"))
    result: dict = {"mode": mode}
    try:
        if mode == "restart":
            result = _mode_restart(home, result_path)
        elif mode == "hold":
            result = _mode_hold(home, ready_path, result_path)
        elif mode == "write-owner-marker":
            result = _mode_write_owner_marker(home, ready_path)
        else:
            result = {"mode": mode, "ok": False, "error": f"unknown mode {mode}"}
    except Exception as exc:
        result = {
            "mode": mode,
            "ok": False,
            "error": repr(exc),
            "traceback": traceback.format_exc(),
        }
    if mode in ("hold", "write-owner-marker"):
        result.setdefault("ok", True)
    _write_json(result_path, result)
    print(json.dumps({k: result.get(k) for k in ("mode", "ok", "error", "failed_checks") if k in result}, ensure_ascii=False))
    return 0 if result.get("ok", False) else 1


if __name__ == "__main__":
    sys.exit(main())
