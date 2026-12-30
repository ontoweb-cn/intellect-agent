#!/usr/bin/env python3
"""Real multi-process E2E for R-06 hardening (drain owner liveness + update restart).

What is REAL in this run:
  * isolated HOME / INTELLECT_HOME under /tmp (never the real ~/.intellect);
  * real gateway subprocesses (`python -m gateway.run`, and the real
    `intellect_cli.main gateway run --replace` respawn via the update helper);
  * real control socket server/client and real drain marker files;
  * real `intellect gateway drain/status/drain-cancel` CLI subprocesses;
  * real update-side helper code in a separate updater process:
    `begin_update_gateway_drain` / `launch_detached_profile_gateway_restart` /
    `_graceful_restart_via_sigusr1` / `end_update_gateway_drain`;
  * real SIGKILL of updater processes and real owner-liveness auto-release.

What is SUBSTITUTED / NOT executed:
  * the code-update half of `intellect update` (git fetch/pull, pip/uv install)
    is not run and `_cmd_update_impl` itself is not called (unit tests cover
    its begin/finally wiring with mocked restart). Only the real update
    drain/restart helper path is exercised here.
  * `launchctl` / `systemctl` are stubbed in PATH (exit 1) so the run never
    queries or touches real systemd/launchd services; gateway service
    management is not exercised.
  * no messaging platform is configured, so no external network/LLM calls.

Artifacts written next to this script (results/hermes-ref-hardening/):
  r06-multiprocess-e2e-report.json   structured evidence + assertions
  r06-multiprocess-e2e.log           this run's stdout/stderr
  r06-gateway-*.log                  gateway stdout/stderr per scenario
  r06-cli-*.stdout.txt / .stderr.txt real CLI command outputs
  r06-updater-*.log                  updater driver stdout/stderr
  r06-updater-*-result.json          updater driver result payloads
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
RESULTS_DIR = Path(__file__).resolve().parent
DRIVER_SCRIPT = RESULTS_DIR / "r06-updater-driver.py"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from gateway.control_socket import query_control_socket  # noqa: E402
from gateway.drain_control import (  # noqa: E402
    drain_request_path,
    drain_status,
    read_drain_request,
)
from gateway.restart import GATEWAY_SERVICE_RESTART_EXIT_CODE  # noqa: E402

PYTHON = sys.executable
INTELLECT_BIN = REPO_ROOT / ".venv" / "bin" / "intellect"
if INTELLECT_BIN.exists():
    CLI_CMD = [str(INTELLECT_BIN)]
    CLI_LABEL = str(INTELLECT_BIN)
else:
    CLI_CMD = [PYTHON, "-m", "intellect_cli.main"]
    CLI_LABEL = " ".join(CLI_CMD)

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ia-r06-e2e-", dir="/tmp"))
FAKE_HOME = TEMP_ROOT / "home"
IA_HOME = TEMP_ROOT / "iaint"
STUB_BIN = TEMP_ROOT / "bin"
PYSHIM_DIR = TEMP_ROOT / "pyshim"
TMP_DIR = TEMP_ROOT / "tmp"
HOME_LOGS = IA_HOME / "logs"
SOCKET_PATH = IA_HOME / "gateway.control.sock"
MARKER_PATH = drain_request_path(home=IA_HOME)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# Children of this E2E get a whitelisted environment. Suffix-based scrubbing
# misses vendor credentials such as AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY,
# GOOGLE_APPLICATION_CREDENTIALS, AZURE_CLIENT_SECRET, GitHub/npm tokens, etc.;
# only benign runtime/locale keys are copied from the caller.
_ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_COLLATE",
        "LC_MESSAGES",
        "TMPDIR",
        "TEMP",
        "TMP",
        "TZ",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        "FORCE_COLOR",
        "PYTHONIOENCODING",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONWARNINGS",
        "PYTHONUNBUFFERED",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        # Windows runtime basics (harmless when absent on POSIX).
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
    }
)
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?i)(?:^|_)(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|"
    r"PRIVATE_KEY|ACCESS_KEY|AUTH(?:ORIZATION)?)(?:$|_)|"
    r"^(?:AWS|GOOGLE|GCP|AZURE|OPENAI|ANTHROPIC|TELEGRAM|DISCORD|SLACK|"
    r"GITHUB|GH|NPM|HF|HUGGINGFACE|MCP)_"
)


def _sanitize_env() -> dict:
    env = {
        key: value
        for key, value in os.environ.items()
        if key in _ALLOWED_ENV_KEYS
    }
    leaked = sorted(
        key for key in env if _SENSITIVE_ENV_NAME_RE.search(key)
    )
    if leaked:
        raise RuntimeError(
            "refusing to pass credential-like environment variables to E2E "
            f"children: {', '.join(leaked)}"
        )
    env.update(
        {
            "HOME": str(FAKE_HOME),
            "INTELLECT_HOME": str(IA_HOME),
            "PATH": str(STUB_BIN) + os.pathsep + os.environ.get("PATH", ""),
            "PYTHONPATH": str(PYSHIM_DIR),
            "R06_FAKE_HOME": str(FAKE_HOME),
            "TMPDIR": str(TMP_DIR),
            "TEMP": str(TMP_DIR),
            "TMP": str(TMP_DIR),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "GATEWAY_ALLOW_ALL_USERS": "true",
        }
    )
    return env


ENV = _sanitize_env()
SPAWNED_PROCS: dict[str, subprocess.Popen] = {}
DETACHED_PIDS: dict[str, int] = {}
OPENED_LOGS: list = []


def _setup_isolation() -> None:
    for path in (FAKE_HOME, IA_HOME, STUB_BIN, PYSHIM_DIR, TMP_DIR):
        path.mkdir(parents=True, exist_ok=True)
    # Fake the passwd-database home too: macOS launchd paths resolve via
    # pwd.getpwuid() instead of $HOME, and this E2E must never read or touch
    # the real user's ~/Library/LaunchAgents or ~/.intellect.
    (PYSHIM_DIR / "sitecustomize.py").write_text(
        "import os\n"
        "\n"
        "try:\n"
        "    import pwd\n"
        "    import collections\n"
        "    _fake_home = os.environ.get('R06_FAKE_HOME')\n"
        "    if _fake_home:\n"
        "        _Pw = collections.namedtuple(\n"
        "            '_Pw',\n"
        "            'pw_name pw_passwd pw_uid pw_gid pw_gecos pw_dir pw_shell',\n"
        "        )\n"
        "        _real = pwd.getpwuid(os.getuid())\n"
        "        pwd.getpwuid = (\n"
        "            lambda uid, _r=_real, _h=_fake_home: _Pw(\n"
        "                _r.pw_name, _r.pw_passwd, _r.pw_uid, _r.pw_gid,\n"
        "                _r.pw_gecos, _h, _r.pw_shell,\n"
        "            )\n"
        "        )\n"
        "except Exception:\n"
        "    pass\n",
        encoding="utf-8",
    )
    (IA_HOME / "config.yaml").write_text(
        "gateway:\n"
        "  watchdog:\n"
        "    enabled: false\n"
        "agent:\n"
        "  restart_drain_timeout: 5\n",
        encoding="utf-8",
    )
    for tool in ("launchctl", "systemctl"):
        stub = STUB_BIN / tool
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)


# PID identity registry: every process this E2E spawns or discovers through
# the isolated control socket is recorded with its start-time fingerprint (and
# cmdline fallback). Signals are only sent after re-verifying that identity, so
# PID reuse can never make cleanup kill an unrelated (possibly real) process.
PROCESS_IDENTITIES: dict[int, dict] = {}


def _process_identity(pid) -> dict | None:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    start_time = None
    cmdline = ""
    try:
        from gateway.status import get_process_start_time

        start_time = get_process_start_time(pid)
    except Exception:
        pass
    try:
        from gateway.status import _read_process_cmdline

        cmdline = _read_process_cmdline(pid) or ""
    except Exception:
        pass
    alive = False
    try:
        import psutil  # type: ignore

        try:
            proc = psutil.Process(pid)
            alive = bool(proc.is_running()) and proc.status() != psutil.STATUS_ZOMBIE
            if alive and not cmdline:
                cmdline = " ".join(proc.cmdline())
        except psutil.NoSuchProcess:
            alive = False
    except Exception:
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
    return {
        "pid": pid,
        "alive": alive,
        "start_time": start_time,
        "cmdline": cmdline,
    }


def _identity_markers(role: str, cmdline: str) -> tuple[str, ...]:
    markers: list[str] = []
    if "gateway" in role:
        markers.extend(["gateway.run", "intellect_cli.main", "gateway run"])
    if "driver" in role:
        markers.append("r06-updater-driver.py")
    if not markers and cmdline:
        parts = cmdline.split()
        if parts:
            markers.append(parts[0])
    return tuple(markers)


def _register_process_identity(
    pid,
    *,
    role: str = "",
    start_time=None,
    cmdline=None,
    popen=None,
):
    ident = _process_identity(pid)
    if ident is None:
        return None
    chosen_start = start_time if start_time is not None else ident.get("start_time")
    chosen_cmd = cmdline if cmdline is not None else (ident.get("cmdline") or "")
    entry = {
        "pid": pid,
        "role": role,
        "start_time": chosen_start,
        "cmdline": chosen_cmd,
        "markers": _identity_markers(role, chosen_cmd),
        "popen": popen,
    }
    PROCESS_IDENTITIES[pid] = entry
    return entry


def _registered_identity_matches(entry: dict, ident: dict) -> tuple[bool, str]:
    expected_start = entry.get("start_time")
    current_start = ident.get("start_time")
    if expected_start is not None and current_start is not None:
        if int(expected_start) != int(current_start):
            return False, "start_time_mismatch"
        return True, "start_time"
    markers = entry.get("markers") or ()
    current_cmd = ident.get("cmdline") or ""
    if markers and any(marker in current_cmd for marker in markers):
        return True, "cmdline"
    popen = entry.get("popen")
    if popen is not None:
        try:
            if popen.pid == entry.get("pid") and popen.poll() is None:
                return True, "popen"
        except Exception:
            pass
    return False, "unverified"


def _pid_alive(pid, *, expected_start_time=None) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    entry = PROCESS_IDENTITIES.get(pid)
    if entry is None:
        if expected_start_time is None:
            return False
        ident = _process_identity(pid)
        if not ident or not ident.get("alive"):
            return False
        current_start = ident.get("start_time")
        if current_start is None:
            return False
        return int(current_start) == int(expected_start_time)
    popen = entry.get("popen")
    if popen is not None:
        try:
            if popen.pid == pid and popen.poll() is not None:
                return False
        except Exception:
            pass
    ident = _process_identity(pid)
    if not ident or not ident.get("alive"):
        return False
    matched, _ = _registered_identity_matches(entry, ident)
    return matched


def _wait_for(predicate, timeout: float, interval: float = 0.25):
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
        "profile": status.get("profile"),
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


def _socket_status(home: Path = IA_HOME, timeout: float = 1.5) -> dict:
    return (
        query_control_socket(
            "status", timeout=timeout, path=home / "gateway.control.sock"
        )
        or {}
    )


def _socket_identify(home: Path = IA_HOME, timeout: float = 1.5) -> dict:
    return (
        query_control_socket(
            "identify", timeout=timeout, path=home / "gateway.control.sock"
        )
        or {}
    )


def _wait_gateway_ready(
    expected_pid: int | None = None,
    *,
    require_not_pid: int | None = None,
    timeout: float = 90.0,
):
    def _check():
        ident = _socket_identify(timeout=1.0)
        if not isinstance(ident, dict) or not ident.get("ok"):
            return None
        pid = ident.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            return None
        if expected_pid is not None and pid != expected_pid:
            return None
        if require_not_pid is not None and pid == require_not_pid:
            return None
        status = _socket_status(timeout=1.0)
        runtime = (
            status.get("runtime_status")
            if isinstance(status, dict) and isinstance(status.get("runtime_status"), dict)
            else {}
        )
        if (
            status.get("ok")
            and status.get("pid") == pid
            and runtime.get("pid") == pid
            and runtime.get("gateway_state")
        ):
            return {"identify": ident, "status": status}
        return None

    return _wait_for(_check, timeout=timeout, interval=0.25)


def _spawn_gateway(tag: str) -> subprocess.Popen:
    log_path = RESULTS_DIR / f"r06-gateway-{tag}.log"
    log_file = open(log_path, "w", encoding="utf-8")
    OPENED_LOGS.append(log_file)
    proc = subprocess.Popen(
        [PYTHON, "-m", "gateway.run"],
        cwd=str(REPO_ROOT),
        env=ENV,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    SPAWNED_PROCS[tag] = proc
    _register_process_identity(proc.pid, role=f"gateway:{tag}", popen=proc)
    return proc


def _stop_proc(proc: subprocess.Popen, timeout: float = 30.0) -> dict:
    if proc.poll() is not None:
        return {"exit_code": proc.poll(), "forced": False, "already_exited": True}
    proc.terminate()
    forced = False
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        forced = True
        proc.kill()
        code = proc.wait(timeout=15)
    return {"exit_code": code, "forced": forced, "already_exited": False}


def _stop_pid(
    pid: int,
    timeout: float = 30.0,
    *,
    expected_start_time=None,
    expected_cmdline_markers=None,
) -> dict:
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 0
    ):
        return {
            "pid": pid,
            "already_gone": True,
            "forced": False,
            "signal_sent": False,
            "refused": True,
            "reason": "invalid_pid",
        }
    entry = PROCESS_IDENTITIES.get(pid)
    if entry is None and (
        expected_start_time is not None or expected_cmdline_markers
    ):
        entry = _register_process_identity(
            pid,
            role="gateway:socket-owner",
            start_time=expected_start_time,
            cmdline="gateway" if expected_cmdline_markers is None else None,
        )
    if not _pid_alive(pid, expected_start_time=expected_start_time):
        ident = _process_identity(pid)
        if ident and ident.get("alive"):
            return {
                "pid": pid,
                "already_gone": False,
                "forced": False,
                "signal_sent": False,
                "refused": True,
                "reason": "pid_identity_not_verified",
                "observed_start_time": ident.get("start_time"),
                "observed_cmdline": ident.get("cmdline"),
            }
        return {
            "pid": pid,
            "already_gone": True,
            "forced": False,
            "signal_sent": False,
            "identity_verified": True,
        }
    ident = _process_identity(pid)
    if not ident or not ident.get("alive"):
        return {
            "pid": pid,
            "already_gone": True,
            "forced": False,
            "signal_sent": False,
            "identity_verified": True,
        }
    if expected_start_time is not None:
        current_start = ident.get("start_time")
        if current_start is None or int(current_start) != int(expected_start_time):
            return {
                "pid": pid,
                "already_gone": False,
                "forced": False,
                "signal_sent": False,
                "refused": True,
                "reason": "start_time_mismatch",
                "observed_start_time": current_start,
            }
    if expected_cmdline_markers:
        current_cmd = ident.get("cmdline") or ""
        if not any(
            marker in current_cmd for marker in expected_cmdline_markers
        ):
            return {
                "pid": pid,
                "already_gone": False,
                "forced": False,
                "signal_sent": False,
                "refused": True,
                "reason": "cmdline_mismatch",
                "observed_cmdline": current_cmd,
            }
    sent = False
    try:
        os.kill(pid, signal.SIGTERM)
        sent = True
    except ProcessLookupError:
        return {
            "pid": pid,
            "already_gone": True,
            "forced": False,
            "signal_sent": False,
            "identity_verified": True,
        }
    gone = _wait_for(lambda: not _pid_alive(pid), timeout=timeout, interval=0.25)
    forced = False
    if not gone:
        # Re-verify identity immediately before the SIGKILL escalation.
        still_same_identity = bool(
            _pid_alive(pid)
            and (
                expected_start_time is None
                or (_process_identity(pid) or {}).get("start_time")
                == expected_start_time
            )
        )
        if still_same_identity:
            forced = True
            try:
                os.kill(pid, signal.SIGKILL)  # windows-footgun: ok — POSIX E2E only
            except ProcessLookupError:
                pass
            gone = _wait_for(
                lambda: not _pid_alive(pid), timeout=15.0, interval=0.25
            )
        else:
            gone = True
    return {
        "pid": pid,
        "signal_sent": sent,
        "signal": "SIGTERM",
        "forced_sigkill": forced,
        "gone": bool(gone),
        "identity_verified": True,
    }


def _run_cli(args: list[str], name: str, timeout: float = 90.0) -> subprocess.CompletedProcess:
    cmd = [*CLI_CMD, *args]
    res = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=ENV,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    (RESULTS_DIR / f"r06-cli-{name}.stdout.txt").write_text(
        res.stdout, encoding="utf-8"
    )
    (RESULTS_DIR / f"r06-cli-{name}.stderr.txt").write_text(
        res.stderr, encoding="utf-8"
    )
    return res


def _driver_env(result_file: Path, ready_file: Path | None = None, **extra) -> dict:
    env = dict(ENV)
    env["R06_RESULT_FILE"] = str(result_file)
    if ready_file is not None:
        env["R06_READY_FILE"] = str(ready_file)
    env.update({key: str(value) for key, value in extra.items()})
    return env


def _run_driver(mode: str, name: str, env: dict, timeout: float = 180.0):
    log_path = RESULTS_DIR / f"r06-updater-{name}.log"
    res = subprocess.run(
        [PYTHON, str(DRIVER_SCRIPT), mode],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    log_path.write_text(
        "$ " + " ".join([PYTHON, str(DRIVER_SCRIPT), mode]) + "\n"
        + "--- stdout ---\n" + res.stdout + "\n"
        + "--- stderr ---\n" + res.stderr + "\n"
        + f"--- returncode: {res.returncode} ---\n",
        encoding="utf-8",
    )
    return res


def _spawn_driver(mode: str, name: str, env: dict) -> subprocess.Popen:
    log_path = RESULTS_DIR / f"r06-updater-{name}.log"
    log_file = open(log_path, "w", encoding="utf-8")
    OPENED_LOGS.append(log_file)
    proc = subprocess.Popen(
        [PYTHON, str(DRIVER_SCRIPT), mode],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _register_process_identity(proc.pid, role=f"driver:{name}", popen=proc)
    return proc


def _copy_home_logs() -> list[str]:
    copied = []
    try:
        if HOME_LOGS.is_dir():
            for src in HOME_LOGS.glob("*.log"):
                dst = RESULTS_DIR / f"r06-home-{src.name}"
                try:
                    shutil.copyfile(src, dst)
                    copied.append(dst.name)
                except OSError:
                    pass
    except OSError:
        pass
    return copied


def main() -> int:
    started_at = _utc_now()
    _setup_isolation()
    report: dict = {
        "title": "R-06 hardening real multi-process E2E",
        "module": "hermes-ref-hardening",
        "started_at": started_at,
        "status": "running",
        "environment": {
            "temp_root": str(TEMP_ROOT),
            "fake_home": str(FAKE_HOME),
            "intellect_home": str(IA_HOME),
            "python": PYTHON,
            "cli": CLI_LABEL,
            "env_sanitizer": (
                "allowlist: only benign runtime/locale keys reach children; "
                "drops vendor credentials such as AWS_*, "
                "GOOGLE_APPLICATION_CREDENTIALS, AZURE_*, GitHub/npm tokens"
            ),
            "pid_safety": (
                "every spawned/discovered PID is registered with a "
                "start_time/cmdline fingerprint; _pid_alive/_stop_pid verify "
                "identity before signaling or escalating to SIGKILL"
            ),
            "path_stubs": ["launchctl", "systemctl"],
            "python_isolation_shim": "PYTHONPATH sitecustomize fakes pwd.getpwuid home to temp",
            "config_yaml": (IA_HOME / "config.yaml").read_text(encoding="utf-8"),
        },
        "real_components": [
            "real gateway processes: python -m gateway.run (A/C/D) and "
            "intellect_cli.main gateway run --replace respawn (B via real "
            "launch_detached_profile_gateway_restart watcher)",
            "real control socket server/client over isolated /tmp Unix socket",
            "real drain marker file + owner_pid/owner_start_time liveness",
            "real CLI processes: intellect gateway drain/status/drain-cancel",
            "real update-side helpers in a separate updater process: "
            "begin_update_gateway_drain, launch_detached_profile_gateway_restart, "
            "_graceful_restart_via_sigusr1, end_update_gateway_drain",
            "real SIGUSR1 graceful restart (old gateway exits 75) and real "
            "SIGKILL of updater holder processes",
        ],
        "substituted_steps": [
            "intellect update code update (git fetch/pull, pip/uv install) NOT "
            "executed; _cmd_update_impl itself not called in E2E (its begin/"
            "finally wiring is covered by tests/intellect_cli/"
            "test_gateway_drain_cli.py with mocked restart)",
            "launchctl/systemctl stubbed in PATH (exit 1) so no real service "
            "manager is queried or modified",
            "sitecustomize shim fakes pwd.getpwuid().pw_dir to the temp HOME so "
            "macOS launchd path resolution never reads the real user's "
            "~/Library/LaunchAgents or ~/.intellect",
            "no messaging platform configured; no external network/LLM calls",
        ],
        "assertions": [],
        "scenarios": {},
    }

    def record(name: str, ok: bool, detail=None) -> None:
        report["assertions"].append(
            {"name": name, "ok": bool(ok), "detail": detail}
        )

    def require(name: str, ok: bool, detail=None) -> None:
        record(name, ok, detail)
        if not ok:
            raise AssertionError(f"{name} failed: {detail}")

    try:
        report["environment"]["temp_root"] = str(TEMP_ROOT)
        print(f"[e2e] isolated HOME={FAKE_HOME} INTELLECT_HOME={IA_HOME}")
        print(f"[e2e] CLI={CLI_LABEL}")

        # ── Scenario 1: real gateway + real CLI drain/status/cancel ────
        print("[e2e] scenario 1: real gateway A + real CLI drain/status/cancel")
        proc_a = _spawn_gateway("a")
        ready_a = _wait_gateway_ready(expected_pid=proc_a.pid, timeout=90.0)
        require(
            "s1.gateway_a_ready",
            ready_a is not None,
            {"pid": proc_a.pid, "returncode": proc_a.poll()},
        )
        status_a0 = ready_a["status"]
        s1: dict = {
            "gateway_a_pid": proc_a.pid,
            "initial_identify": ready_a["identify"],
            "initial_status": _summarize_status(status_a0),
        }
        require(
            "s1.gateway_a_initially_running",
            status_a0.get("runtime_status", {}).get("gateway_state") == "running"
            and status_a0.get("draining") is False
            and status_a0.get("active_background_tasks") == 0,
            _summarize_status(status_a0),
        )

        res_drain = _run_cli(
            [
                "gateway",
                "drain",
                "--principal",
                "cli",
                "--reason",
                "r06 e2e manual",
                "--json",
            ],
            "drain",
        )
        require(
            "s1.cli_drain_exit_zero",
            res_drain.returncode == 0,
            {"returncode": res_drain.returncode, "stderr": res_drain.stderr[-500:]},
        )
        drain_json = json.loads(res_drain.stdout)
        _write_json(RESULTS_DIR / "r06-cli-drain.json", drain_json)
        s1["cli_drain_json"] = drain_json
        require(
            "s1.cli_drain_used_control_socket",
            drain_json.get("ok") is True
            and drain_json.get("via") == "control-socket"
            and drain_json.get("socket_available") is True
            and drain_json.get("already_draining") is False
            and drain_json.get("draining") is True
            and drain_json.get("drain_requested") is True
            and drain_json.get("pid") == proc_a.pid,
            drain_json,
        )
        require("s1.gateway_a_alive_after_drain", _pid_alive(proc_a.pid))
        marker = read_drain_request(home=IA_HOME)
        s1["marker_after_drain"] = marker
        require(
            "s1.marker_matches_cli_drain",
            isinstance(marker, dict)
            and marker.get("principal") == "cli"
            and marker.get("reason") == "r06 e2e manual"
            and "owner_pid" not in marker,
            marker,
        )
        status_drained = _socket_status()
        s1["status_after_drain"] = _summarize_status(status_drained)
        require(
            "s1.socket_status_and_runtime_draining",
            status_drained.get("draining") is True
            and status_drained.get("drain_requested") is True
            and status_drained.get("runtime_status", {}).get("gateway_state")
            == "draining"
            and status_drained.get("active_background_tasks") == 0,
            _summarize_status(status_drained),
        )

        res_status = _run_cli(["gateway", "status"], "status")
        require(
            "s1.cli_status_exit_zero",
            res_status.returncode == 0,
            res_status.stderr[-500:],
        )
        status_out = res_status.stdout
        s1["cli_status_stdout"] = status_out
        for needle in (
            "External drain:",
            "Principal: cli",
            "Reason: r06 e2e manual",
            "Active background tasks: 0",
            str(proc_a.pid),
        ):
            require(
                f"s1.cli_status_contains[{needle}]",
                needle in status_out,
                status_out[-1500:],
            )

        res_cancel = _run_cli(
            ["gateway", "drain-cancel", "--principal", "cli", "--json"],
            "drain-cancel",
        )
        require(
            "s1.cli_cancel_exit_zero",
            res_cancel.returncode == 0,
            {"returncode": res_cancel.returncode, "stderr": res_cancel.stderr[-500:]},
        )
        cancel_json = json.loads(res_cancel.stdout)
        _write_json(RESULTS_DIR / "r06-cli-drain-cancel.json", cancel_json)
        s1["cli_cancel_json"] = cancel_json
        require(
            "s1.cli_cancel_used_control_socket",
            cancel_json.get("ok") is True
            and cancel_json.get("via") == "control-socket"
            and cancel_json.get("was_draining") is True
            and cancel_json.get("draining") is False
            and cancel_json.get("drain_requested") is False,
            cancel_json,
        )
        require("s1.marker_removed_after_cancel", not MARKER_PATH.exists())
        status_cancelled = _socket_status()
        s1["status_after_cancel"] = _summarize_status(status_cancelled)
        require(
            "s1.gateway_resumed_running_after_cancel",
            status_cancelled.get("draining") is False
            and status_cancelled.get("drain_requested") is False
            and status_cancelled.get("runtime_status", {}).get("gateway_state")
            == "running"
            and _pid_alive(proc_a.pid),
            _summarize_status(status_cancelled),
        )
        report["scenarios"]["s1_cli_drain_roundtrip"] = s1
        print(f"[e2e] scenario 1 passed (gateway A pid={proc_a.pid})")

        # ── Scenario 2: real update drain + real SIGUSR1 restart ───────
        print("[e2e] scenario 2: real update helper drain + real restart (A -> B)")
        require("s2.a_still_running_before_restart", _pid_alive(proc_a.pid))
        reaper: dict = {}

        def _reap_a():
            try:
                reaper["returncode"] = proc_a.wait(timeout=150.0)
            except Exception as exc:
                reaper["error"] = repr(exc)

        reaper_thread = threading.Thread(target=_reap_a, daemon=True)
        reaper_thread.start()

        restart_result_path = RESULTS_DIR / "r06-updater-restart-result.json"
        if restart_result_path.exists():
            restart_result_path.unlink()
        res_driver = _run_driver(
            "restart",
            "restart",
            _driver_env(
                restart_result_path,
                R06_EXPECTED_PID=proc_a.pid,
            ),
            timeout=180.0,
        )
        driver_result = _read_json(restart_result_path) or {}
        reaper_thread.join(timeout=30.0)
        s2: dict = {
            "driver_returncode": res_driver.returncode,
            "driver_result": driver_result,
            "gateway_a_exit_code": reaper.get("returncode"),
            "gateway_a_reaper_error": reaper.get("error"),
        }
        require(
            "s2.driver_exit_zero",
            res_driver.returncode == 0,
            {"returncode": res_driver.returncode, "stderr": res_driver.stderr[-800:]},
        )
        require(
            "s2.driver_all_checks_passed",
            driver_result.get("ok") is True,
            driver_result.get("failed_checks") or driver_result.get("error"),
        )
        require(
            "s2.old_gateway_exited_75",
            reaper.get("returncode") == GATEWAY_SERVICE_RESTART_EXIT_CODE,
            reaper,
        )
        new_pid = driver_result.get("new_gateway_pid")
        require(
            "s2.new_gateway_pid_differs",
            isinstance(new_pid, int) and new_pid > 0 and new_pid != proc_a.pid,
            new_pid,
        )
        if isinstance(new_pid, int) and new_pid > 0:
            DETACHED_PIDS["gateway_b"] = new_pid
            _register_process_identity(new_pid, role="gateway:respawn")
        ident_b = _socket_identify()
        if (
            isinstance(new_pid, int)
            and new_pid > 0
            and isinstance(ident_b, dict)
            and ident_b.get("pid") == new_pid
        ):
            _register_process_identity(
                new_pid,
                role="gateway:respawn",
                start_time=ident_b.get("start_time"),
            )
        status_b = _socket_status()
        s2["gateway_b_identify"] = ident_b
        s2["gateway_b_final_status"] = _summarize_status(status_b)
        require(
            "s2.gateway_b_running_and_resumed",
            ident_b.get("pid") == new_pid
            and status_b.get("ok") is True
            and status_b.get("drain_requested") is False
            and status_b.get("draining") is False
            and status_b.get("runtime_status", {}).get("gateway_state") == "running"
            and status_b.get("active_background_tasks") == 0
            and not MARKER_PATH.exists(),
            _summarize_status(status_b),
        )
        if isinstance(new_pid, int):
            cleanup_b = _stop_pid(new_pid, timeout=30.0)
            s2["gateway_b_cleanup"] = cleanup_b
            require(
                "s2.gateway_b_cleanup_gone",
                not _pid_alive(new_pid),
                cleanup_b,
            )
            DETACHED_PIDS.pop("gateway_b", None)
        report["scenarios"]["s2_update_restart_sigusr1"] = s2
        print(f"[e2e] scenario 2 passed (A pid={proc_a.pid} -> B pid={new_pid})")

        # ── Scenario 3a: updater SIGKILL while gateway runs ────────────
        print("[e2e] scenario 3a: updater SIGKILL with running gateway watcher")
        proc_c = _spawn_gateway("c")
        ready_c = _wait_gateway_ready(expected_pid=proc_c.pid, timeout=90.0)
        require(
            "s3a.gateway_c_ready",
            ready_c is not None,
            {"pid": proc_c.pid, "returncode": proc_c.poll()},
        )
        hold_ready_path = RESULTS_DIR / "r06-updater-hold-ready.json"
        hold_result_path = RESULTS_DIR / "r06-updater-hold-result.json"
        for path in (hold_ready_path, hold_result_path):
            if path.exists():
                path.unlink()
        proc_hold = _spawn_driver(
            "hold",
            "hold",
            _driver_env(hold_result_path, hold_ready_path),
        )
        hold_ready = _wait_for(
            lambda: _read_json(hold_ready_path) if hold_ready_path.exists() else None,
            timeout=30.0,
            interval=0.2,
        )
        require(
            "s3a.holder_ready",
            hold_ready is not None and proc_hold.poll() is None,
            {"poll": proc_hold.poll()},
        )
        s3a: dict = {
            "gateway_c_pid": proc_c.pid,
            "holder_pid": proc_hold.pid,
            "holder_ready": hold_ready,
        }
        require(
            "s3a.holder_owns_marker",
            hold_ready.get("driver_pid") == proc_hold.pid
            and (hold_ready.get("token") or {}).get("owner_pid") == proc_hold.pid
            and (hold_ready.get("marker") or {}).get("owner_pid") == proc_hold.pid
            and isinstance(
                (hold_ready.get("marker") or {}).get("owner_start_time"), int
            ),
            hold_ready.get("marker"),
        )
        require(
            "s3a.gateway_c_drained_by_holder",
            (hold_ready.get("status") or {}).get("draining") is True
            and (hold_ready.get("status") or {}).get("drain_requested") is True
            and (hold_ready.get("status") or {}).get("owner_pid") == proc_hold.pid
            and (hold_ready.get("status") or {}).get("owner_alive") is True
            and (hold_ready.get("status") or {}).get("gateway_state") == "draining",
            hold_ready.get("status"),
        )
        require(
            "s3a.marker_present_before_kill",
            MARKER_PATH.exists(),
            str(MARKER_PATH),
        )
        marker_before_kill = read_drain_request(home=IA_HOME)
        s3a["marker_before_kill"] = marker_before_kill

        proc_hold.kill()  # SIGKILL: try/finally in updater never runs
        proc_hold.wait(timeout=10.0)
        driver_dead = not _pid_alive(proc_hold.pid)
        s3a["holder_killed"] = driver_dead
        require("s3a.holder_sigkilled", driver_dead)
        require(
            "s3a.marker_survives_sigkill_until_reader",
            MARKER_PATH.exists(),
            "marker should still exist immediately after SIGKILL",
        )
        stale_state = drain_status(home=IA_HOME, cleanup_stale_owner=False)
        s3a["stale_state_before_gateway_cleanup"] = stale_state
        require(
            "s3a.dead_owner_detected_without_cleanup",
            stale_state.get("owner_pid") == proc_hold.pid
            and stale_state.get("owner_alive") is False
            and stale_state.get("owner_stale") is True
            and stale_state.get("draining") is False,
            stale_state,
        )

        kill_time = time.monotonic()

        def _c_recovered():
            status = _socket_status()
            runtime = status.get("runtime_status") or {}
            if (
                status.get("ok")
                and status.get("pid") == proc_c.pid
                and status.get("drain_requested") is False
                and status.get("draining") is False
                and runtime.get("gateway_state") == "running"
                and not MARKER_PATH.exists()
            ):
                return status
            return None

        recovered_c = _wait_for(_c_recovered, timeout=10.0, interval=0.2)
        recovery_seconds = round(time.monotonic() - kill_time, 3)
        s3a["recovery_seconds"] = recovery_seconds
        s3a["status_after_owner_death"] = _summarize_status(recovered_c)
        require(
            "s3a.running_gateway_auto_released_dead_owner",
            recovered_c is not None and recovery_seconds < 8.0,
            {"recovery_seconds": recovery_seconds, "status": s3a["status_after_owner_death"]},
        )
        require(
            "s3a.gateway_c_still_alive_and_marker_cleaned",
            _pid_alive(proc_c.pid) and not MARKER_PATH.exists(),
        )
        cleanup_c = _stop_proc(proc_c)
        s3a["gateway_c_cleanup"] = cleanup_c
        require(
            "s3a.gateway_c_stopped",
            proc_c.poll() is not None,
            cleanup_c,
        )
        report["scenarios"]["s3a_updater_sigkill_running_gateway"] = s3a
        print(
            f"[e2e] scenario 3a passed (dead owner released in "
            f"{recovery_seconds}s)"
        )

        # ── Scenario 3b: updater SIGKILL before new gateway starts ─────
        print("[e2e] scenario 3b: dead-owner marker before new gateway startup")
        require(
            "s3b.no_marker_before_setup",
            not MARKER_PATH.exists(),
            str(MARKER_PATH),
        )
        write_ready_path = RESULTS_DIR / "r06-updater-write-ready.json"
        write_result_path = RESULTS_DIR / "r06-updater-write-result.json"
        for path in (write_ready_path, write_result_path):
            if path.exists():
                path.unlink()
        proc_write = _spawn_driver(
            "write-owner-marker",
            "write-owner-marker",
            _driver_env(write_result_path, write_ready_path),
        )
        write_ready = _wait_for(
            lambda: _read_json(write_ready_path) if write_ready_path.exists() else None,
            timeout=30.0,
            interval=0.2,
        )
        require(
            "s3b.owner_writer_ready",
            write_ready is not None and proc_write.poll() is None,
            {"poll": proc_write.poll()},
        )
        s3b: dict = {
            "writer_pid": proc_write.pid,
            "writer_ready": write_ready,
        }
        require(
            "s3b.marker_written_with_owner",
            MARKER_PATH.exists()
            and (write_ready.get("marker") or {}).get("owner_pid")
            == proc_write.pid
            and isinstance(
                (write_ready.get("marker") or {}).get("owner_start_time"), int
            )
            and (write_ready.get("response") or {}).get("via") == "marker-fallback"
            and (write_ready.get("response") or {}).get("owner_pid")
            == proc_write.pid,
            write_ready.get("marker"),
        )
        proc_write.kill()
        proc_write.wait(timeout=10.0)
        require("s3b.owner_writer_sigkilled", not _pid_alive(proc_write.pid))
        require(
            "s3b.marker_left_behind_by_sigkill",
            MARKER_PATH.exists(),
            str(MARKER_PATH),
        )
        dead_state = drain_status(home=IA_HOME, cleanup_stale_owner=False)
        s3b["dead_state_before_new_gateway"] = dead_state
        require(
            "s3b.dead_owner_marker_inactive",
            dead_state.get("owner_stale") is True
            and dead_state.get("draining") is False
            and dead_state.get("owner_alive") is False,
            dead_state,
        )

        proc_d = _spawn_gateway("d")
        ready_d = _wait_gateway_ready(expected_pid=proc_d.pid, timeout=90.0)
        require(
            "s3b.new_gateway_d_ready",
            ready_d is not None,
            {"pid": proc_d.pid, "returncode": proc_d.poll()},
        )
        status_d = ready_d["status"]
        s3b["gateway_d_pid"] = proc_d.pid
        s3b["gateway_d_status"] = _summarize_status(status_d)
        require(
            "s3b.new_gateway_not_stuck_drained",
            ready_d["identify"].get("pid") == proc_d.pid
            and status_d.get("drain_requested") is False
            and status_d.get("draining") is False
            and status_d.get("runtime_status", {}).get("gateway_state") == "running"
            and status_d.get("active_background_tasks") == 0
            and not MARKER_PATH.exists(),
            _summarize_status(status_d),
        )

        # Prove the new gateway is fully operational over the real socket/CLI.
        res_d_drain = _run_cli(
            ["gateway", "drain", "--principal", "cli", "--reason", "post-startup", "--json"],
            "drain-after-restart",
        )
        require(
            "s3b.cli_drain_on_new_gateway",
            res_d_drain.returncode == 0
            and json.loads(res_d_drain.stdout).get("via") == "control-socket"
            and json.loads(res_d_drain.stdout).get("pid") == proc_d.pid,
            res_d_drain.stdout[-800:],
        )
        res_d_cancel = _run_cli(
            ["gateway", "drain-cancel", "--json"],
            "drain-cancel-after-restart",
        )
        require(
            "s3b.cli_cancel_on_new_gateway",
            res_d_cancel.returncode == 0
            and json.loads(res_d_cancel.stdout).get("ok") is True
            and json.loads(res_d_cancel.stdout).get("was_draining") is True,
            res_d_cancel.stdout[-800:],
        )
        require("s3b.marker_cleaned_after_cancel", not MARKER_PATH.exists())
        cleanup_d = _stop_proc(proc_d)
        s3b["gateway_d_cleanup"] = cleanup_d
        require("s3b.gateway_d_stopped", proc_d.poll() is not None, cleanup_d)
        report["scenarios"]["s3b_sigkill_before_new_gateway_start"] = s3b
        print(f"[e2e] scenario 3b passed (new gateway D pid={proc_d.pid})")

        report["status"] = "passed"
        print("[e2e] ALL SCENARIOS PASSED")
        return_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = repr(exc)
        report["traceback"] = traceback.format_exc()
        record("e2e.unhandled_exception", False, repr(exc))
        print(f"[e2e] FAILED: {exc}")
        print(traceback.format_exc())
        return_code = 1
    finally:
        # Cleanup any still-running isolated gateways we know about.
        for tag, proc in list(SPAWNED_PROCS.items()):
            try:
                if proc.poll() is None:
                    info = _stop_proc(proc, timeout=20.0)
                    report.setdefault("cleanup", {})[tag] = info
            except Exception as exc:
                report.setdefault("cleanup", {})[tag] = {"error": repr(exc)}
        for tag, pid in list(DETACHED_PIDS.items()):
            try:
                info = _stop_pid(pid, timeout=20.0)
                report.setdefault("cleanup", {})[tag] = info
            except Exception as exc:
                report.setdefault("cleanup", {})[tag] = {"error": repr(exc)}
        # Also stop any leftover gateway owning the isolated socket.
        try:
            ident = _socket_identify(timeout=0.5)
            pid = ident.get("pid") if isinstance(ident, dict) else None
            if isinstance(pid, int) and pid > 0:
                recorded_start = (
                    ident.get("start_time") if isinstance(ident, dict) else None
                )
                _register_process_identity(
                    pid,
                    role="gateway:socket-owner",
                    start_time=recorded_start,
                )
                if _pid_alive(pid):
                    report.setdefault("cleanup", {})["isolated_socket_owner"] = _stop_pid(
                        pid,
                        timeout=20.0,
                        expected_start_time=recorded_start,
                        expected_cmdline_markers=(
                            "gateway.run",
                            "intellect_cli.main",
                            "gateway run",
                        ),
                    )
        except Exception:
            pass
        copied = _copy_home_logs()
        if copied:
            report["home_logs_copied"] = copied
        if return_code != 0:
            report["retained_temp_root"] = str(TEMP_ROOT)
        else:
            shutil.rmtree(TEMP_ROOT, ignore_errors=True)
            report["temp_root_removed"] = True
        for handle in OPENED_LOGS:
            try:
                handle.close()
            except Exception:
                pass
        report["finished_at"] = _utc_now()
        _write_json(RESULTS_DIR / "r06-multiprocess-e2e-report.json", report)
        passed = sum(1 for item in report["assertions"] if item["ok"])
        failed = [item for item in report["assertions"] if not item["ok"]]
        print(
            f"[e2e] status={report['status']} assertions={passed} passed, "
            f"{len(failed)} failed; report={RESULTS_DIR / 'r06-multiprocess-e2e-report.json'}"
        )
        if failed:
            for item in failed[:10]:
                print(f"[e2e]   FAILED: {item['name']}: {item['detail']}")
    return return_code


if __name__ == "__main__":
    sys.exit(main())
