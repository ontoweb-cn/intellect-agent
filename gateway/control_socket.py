"""Local control socket for the gateway (identify/status/drain, v1).

The PID file + runtime-status JSON on disk are *scans*: they tell a CLI or
updater what the last writer claimed, but never confirm a live listener.
This module adds a tiny request/response Unix-domain socket owned by the
gateway itself, so local tooling can ask the running process directly and
fall back to the disk scan when the socket is absent.

Protocol (v1): connect, send one line of JSON
``{"op": "identify"|"status"|"drain-request"|"drain-cancel"}``, receive one
line of JSON, close.

- ``identify`` → ``{"ok": true, "kind", "pid", "start_time", "version", "profile"}``
- ``status``   → identify fields plus the persisted runtime-status payload
  (gateway_state, platforms, served_profiles, exit_reason, …) and the
  incremental drain fields ``draining`` / ``drain_requested`` / ``drain``.
- ``drain-request`` (optional ``principal``, ``reason``, ``only_if_inactive``)
  → idempotently asks the gateway to refuse new turns without interrupting
  in-flight work.  Returns the canonical drain response (``action: "drain"``,
  ``draining``, ``already_draining``, ``requested_at``, ``expires_at``,
  ``drain``).  ``only_if_inactive=true`` never overwrites an already-active
  drain and returns the existing marker's fields with ``not_modified=true``.
  Optional ``owner_pid`` / ``owner_start_time`` record the requesting
  process so a dead updater's marker auto-releases instead of lingering
  until max-age (R-06 hardening).
- ``drain-cancel`` (optional ``principal``, ``expected_requested_at``,
  ``expected_owner_pid``) → idempotently clears the drain marker and
  re-accepts turns (``action: "cancel"``, ``was_draining``, ``removed``,
  ``superseded``, ``draining``, ``drain``).  With expectations, a marker
  owned by another caller is left in place and reported as
  ``removed=false, superseded=true, ok=true``.

``status`` and the drain verbs also merge an optional ``status_provider()``
dict (the gateway passes ``active_background_tasks``) and an optional
``extra_provider()`` dict (the multiplex supervisor). Both are additive.

Drain requests are persisted as a home-scoped marker
(``gateway.drain_control``) so they survive restarts and work across
processes; a watcher in the runner picks up markers written by other tools.

Every response also merges ``extra_provider()`` when the server was built
with one — the multiplex supervisor uses this to aggregate its per-profile
children (``role: supervisor`` + live served_profiles snapshot, MP-06).

Everything is best-effort and fail-closed to the existing scan layer: bind
failures disable the socket with a debug log, request errors return an
error object, and the server thread is a daemon so it can never block
shutdown.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import threading
import time
from typing import Any, Optional

from gateway.drain_control import (
    DRAIN_CANCEL_VERB,
    DRAIN_REQUEST_VERB,
    DrainControl,
    parse_drain_owner,
    parse_drain_principal,
    parse_drain_reason,
)
from gateway.status import build_pid_record, read_runtime_status
from intellect_constants import get_intellect_home, secure_parent_dir

logger = logging.getLogger(__name__)

CONTROL_SOCKET_NAME = "gateway.control.sock"
_REQUEST_TIMEOUT_S = 2.0
# Total wall-clock budget for one client connection (recv loop + response).
# A slow-loris client that trickles bytes can no longer reset the per-recv
# timeout indefinitely; the connection is closed once the overall deadline
# expires.
_CONNECTION_TOTAL_TIMEOUT_S = 2.0
# Kernel accept backlog. Generous on purpose: idle/held connections occupy
# it, and a full backlog makes the kernel REFUSE new connects — the
# semaphore below is the real concurrency cap.
_BACKLOG = 16
# Cap concurrently-served connections so a runaway local client can't
# exhaust threads. Same-user only (socket is 0600), so this is hygiene.
_MAX_CONCURRENT_CONNECTIONS = 8


def control_socket_path() -> Any:
    return get_intellect_home() / CONTROL_SOCKET_NAME


def _try_version() -> str:
    try:
        from intellect_cli import __version__

        return str(__version__)
    except Exception:
        return ""


def _active_profile_name_safe() -> str:
    """Profile this process serves (MP-06 identify field). Never raises."""
    try:
        from intellect_cli.profiles import get_active_profile_name

        return get_active_profile_name() or "default"
    except Exception:
        return "default"


def _safe_drain_state(drain_control: Any) -> dict:
    """Return the drain controller's status, failing *safe* on errors.

    An exception or malformed status must never make an unknown/present marker
    look like "not draining" (fail-open).  Report draining with an explicit
    ``marker_error`` instead so status callers and the CLI can surface the
    degraded state and cancel/overwrite the marker.
    """
    try:
        state = drain_control.status()
        if isinstance(state, dict) and isinstance(state.get("draining"), bool):
            return state
    except Exception as exc:
        logger.warning("drain-control status failed (%s) — reporting draining", exc)
    return {
        "draining": True,
        "drain_requested": True,
        "marker_present": True,
        "marker_error": "status_error",
        "status_error": True,
    }


def _parse_expected_requested_at(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("expected_requested_at must be a string")
    if (
        not raw.strip()
        or len(raw) > 64
        or not raw.isprintable()
    ):
        raise ValueError(
            "expected_requested_at must be 1..64 printable characters"
        )
    return raw


def _parse_expected_owner_pid(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError("expected_owner_pid must be a positive integer")
    if raw > 2**31 - 1:
        raise ValueError("expected_owner_pid is too large")
    return raw


def _handle_drain_request(
    op: str, req: dict, base: dict, drain_control: Any
) -> dict:
    """Handle drain-request / drain-cancel and merge the canonical response."""
    allowed = (
        {
            "op",
            "principal",
            "reason",
            "owner_pid",
            "owner_start_time",
            "only_if_inactive",
        }
        if op == DRAIN_REQUEST_VERB
        else {
            "op",
            "principal",
            "expected_requested_at",
            "expected_owner_pid",
        }
    )
    try:
        unexpected = sorted(str(key) for key in req if key not in allowed)
        if unexpected:
            raise ValueError(
                f"unexpected {op} parameter(s): {', '.join(unexpected)}"
            )
        principal = parse_drain_principal(req.get("principal"))
        if op == DRAIN_REQUEST_VERB:
            reason = parse_drain_reason(req.get("reason"))
            owner_pid, owner_start_time = parse_drain_owner(
                req.get("owner_pid"), req.get("owner_start_time")
            )
            only_if_inactive_raw = req.get("only_if_inactive")
            if only_if_inactive_raw is None:
                only_if_inactive = False
            elif isinstance(only_if_inactive_raw, bool):
                only_if_inactive = only_if_inactive_raw
            else:
                raise ValueError("only_if_inactive must be a boolean")
            request_kwargs: dict[str, Any] = {
                "principal": principal,
                "reason": reason,
            }
            if owner_pid is not None:
                request_kwargs["owner_pid"] = owner_pid
                request_kwargs["owner_start_time"] = owner_start_time
            if only_if_inactive:
                request_kwargs["only_if_inactive"] = True
            result = drain_control.request(**request_kwargs)
        else:
            expected_at = _parse_expected_requested_at(
                req.get("expected_requested_at")
            )
            expected_pid = _parse_expected_owner_pid(
                req.get("expected_owner_pid")
            )
            cancel_kwargs: dict[str, Any] = {"principal": principal}
            if expected_at is not None:
                cancel_kwargs["expected_requested_at"] = expected_at
            if expected_pid is not None:
                cancel_kwargs["expected_owner_pid"] = expected_pid
            result = drain_control.cancel(**cancel_kwargs)
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}
    except OSError as exc:
        return {
            "ok": False,
            "op": op,
            "error": f"drain marker write failed: {exc}",
        }
    except Exception as exc:
        return {"ok": False, "op": op, "error": f"drain control failed: {exc}"}
    if not isinstance(result, dict):
        return {
            "ok": False,
            "op": op,
            "error": "drain control returned an invalid response",
        }
    base.update(result)
    base["op"] = op
    if op == DRAIN_CANCEL_VERB:
        # A shutting-down gateway is still draining even after the reversible
        # external marker is cleared; keep the aggregate status field honest.
        try:
            runtime = read_runtime_status()
        except Exception:
            runtime = None
        if isinstance(runtime, dict) and runtime.get("gateway_state") == "draining":
            base["draining"] = True
    return base


def _merge_status_provider(base: dict, status_provider: Any) -> None:
    """Merge the gateway's additive status fields (e.g. background work)."""
    if status_provider is None:
        return
    try:
        extra = status_provider()
    except Exception as exc:
        logger.debug("status_provider failed: %s", exc)
        return
    if isinstance(extra, dict):
        base.update(extra)


_OWNER_FIELDS = ("owner_pid", "owner_start_time", "owner_alive", "owner_stale")


def _handle_request(
    req: Any,
    extra_provider: Any = None,
    drain_control: Any = None,
    status_provider: Any = None,
) -> dict:
    """Build the response payload for one decoded request object."""
    if not isinstance(req, dict):
        return {"ok": False, "error": "invalid request"}
    op = str(req.get("op") or "")
    # argv is deliberately stripped: it can carry config paths and other
    # per-host details a diagnostic endpoint has no business echoing back.
    base = {k: v for k, v in build_pid_record().items() if k != "argv"}
    base["ok"] = True
    base["op"] = op
    base["version"] = _try_version()
    base["profile"] = _active_profile_name_safe()
    if extra_provider is not None:
        try:
            extra = extra_provider()
            if isinstance(extra, dict):
                base.update(extra)
        except Exception:
            pass
    if op == "identify":
        return base
    if op == "status":
        try:
            runtime = read_runtime_status()
        except Exception as exc:
            logger.debug("runtime status read failed: %s", exc)
            runtime = None
        base["runtime_status"] = runtime
        dc = drain_control if drain_control is not None else DrainControl()
        drain_state = _safe_drain_state(dc)
        drain_active = bool(drain_state.get("draining"))
        runtime_draining = (
            isinstance(runtime, dict)
            and runtime.get("gateway_state") == "draining"
        )
        base["draining"] = bool(drain_active or runtime_draining)
        base["drain_requested"] = drain_active
        base["drain"] = drain_state
        for key in _OWNER_FIELDS:
            if key in drain_state:
                base[key] = drain_state[key]
        _merge_status_provider(base, status_provider)
        return base
    if op in (DRAIN_REQUEST_VERB, DRAIN_CANCEL_VERB):
        dc = drain_control if drain_control is not None else DrainControl()
        result = _handle_drain_request(op, req, base, dc)
        if isinstance(result, dict) and result.get("ok"):
            for key in _OWNER_FIELDS:
                if key in result and key not in base:
                    base[key] = result[key]
            _merge_status_provider(result, status_provider)
        return result
    return {"ok": False, "error": f"unknown op: {op!r}"}


def _peer_uid(conn: socket.socket) -> Optional[int]:
    """Best-effort peer UID of a connected AF_UNIX socket.

    Linux exposes ``SO_PEERCRED``; macOS/BSD expose ``getpeereid(2)`` which
    Python does not wrap, so resolve it via ``ctypes``.  Returns None when
    unavailable (callers then rely on the 0600 socket mode).  Windows has
    neither primitive, so this always returns None there and local access
    control depends on the socket directory's ACL.
    """
    try:
        if hasattr(socket, "SO_PEERCRED"):
            raw = conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            _pid, uid, _gid = struct.unpack("3i", raw)
            return int(uid)
    except Exception:
        pass
    try:  # macOS / BSD
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        getpeereid = getattr(libc, "getpeereid", None)
        if getpeereid is None:
            return None
        uid = ctypes.c_uint()
        gid = ctypes.c_uint()
        getpeereid.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ]
        getpeereid.restype = ctypes.c_int
        if getpeereid(int(conn.fileno()), ctypes.byref(uid), ctypes.byref(gid)) == 0:
            return int(uid.value)
    except Exception:
        pass
    return None


def _peer_allowed(conn: socket.socket) -> bool:
    """Reject connections from a different UID; allow when unverifiable.

    Platforms without ``os.getuid`` (Windows) and peers whose UID cannot be
    resolved are deliberately fail-open; there the security boundary is the
    socket directory permissions/ACL, not this UID comparison.
    """
    uid = _peer_uid(conn)
    if uid is None:
        return True
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        # Windows has no os.getuid; the peer UID is unverifiable there.
        return True
    try:
        expected = getuid()
    except Exception:
        return True
    if uid != expected:
        logger.warning(
            "Rejecting control socket connection from uid=%s (expected uid=%s)",
            uid,
            expected,
        )
        return False
    return True


def _serve_connection(
    conn: socket.socket,
    extra_provider: Any = None,
    drain_control: Any = None,
    status_provider: Any = None,
) -> None:
    try:
        with conn:
            if not _peer_allowed(conn):
                return
            deadline = time.monotonic() + _CONNECTION_TOTAL_TIMEOUT_S
            conn.settimeout(_REQUEST_TIMEOUT_S)
            chunks = b""
            while b"\n" not in chunks:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                conn.settimeout(min(_REQUEST_TIMEOUT_S, remaining))
                data = conn.recv(4096)
                if not data:
                    break
                chunks += data
                if len(chunks) > 65536:
                    break
            line = chunks.split(b"\n", 1)[0].strip()
            try:
                req = json.loads(line.decode("utf-8")) if line else {}
                resp = _handle_request(
                    req, extra_provider, drain_control, status_provider
                )
            except (ValueError, UnicodeDecodeError):
                resp = {"ok": False, "error": "invalid json"}
            except Exception as exc:
                logger.warning("control socket request failed: %s", exc)
                resp = {"ok": False, "error": "internal error"}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            conn.settimeout(min(_REQUEST_TIMEOUT_S, remaining))
            conn.sendall(json.dumps(resp, ensure_ascii=False).encode("utf-8") + b"\n")
    except OSError:
        pass


class ControlSocketServer:
    """Background thread serving the control socket. Best-effort."""

    def __init__(
        self,
        path=None,
        extra_provider: Any = None,
        drain_control: Any = None,
        status_provider: Any = None,
    ) -> None:
        """``extra_provider``: optional zero-arg callable merged into every
        response (evaluated per request — the supervisor uses it to expose a
        live served_profiles snapshot, MP-06).

        ``drain_control``: optional object implementing ``status()``,
        ``request(principal=..., reason=...)`` and ``cancel(principal=...)``.
        Defaults to a home-scoped :class:`~gateway.drain_control.DrainControl`.

        ``status_provider``: optional zero-arg callable whose dict is merged
        into ``status`` and drain-verb responses only (the gateway uses it to
        expose ``active_background_tasks``). Identify stays lean.
        """
        self._path = path or control_socket_path()
        self._extra_provider = extra_provider
        self._drain_control = drain_control
        self._status_provider = status_provider
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._created_file = False

    @property
    def path(self):
        return self._path

    def start(self) -> bool:
        try:
            if self._path.is_symlink():
                logger.warning(
                    "Refusing to bind control socket through symlink: %s", self._path
                )
                return False
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Tighten the home/control directory (best-effort, refuses root
            # and top-level dirs) so marker/socket state is not world-readable.
            if self._path.is_absolute():
                secure_parent_dir(self._path)
            # AF_UNIX paths are capped at ~104 bytes (macOS) / 108 (Linux).
            # A deep INTELLECT_HOME silently exceeds it: bind fails and the
            # socket disables itself — under the multiplex supervisor that
            # would leave the child permanently "not ready", so surface it.
            if len(str(self._path)) >= 100:
                logger.warning(
                    "Control socket path is %d chars (%s ...) — AF_UNIX "
                    "paths must stay under ~104; the socket will be "
                    "DISABLED and the gateway will look not-ready to the "
                    "multiplex supervisor. Move INTELLECT_HOME to a shorter "
                    "path.",
                    len(str(self._path)), str(self._path)[:60],
                )
            # A stale socket file from a crashed gateway blocks bind; probe
            # it first and reclaim only if nothing answers.
            if self._path.exists():
                if not _socket_is_live(self._path):
                    self._path.unlink(missing_ok=True)
                else:
                    logger.debug(
                        "Control socket %s already served by another process", self._path
                    )
                    return False
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            # Bind under a tightened umask so the socket is 0600 from the
            # instant it becomes reachable — bind-then-chmod would leave a
            # TOCTOU window where other local users could connect.
            old_umask = os.umask(0o177)
            try:
                sock.bind(str(self._path))
            finally:
                os.umask(old_umask)
            self._created_file = True
            sock.listen(_BACKLOG)
            sock.settimeout(1.0)
            self._sock = sock
        except OSError as exc:
            logger.debug("Control socket bind failed (%s): %s", self._path, exc)
            return False

        self._thread = threading.Thread(
            target=self._serve, name="gateway-control-socket", daemon=True
        )
        self._thread.start()
        logger.debug("Control socket serving at %s", self._path)
        return True

    def _serve(self) -> None:
        slots = threading.Semaphore(_MAX_CONCURRENT_CONNECTIONS)
        while not self._stop.is_set():
            try:
                assert self._sock is not None
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not slots.acquire(blocking=False):
                # Over the concurrent-connection cap — shed the excess
                # instead of spawning an unbounded thread per connection.
                try:
                    conn.close()
                except OSError:
                    pass
                continue

            def _serve_with_slot(c=conn):
                try:
                    _serve_connection(
                        c,
                        self._extra_provider,
                        self._drain_control,
                        self._status_provider,
                    )
                finally:
                    slots.release()

            threading.Thread(target=_serve_with_slot, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._created_file:
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                pass


def _socket_is_live(path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            probe.connect(str(path))
            probe.sendall(b'{"op": "identify"}\n')
            probe.settimeout(1.0)
            return bool(probe.recv(4096))
    except OSError:
        return False


def start_control_socket(
    drain_control: Any = None,
    status_provider: Any = None,
) -> Optional[ControlSocketServer]:
    """Start the control socket if possible; None when unavailable."""
    server = ControlSocketServer(
        drain_control=drain_control, status_provider=status_provider
    )
    return server if server.start() else None


def query_control_socket(
    op: str, timeout: float = _REQUEST_TIMEOUT_S, path=None, params=None
) -> Optional[dict]:
    """Client-side helper for CLI/updater. None → socket absent/unusable.

    Callers should treat None as "no live socket" and fall back to the
    PID-file / runtime-status scan layer.  ``params`` are merged into the
    one-line request object (e.g. ``{"principal": "updater"}`` for drains).
    """
    sock_path = path if path is not None else control_socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(sock_path))
            payload = {"op": op}
            if params:
                payload.update(params)
            sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
            buf = b""
            while b"\n" not in buf:
                data = sock.recv(4096)
                if not data:
                    break
                buf += data
            line = buf.split(b"\n", 1)[0].strip()
            return json.loads(line.decode("utf-8")) if line else None
    except (OSError, ValueError):
        return None
