"""External drain control: marker contract + shared drain verbs (R-06).

Local tooling (CLI, updater, multiprocess supervisor) can ask a running
gateway to stop accepting **new** turns without interrupting in-flight work.
The request is a small JSON marker at ``{INTELLECT_HOME}/.drain_request.json``
so it works across processes and survives a gateway restart; the gateway's
drain watcher polls it and flips the runner's reversible drain flag.
``drain-cancel`` removes the marker and re-accepts turns.

Two lenient staleness signals deactivate a leftover marker (either suffices):

* **epoch mismatch** — the marker records the host instantiation epoch
  (``boot_id`` + PID-1 start time on Linux) so a marker that survived a
  machine/container reboot is ignored;
* **max age** — :data:`DRAIN_REQUEST_MAX_AGE_SECONDS` bounds a same-epoch
  orphan that was never cancelled.  Re-requesting refreshes the marker.

Optional owner liveness (R-06 hardening): update-driven markers may record
``owner_pid`` (and ``owner_start_time`` to guard PID reuse). While the owner
process is alive the marker behaves as before; once the owner dies within the
same instantiation epoch the marker reads as inactive and is auto-removed, so
a SIGKILLed updater cannot leave a replacement gateway drained until max age.
Legacy markers without owner fields keep the original semantics.

Robustness (review P2-2/P2-3/P2-4):

* Reads never raise.  Non-UTF-8 / oversized / symlinked / non-regular /
  unreadable / malformed markers are treated as *present but corrupt*: they
  still read as drain-active, bounded by the marker's file mtime and the
  max-age ceiling, and a future ``requested_at`` (or future mtime) is clamped
  to "now" so it cannot bypass max-age forever.
* Writes use a dedicated atomic writer (same-dir ``mkstemp`` + fsync +
  ``os.replace``, final mode 0600, parent directory 0700) that refuses to
  overwrite a symlink or non-regular file.  ``os.replace`` never follows a
  destination symlink, so a racing link swap can only replace the link
  itself, never a victim target.
* All marker reads/writes/clears/cancels are serialised through a
  cross-process file lock (POSIX ``fcntl.flock``, Windows ``msvcrt``
  fallback, plus an in-process RLock for thread safety).  Stale-owner cleanup
  re-reads and verifies the marker *inside* the lock and reports ``cleared``
  only when this call actually unlinked it.

Conditional API (consumed by CLI/updater, review P2-5):

* ``request_drain(..., only_if_inactive=True)`` checks under the lock and
  never overwrites an already-active drain; it returns
  ``already_draining=True`` plus the existing marker's fields.
* ``clear_drain_request(..., expected_requested_at=..., expected_owner_pid=...)``
  and ``cancel_drain(...)`` with the same optional expectations perform a
  compare-and-delete under the lock.  ``cancel_drain`` reports both
  ``removed`` and ``superseded`` (mismatch -> marker left in place,
  ``ok=True``).
"""

from __future__ import annotations

import errno
import json
import logging
import os
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from intellect_constants import get_intellect_home, secure_parent_dir

try:  # POSIX cross-process lock
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows fallback
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DRAIN_REQUEST_FILENAME = ".drain_request.json"
DRAIN_LOCK_FILENAME = ".drain_request.lock"
DRAIN_REQUEST_MAX_AGE_SECONDS = 3600.0
DRAIN_REQUEST_MAX_BYTES = 16 * 1024
DRAIN_REQUEST_MAX_TS_CHARS = 64
DRAIN_EXPECTED_AT_MAX_CHARS = 64
DRAIN_REQUEST_VERB = "drain-request"
DRAIN_CANCEL_VERB = "drain-cancel"
DEFAULT_PRINCIPAL = "drain-control"
MAX_PRINCIPAL_CHARS = 128
MAX_REASON_CHARS = 256
OWNER_PID_FIELD = "owner_pid"
OWNER_START_TIME_FIELD = "owner_start_time"

# ── In-process + cross-process marker lock ────────────────────────────────

_LOCK_REGISTRY_GUARD = threading.Lock()
_LOCK_REGISTRY: dict[str, threading.RLock] = {}
_THREAD_STATE = threading.local()


def _thread_lock_for(key: str) -> threading.RLock:
    with _LOCK_REGISTRY_GUARD:
        lock = _LOCK_REGISTRY.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCK_REGISTRY[key] = lock
        return lock


def _open_lock_file(
    lock_path: Path, *, create: bool, secure_parent: bool = False
) -> Optional[int]:
    """Open the lock file without following symlinks; None when unavailable."""
    flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT
    try:
        if create and secure_parent:
            lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if lock_path.is_absolute():
                secure_parent_dir(lock_path)
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        logger.debug("drain-control: cannot open marker lock %s: %s", lock_path, exc)
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        if create:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        return fd
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None


def _acquire_os_lock(fd: int) -> None:
    if fcntl is not None:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                return
            except InterruptedError:
                continue
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                logger.debug("drain-control: fcntl lock failed: %s", exc)
                return
    if msvcrt is not None:  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    return
                except OSError:
                    time.sleep(0.05)
        except OSError:
            return


def _release_os_lock(fd: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return
    if msvcrt is not None:  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def _marker_lock(home: Path, *, create: bool = False, required: bool = False):
    """Serialise drain-marker access across threads and processes.

    Yields True when the cross-process lock was acquired.  When ``required``
    is False a lock failure degrades to an unlocked best-effort access (reads
    must never raise); when True an OSError is raised instead.
    """
    home_path = Path(home)
    lock_path = home_path / DRAIN_LOCK_FILENAME
    try:
        key = str(lock_path.resolve(strict=False))
    except OSError:
        key = str(lock_path)
    state = getattr(_THREAD_STATE, "held", None)
    if state is None:
        state = {}
        _THREAD_STATE.held = state
    held = state.get(key)
    if held is not None:
        held["depth"] += 1
        try:
            yield bool(held.get("fd") is not None or held.get("locked", False))
        finally:
            held["depth"] -= 1
        return

    inproc = _thread_lock_for(key)
    inproc.acquire()
    fd: Optional[int] = None
    locked = False
    try:
        if create or home_path.exists():
            # Create the lock file on first use even for reads so concurrent
            # writers/cleaners coordinate; only write paths tighten the parent
            # directory (reads must not mutate the home's permissions).
            fd = _open_lock_file(
                lock_path, create=True, secure_parent=create
            )
            if fd is not None:
                _acquire_os_lock(fd)
                locked = True
        if required and not locked:
            raise OSError(f"drain marker lock unavailable: {lock_path}")
        state[key] = {"fd": fd, "locked": locked, "depth": 1}
        try:
            yield locked
        finally:
            state.pop(key, None)
    finally:
        if fd is not None:
            if locked:
                _release_os_lock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        inproc.release()


# ── Time / identity helpers ───────────────────────────────────────────────


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > DRAIN_REQUEST_MAX_TS_CHARS:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def current_instantiation_epoch() -> str:
    """Identity of THIS host/container instantiation ("<boot_id>:<pid1_start>").

    Empty on platforms without ``/proc`` (macOS, native Windows) — an empty
    epoch disables the reboot check rather than failing closed.
    """
    boot_id = ""
    pid1_start = ""
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="utf-8"
        ).strip()
    except (OSError, UnicodeDecodeError):
        pass
    try:
        # "<pid> (<comm>) <state> ...": comm may contain spaces/parens, so
        # split on the LAST ')'. starttime is field 22 (1-indexed) = tail
        # index 19 (tail starts at field 3).
        stat_text = Path("/proc/1/stat").read_text(encoding="utf-8")
        pid1_start = stat_text.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError, UnicodeDecodeError):
        pass
    return f"{boot_id}:{pid1_start}" if (boot_id or pid1_start) else ""


def parse_drain_owner(
    owner_pid: Any, owner_start_time: Any = None
) -> tuple[Optional[int], Optional[int]]:
    """Validate optional drain-owner fields (``owner_pid`` + process start time).

    ``owner_pid`` identifies the process that requested the drain (the updater
    for update-driven drains). When that process dies within the same host
    instantiation epoch, the marker is treated as inactive instead of waiting
    for max-age. Legacy callers omit both fields and keep the old semantics.
    """
    pid: Optional[int] = None
    if owner_pid is not None:
        if (
            isinstance(owner_pid, bool)
            or not isinstance(owner_pid, int)
            or owner_pid <= 0
        ):
            raise ValueError("owner_pid must be a positive integer")
        if owner_pid > 2**31 - 1:
            raise ValueError("owner_pid is too large")
        pid = owner_pid
    start: Optional[int] = None
    if owner_start_time is not None:
        if (
            isinstance(owner_start_time, bool)
            or not isinstance(owner_start_time, int)
            or owner_start_time < 0
        ):
            raise ValueError("owner_start_time must be a non-negative integer")
        if owner_start_time > 2**63 - 1:
            raise ValueError("owner_start_time is too large")
        start = owner_start_time
    if start is not None and pid is None:
        raise ValueError("owner_start_time requires owner_pid")
    return pid, start


def current_owner_identity() -> dict:
    """Return ``{"owner_pid", "owner_start_time"}`` for the current process."""
    pid = os.getpid()
    start: Optional[int] = None
    try:
        from gateway.status import get_process_start_time

        start = get_process_start_time(pid)
    except Exception:
        start = None
    return {
        OWNER_PID_FIELD: pid,
        OWNER_START_TIME_FIELD: start,
    }


def owner_process_alive(
    owner_pid: Optional[int], owner_start_time: Optional[int] = None
) -> Optional[bool]:
    """Return True/False when owner liveness can be determined, else None.

    A zombie owner counts as dead (its PID still exists until reaped, but it
    can never clean up its marker). When ``owner_start_time`` is recorded and
    the current process start time differs, the PID was reused and the
    original owner is dead.
    """
    if owner_pid is None:
        return None
    try:
        pid = int(owner_pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        from gateway.status import _pid_exists, get_process_start_time
    except Exception:
        return None
    try:
        if not _pid_exists(pid):
            return False
    except Exception:
        return None
    try:
        import psutil  # type: ignore

        try:
            proc = psutil.Process(pid)
            if proc.status() == psutil.STATUS_ZOMBIE:
                return False
        except psutil.NoSuchProcess:
            return False
        except Exception:
            pass
    except Exception:
        pass
    if owner_start_time is not None:
        try:
            current_start = get_process_start_time(pid)
        except Exception:
            current_start = None
        if current_start is not None:
            try:
                if int(current_start) != int(owner_start_time):
                    return False
            except (TypeError, ValueError):
                pass
    return True


def _owner_state(body: dict) -> dict:
    raw_pid = body.get(OWNER_PID_FIELD)
    raw_start = body.get(OWNER_START_TIME_FIELD)
    owner_pid = (
        raw_pid
        if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0
        else None
    )
    owner_start_time = (
        raw_start
        if isinstance(raw_start, int)
        and not isinstance(raw_start, bool)
        and raw_start >= 0
        else None
    )
    if owner_pid is None:
        return {
            "owner_pid": None,
            "owner_start_time": owner_start_time,
            "owner_alive": None,
            "owner_stale": False,
        }
    alive = owner_process_alive(owner_pid, owner_start_time)
    return {
        "owner_pid": owner_pid,
        "owner_start_time": owner_start_time,
        "owner_alive": alive,
        "owner_stale": alive is False,
    }


def drain_request_path(home: Optional[Path] = None) -> Path:
    """Absolute path to the drain-request marker, respecting INTELLECT_HOME."""
    base = Path(home) if home is not None else get_intellect_home()
    return base / DRAIN_REQUEST_FILENAME


def drain_lock_path(home: Optional[Path] = None) -> Path:
    """Absolute path to the marker lock file."""
    base = Path(home) if home is not None else get_intellect_home()
    return base / DRAIN_LOCK_FILENAME


# ── Robust marker read ────────────────────────────────────────────────────


def _read_marker_unlocked(
    path: Path,
) -> tuple[bool, Optional[dict], Optional[str], Optional[os.stat_result]]:
    """Read the marker without locking. Returns (present, body, error, stat).

    ``body`` is a dict for a valid JSON object; ``{}`` when present but
    corrupt/unreadable; ``None`` when absent. ``error`` classifies corrupt
    conditions so status can surface them explicitly.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False, None, None, None
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False, None, None, None
        logger.warning("drain-control: failed to stat %s: %s", path, exc)
        return True, {}, "stat_error", None

    if stat.S_ISLNK(st.st_mode):
        return True, {}, "symlink", st
    if not stat.S_ISREG(st.st_mode):
        return True, {}, "not_regular_file", st
    if st.st_size > DRAIN_REQUEST_MAX_BYTES:
        return True, {}, "too_large", st

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return False, None, None, None
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False, None, None, None
        logger.warning("drain-control: failed to open %s: %s", path, exc)
        return True, {}, "read_error", st

    marker_stat = st
    try:
        fst = os.fstat(fd)
        marker_stat = fst
        if not stat.S_ISREG(fst.st_mode):
            return True, {}, "not_regular_file", fst
        if fst.st_size > DRAIN_REQUEST_MAX_BYTES:
            return True, {}, "too_large", fst
        chunks: list[bytes] = []
        total = 0
        limit = DRAIN_REQUEST_MAX_BYTES + 1
        while total < limit:
            try:
                chunk = os.read(fd, min(4096, limit - total))
            except OSError as exc:
                logger.warning("drain-control: failed to read %s: %s", path, exc)
                return True, {}, "read_error", marker_stat
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
        if len(raw) > DRAIN_REQUEST_MAX_BYTES:
            return True, {}, "too_large", marker_stat
    except OSError as exc:
        logger.warning("drain-control: fstat failed for %s: %s", path, exc)
        return True, {}, "read_error", marker_stat
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return True, {}, "invalid_encoding", marker_stat
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return True, {}, "invalid_json", marker_stat
    if not isinstance(data, dict):
        return True, {}, "invalid_payload", marker_stat
    return True, data, None, marker_stat


def read_drain_request(*, home: Optional[Path] = None) -> Optional[dict]:
    """Return the marker payload, ``{}`` if present but unparseable, None if absent.

    Never raises.  A corrupt or unreadable marker is reported as present
    (``{}``) so callers fail-safe toward quiescing instead of treating a
    damaged marker as "no drain".
    """
    try:
        path = drain_request_path(home=home)
        with _marker_lock(path.parent):
            present, body, _error, _st = _read_marker_unlocked(path)
    except Exception as exc:
        logger.warning("drain-control: read failed: %s", exc)
        return {}
    if not present:
        return None
    return body if isinstance(body, dict) else {}


# ── State calculation ─────────────────────────────────────────────────────


def _max_age(max_age_seconds: Optional[float]) -> float:
    if max_age_seconds is None:
        return float(DRAIN_REQUEST_MAX_AGE_SECONDS)
    return max(0.0, float(max_age_seconds))


def _effective_max_age(body: dict, max_age_seconds: Optional[float]) -> float:
    """Marker-declared max age (capped by the module ceiling) unless overridden."""
    if max_age_seconds is not None:
        return _max_age(max_age_seconds)
    ceiling = _max_age(None)
    raw = body.get("max_age_seconds")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return ceiling
        if value == value and value not in (float("inf"), float("-inf")):
            return min(value, ceiling)
    return ceiling


def _effective_timestamp(
    raw: Any, fallback_mtime: Optional[float], *, now: datetime
) -> tuple[Optional[datetime], str, bool]:
    """Resolve a trustworthy marker timestamp.

    Future timestamps (clock rollback / crafted marker) are clamped to ``now``
    so they can never extend the max-age window.  Falls back to file mtime for
    malformed markers (also clamped if in the future).
    """
    parsed = _parse_iso(raw)
    if parsed is not None:
        if parsed > now:
            return now, "requested_at", True
        return parsed, "requested_at", False
    if fallback_mtime is not None:
        try:
            dt = datetime.fromtimestamp(fallback_mtime, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            dt = None
        if dt is not None:
            if dt > now:
                return now, "mtime", True
            return dt, "mtime", False
    return None, "none", False


def _state_for_marker(
    body: dict,
    path: Path,
    *,
    max_age_seconds: Optional[float] = None,
    stat_result: Optional[os.stat_result] = None,
    marker_error: Optional[str] = None,
) -> dict:
    if not isinstance(body, dict):
        body = {}
    limit = _effective_max_age(body, max_age_seconds)
    raw_epoch = body.get("epoch")
    # A non-string epoch is malformed metadata, not evidence of a reboot:
    # ignore the epoch mismatch (fail-safe active) and surface marker_error.
    marker_epoch = raw_epoch if isinstance(raw_epoch, str) else None
    epoch_invalid = raw_epoch is not None and not isinstance(raw_epoch, str)
    current_epoch = current_instantiation_epoch()
    epoch_stale = bool(
        current_epoch and marker_epoch and marker_epoch != current_epoch
    )
    mtime: Optional[float] = None
    if stat_result is not None:
        mtime = getattr(stat_result, "st_mtime", None)
    elif not marker_error:
        try:
            mtime = os.lstat(path).st_mtime
        except OSError:
            mtime = None
    now = _utc_now()
    requested_dt, timestamp_source, clamped = _effective_timestamp(
        body.get("requested_at"), mtime, now=now
    )
    age: Optional[float] = None
    expired = False
    expires_at: Optional[str] = None
    if requested_dt is not None:
        age = (now - requested_dt).total_seconds()
        if age < 0:
            age = 0.0
        expired = age > limit
        try:
            expires_at = datetime.fromtimestamp(
                requested_dt.timestamp() + limit, tz=timezone.utc
            ).isoformat()
        except (OverflowError, OSError, ValueError):
            expires_at = None
    owner = _owner_state(body)
    # Owner liveness only applies within the same host instantiation; a
    # cross-epoch marker is already stale via ``epoch_stale``. On platforms
    # without an epoch token (macOS/Windows: empty string) owner checks still
    # apply because the epoch comparison cannot detect a reboot there.
    owner_stale = bool(owner["owner_stale"]) and not epoch_stale
    active = not epoch_stale and not expired and not owner_stale

    raw_requested_at = body.get("requested_at")
    raw_principal = body.get("principal")
    raw_reason = body.get("reason")
    return {
        "draining": active,
        "drain_requested": active,
        "marker_present": True,
        "requested_at": (
            raw_requested_at if isinstance(raw_requested_at, str) else None
        ),
        "expires_at": expires_at,
        "principal": raw_principal if isinstance(raw_principal, str) else None,
        "reason": raw_reason if isinstance(raw_reason, str) else None,
        "expired": expired,
        "epoch_stale": epoch_stale,
        "owner_pid": owner["owner_pid"],
        "owner_start_time": owner["owner_start_time"],
        "owner_alive": owner["owner_alive"],
        "owner_stale": owner_stale,
        "stale_owner_marker_cleared": False,
        "age_seconds": round(age, 3) if age is not None else None,
        "max_age_seconds": limit,
        "timestamp_source": timestamp_source,
        "requested_at_clamped": clamped,
        "marker_error": (
            marker_error
            if marker_error is not None
            else ("invalid_epoch" if epoch_invalid else None)
        ),
    }


def _empty_state(max_age_seconds: Optional[float] = None) -> dict:
    return {
        "draining": False,
        "drain_requested": False,
        "marker_present": False,
        "requested_at": None,
        "expires_at": None,
        "principal": None,
        "reason": None,
        "expired": False,
        "epoch_stale": False,
        "owner_pid": None,
        "owner_start_time": None,
        "owner_alive": None,
        "owner_stale": False,
        "stale_owner_marker_cleared": False,
        "age_seconds": None,
        "max_age_seconds": _max_age(max_age_seconds),
        "timestamp_source": "none",
        "requested_at_clamped": False,
        "marker_error": None,
    }


def _marker_matches_observed(current: Any, observed: dict) -> bool:
    if not isinstance(current, dict):
        return False
    return (
        current.get("requested_at") == observed.get("requested_at")
        and current.get(OWNER_PID_FIELD) == observed.get(OWNER_PID_FIELD)
        and current.get(OWNER_START_TIME_FIELD) == observed.get(OWNER_START_TIME_FIELD)
    )


def _unlink_marker_path(path: Path) -> tuple[bool, Optional[str]]:
    """Safely remove the marker path without following symlinks.

    Removes regular files / symlinks / FIFOs via ``unlink`` and empty
    directories via non-recursive ``rmdir`` (so a corrupt ``mkdir``-shaped
    marker can still be cleared by drain-cancel).  Never removes a non-empty
    directory.  Returns ``(removed, error_message)``.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        return False, str(exc)
    try:
        if stat.S_ISDIR(st.st_mode):
            os.rmdir(path)
        else:
            os.unlink(path)
        return True, None
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        return False, str(exc)


def _clear_stale_owner_marker(path: Path, observed: dict) -> bool:
    """Remove an owner-stale marker if unchanged since observation.

    The caller MUST hold the marker lock.  The validation re-read happens
    inside the lock; a marker replaced by another request (or corrupted)
    is left untouched.  Returns True only when this call actually unlinked
    the observed marker.
    """
    present, current, error, _st = _read_marker_unlocked(path)
    if not present or error is not None or not isinstance(current, dict):
        return False
    if not _marker_matches_observed(current, observed):
        # Another request replaced the marker concurrently — leave it alone.
        return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.debug("drain-control: stale-owner cleanup unlink failed: %s", exc)
        return False


def drain_status(
    *,
    home: Optional[Path] = None,
    max_age_seconds: Optional[float] = None,
    cleanup_stale_owner: bool = True,
) -> dict:
    """Full drain state for status/control verbs. Never raises.

    When a marker's owner process is dead (same epoch) the state is inactive
    and, if ``cleanup_stale_owner`` is true, the observed marker file is
    removed *inside the marker lock* after re-validating it and
    ``stale_owner_marker_cleared`` records whether this call unlinked it.
    Other fields describe the marker as observed by this read (e.g.
    ``marker_present``).
    """
    try:
        path = drain_request_path(home=home)
        with _marker_lock(path.parent) as locked:
            present, body, error, st = _read_marker_unlocked(path)
            if not present:
                return _empty_state(max_age_seconds=max_age_seconds)
            state = _state_for_marker(
                body if isinstance(body, dict) else {},
                path,
                max_age_seconds=max_age_seconds,
                stat_result=st,
                marker_error=error,
            )
            if state.get("owner_stale") and cleanup_stale_owner:
                cleared = (
                    _clear_stale_owner_marker(
                        path, body if isinstance(body, dict) else {}
                    )
                    if locked
                    else False
                )
                state["stale_owner_marker_cleared"] = cleared
                if cleared:
                    logger.info(
                        "drain-control: cleared stale marker owned by dead process "
                        "(pid=%s)",
                        state.get("owner_pid"),
                    )
            return state
    except Exception as exc:
        # Fail-safe: an unknown marker state must never report not-draining.
        logger.warning("drain-control: status check failed: %s", exc)
        fallback = _empty_state(max_age_seconds=max_age_seconds)
        fallback.update(
            {
                "draining": True,
                "drain_requested": True,
                "marker_error": "status_error",
            }
        )
        return fallback


def drain_requested(
    *,
    home: Optional[Path] = None,
    max_age_seconds: Optional[float] = None,
    cleanup_stale_owner: bool = True,
) -> bool:
    """True iff an active (present, same-epoch, unexpired, live-owner) marker exists."""
    try:
        return bool(
            drain_status(
                home=home,
                max_age_seconds=max_age_seconds,
                cleanup_stale_owner=cleanup_stale_owner,
            )["draining"]
        )
    except Exception as exc:
        logger.warning("drain-control: drain_requested failed (%s) — holding drain", exc)
        return True


# ── Safe atomic marker write ──────────────────────────────────────────────


def _atomic_write_drain_marker(path: Path, payload: dict) -> None:
    """Write the marker atomically without following symlinks.

    Same-directory ``mkstemp`` (0600) + fsync + ``os.replace``; parent
    directory is tightened to 0700.  Refuses to overwrite a symlink or any
    other non-regular file.  ``os.replace`` replaces a destination symlink
    rather than following it, so even a race can only replace the link itself.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_absolute():
        secure_parent_dir(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise OSError(f"cannot inspect drain marker path {path}: {exc}") from exc
    if st is not None and (stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode)):
        raise OSError(
            f"refusing to overwrite non-regular drain marker path: {path}"
        )
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=".drain_request.", suffix=".tmp"
    )
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(path))
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_drain_payload(
    *,
    principal: str,
    reason: str,
    max_age_seconds: Optional[float],
    owner_pid: Optional[int],
    owner_start_time: Optional[int],
) -> dict:
    now = _utc_now()
    limit = _max_age(max_age_seconds)
    try:
        expires_at = datetime.fromtimestamp(
            now.timestamp() + limit, tz=timezone.utc
        ).isoformat()
    except (OverflowError, OSError, ValueError):
        expires_at = None
    payload = {
        "action": "drain",
        "requested_at": now.isoformat(),
        "expires_at": expires_at,
        "principal": principal,
        "reason": reason,
        "epoch": current_instantiation_epoch(),
        "max_age_seconds": limit,
        "version": 1,
    }
    if owner_pid is not None:
        payload[OWNER_PID_FIELD] = owner_pid
        if owner_start_time is not None:
            payload[OWNER_START_TIME_FIELD] = owner_start_time
    return payload


def write_drain_request(
    *,
    principal: str = DEFAULT_PRINCIPAL,
    reason: str = "",
    home: Optional[Path] = None,
    max_age_seconds: Optional[float] = None,
    owner_pid: Optional[int] = None,
    owner_start_time: Optional[int] = None,
) -> dict:
    """Atomically write the drain marker; returns the persisted payload.

    Re-writing refreshes ``requested_at`` (keep-alive past max age).  Refuses
    to write through symlinks/non-regular paths and uses final mode 0600 in a
    0700 parent directory.
    """
    owner_pid, owner_start_time = parse_drain_owner(owner_pid, owner_start_time)
    principal = parse_drain_principal(principal)
    reason = parse_drain_reason(reason)
    payload = _build_drain_payload(
        principal=principal,
        reason=reason,
        max_age_seconds=max_age_seconds,
        owner_pid=owner_pid,
        owner_start_time=owner_start_time,
    )
    path = drain_request_path(home=home)
    with _marker_lock(path.parent, create=True, required=True):
        _atomic_write_drain_marker(path, payload)
    return payload


def _validate_expected_fields(
    expected_requested_at: Any, expected_owner_pid: Any
) -> None:
    if expected_requested_at is not None:
        if not isinstance(expected_requested_at, str):
            raise ValueError("expected_requested_at must be a string")
        if (
            not expected_requested_at.strip()
            or len(expected_requested_at) > DRAIN_EXPECTED_AT_MAX_CHARS
            or not expected_requested_at.isprintable()
        ):
            raise ValueError(
                "expected_requested_at must be 1.."
                f"{DRAIN_EXPECTED_AT_MAX_CHARS} printable characters"
            )
    if expected_owner_pid is not None:
        if (
            isinstance(expected_owner_pid, bool)
            or not isinstance(expected_owner_pid, int)
            or expected_owner_pid <= 0
        ):
            raise ValueError("expected_owner_pid must be a positive integer")
        if expected_owner_pid > 2**31 - 1:
            raise ValueError("expected_owner_pid is too large")


def _marker_matches_expected(
    body: Any,
    error: Optional[str],
    expected_requested_at: Optional[str],
    expected_owner_pid: Optional[int],
) -> bool:
    if error is not None or not isinstance(body, dict):
        return False
    if expected_requested_at is not None:
        current_at = body.get("requested_at")
        if not isinstance(current_at, str) or current_at != expected_requested_at:
            return False
    if expected_owner_pid is not None:
        current_pid = body.get(OWNER_PID_FIELD)
        if (
            isinstance(current_pid, bool)
            or not isinstance(current_pid, int)
            or current_pid != expected_owner_pid
        ):
            return False
    return True


def clear_drain_request(
    *,
    home: Optional[Path] = None,
    expected_requested_at: Optional[str] = None,
    expected_owner_pid: Optional[int] = None,
) -> bool:
    """Remove the marker (idempotent). Returns True iff a marker existed.

    With optional expectations, the marker is only removed when its
    ``requested_at`` / ``owner_pid`` match exactly; a mismatch (or a corrupt
    marker) leaves it untouched and returns False.  Without expectations the
    clear is unconditional and also cleans corrupt markers.
    """
    _validate_expected_fields(expected_requested_at, expected_owner_pid)
    conditional = (
        expected_requested_at is not None or expected_owner_pid is not None
    )
    try:
        path = drain_request_path(home=home)
        with _marker_lock(path.parent, create=False, required=False) as locked:
            present, body, error, _st = _read_marker_unlocked(path)
            if not present:
                return False
            if conditional:
                if not locked:
                    return False
                if not _marker_matches_expected(
                    body, error, expected_requested_at, expected_owner_pid
                ):
                    return False
            try:
                removed, error = _unlink_marker_path(path)
            except Exception as exc:  # pragma: no cover - defensive
                removed, error = False, str(exc)
            if error:
                logger.warning("drain-control: failed to remove %s: %s", path, error)
            return removed
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("drain-control: failed to clear drain marker: %s", exc)
        return False


def request_drain(
    *,
    principal: str = DEFAULT_PRINCIPAL,
    reason: str = "",
    home: Optional[Path] = None,
    max_age_seconds: Optional[float] = None,
    owner_pid: Optional[int] = None,
    owner_start_time: Optional[int] = None,
    only_if_inactive: bool = False,
) -> dict:
    """Write the marker and return the canonical begin-drain response.

    ``only_if_inactive=True`` performs the active check under the marker lock;
    an already-active drain is never overwritten or refreshed, and the
    existing marker's fields are returned with ``already_draining=True`` and
    ``not_modified=True``.
    """
    if not isinstance(only_if_inactive, bool):
        raise ValueError("only_if_inactive must be a boolean")
    owner_pid, owner_start_time = parse_drain_owner(owner_pid, owner_start_time)
    principal = parse_drain_principal(principal)
    reason = parse_drain_reason(reason)
    path = drain_request_path(home=home)
    with _marker_lock(path.parent, create=True, required=True):
        present, body, error, st = _read_marker_unlocked(path)
        was_active = False
        existing_state = None
        if present:
            existing_state = _state_for_marker(
                body if isinstance(body, dict) else {},
                path,
                max_age_seconds=max_age_seconds,
                stat_result=st,
                marker_error=error,
            )
            was_active = bool(existing_state["draining"])
        if only_if_inactive and was_active and existing_state is not None:
            state = existing_state
            return {
                "ok": True,
                "action": "drain",
                "requested_at": state.get("requested_at"),
                "expires_at": state.get("expires_at"),
                "principal": state.get("principal"),
                "reason": state.get("reason"),
                "draining": state["draining"],
                "drain_requested": state["drain_requested"],
                "already_draining": True,
                "not_modified": True,
                "owner_pid": state.get("owner_pid"),
                "owner_start_time": state.get("owner_start_time"),
                "owner_alive": state.get("owner_alive"),
                "owner_stale": state.get("owner_stale", False),
                "drain": state,
            }
        payload = _build_drain_payload(
            principal=principal,
            reason=reason,
            max_age_seconds=max_age_seconds,
            owner_pid=owner_pid,
            owner_start_time=owner_start_time,
        )
        _atomic_write_drain_marker(path, payload)
        present2, body2, error2, st2 = _read_marker_unlocked(path)
        if present2:
            state = _state_for_marker(
                body2 if isinstance(body2, dict) else {},
                path,
                max_age_seconds=max_age_seconds,
                stat_result=st2,
                marker_error=error2,
            )
        else:
            state = _empty_state(max_age_seconds=max_age_seconds)
    return {
        "ok": True,
        "action": "drain",
        "requested_at": payload["requested_at"],
        "expires_at": payload["expires_at"],
        "principal": payload["principal"],
        "reason": payload["reason"],
        "draining": state["draining"],
        "drain_requested": state["drain_requested"],
        "already_draining": was_active,
        "not_modified": False,
        "owner_pid": payload.get(OWNER_PID_FIELD),
        "owner_start_time": payload.get(OWNER_START_TIME_FIELD),
        "owner_alive": state.get("owner_alive"),
        "owner_stale": state.get("owner_stale", False),
        "drain": state,
    }


def cancel_drain(
    *,
    home: Optional[Path] = None,
    max_age_seconds: Optional[float] = None,
    expected_requested_at: Optional[str] = None,
    expected_owner_pid: Optional[int] = None,
) -> dict:
    """Remove the marker (idempotent) and return the canonical cancel response.

    With optional expectations the delete is compare-and-delete: a marker
    owned by another caller (mismatched ``requested_at`` / ``owner_pid``) is
    left in place and reported as ``superseded=True, removed=False, ok=True``.
    """
    _validate_expected_fields(expected_requested_at, expected_owner_pid)
    conditional = (
        expected_requested_at is not None or expected_owner_pid is not None
    )
    path = drain_request_path(home=home)
    removed = False
    superseded = False
    unlink_error: Optional[str] = None
    was_active = False
    with _marker_lock(path.parent, create=False, required=False) as locked:
        present, body, error, st = _read_marker_unlocked(path)
        if present:
            state_before = _state_for_marker(
                body if isinstance(body, dict) else {},
                path,
                max_age_seconds=max_age_seconds,
                stat_result=st,
                marker_error=error,
            )
            was_active = bool(state_before["draining"])
            if conditional:
                matched = bool(locked) and _marker_matches_expected(
                    body, error, expected_requested_at, expected_owner_pid
                )
                if not matched:
                    superseded = True
            if not conditional or not superseded:
                removed, unlink_error = _unlink_marker_path(path)
                if unlink_error:
                    logger.warning(
                        "drain-control: failed to remove %s: %s",
                        path,
                        unlink_error,
                    )
        present2, body2, error2, st2 = _read_marker_unlocked(path)
        if present2:
            state = _state_for_marker(
                body2 if isinstance(body2, dict) else {},
                path,
                max_age_seconds=max_age_seconds,
                stat_result=st2,
                marker_error=error2,
            )
        else:
            state = _empty_state(max_age_seconds=max_age_seconds)

    error_msg: Optional[str] = None
    if unlink_error is not None:
        ok = False
        error_msg = f"drain marker removal failed: {unlink_error}"
    elif conditional:
        if superseded:
            ok = True
        elif state["draining"]:
            ok = False
            error_msg = "failed to remove active drain marker"
        else:
            ok = True
    else:
        ok = not state["draining"]
        if not ok:
            error_msg = "failed to remove active drain marker"
    result = {
        "ok": ok,
        "action": "cancel",
        "was_draining": was_active,
        "marker_removed": removed,
        "removed": removed,
        "superseded": superseded,
        "draining": state["draining"],
        "drain_requested": state["drain_requested"],
        "drain": state,
    }
    if error_msg:
        result["error"] = error_msg
    return result


def parse_drain_principal(
    raw: Any, default: str = DEFAULT_PRINCIPAL
) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ValueError("principal must be a string")
    value = raw.strip()
    if not value or len(value) > MAX_PRINCIPAL_CHARS:
        raise ValueError(f"principal must be 1..{MAX_PRINCIPAL_CHARS} characters")
    if not value.isprintable():
        raise ValueError("principal must be a printable string")
    return value


def parse_drain_reason(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("reason must be a string")
    value = raw.strip()
    if len(value) > MAX_REASON_CHARS:
        raise ValueError(f"reason must be at most {MAX_REASON_CHARS} characters")
    if value and not value.isprintable():
        raise ValueError("reason must be a printable string")
    return value


class DrainControl:
    """Status/request/cancel facade shared by the control socket and supervisor.

    ``on_change(active)`` is called after a successful, state-changing marker
    write so an in-process runner can engage/release drain immediately instead
    of waiting for its watcher's next tick.  Runners should wire this to a
    reconciler that re-reads the marker under the runner drain lock so a
    delayed callback can never apply a stale snapshot.
    """

    def __init__(
        self,
        *,
        home: Optional[Path] = None,
        on_change: Optional[Callable[[bool], None]] = None,
        max_age_seconds: Optional[float] = None,
    ) -> None:
        self._home = home
        self._on_change = on_change
        self._max_age_seconds = max_age_seconds

    def status(self) -> dict:
        return drain_status(
            home=self._home, max_age_seconds=self._max_age_seconds
        )

    def request(
        self,
        *,
        principal: str = DEFAULT_PRINCIPAL,
        reason: str = "",
        owner_pid: Optional[int] = None,
        owner_start_time: Optional[int] = None,
        only_if_inactive: bool = False,
    ) -> dict:
        result = request_drain(
            principal=principal,
            reason=reason,
            home=self._home,
            max_age_seconds=self._max_age_seconds,
            owner_pid=owner_pid,
            owner_start_time=owner_start_time,
            only_if_inactive=only_if_inactive,
        )
        if result.get("ok") and result.get("draining"):
            self._notify(True)
        return result

    def cancel(
        self,
        *,
        principal: str = DEFAULT_PRINCIPAL,
        expected_requested_at: Optional[str] = None,
        expected_owner_pid: Optional[int] = None,
    ) -> dict:
        result = cancel_drain(
            home=self._home,
            max_age_seconds=self._max_age_seconds,
            expected_requested_at=expected_requested_at,
            expected_owner_pid=expected_owner_pid,
        )
        if result.get("ok") and not result.get("drain_requested"):
            self._notify(False)
        return result

    def _notify(self, active: bool) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(bool(active))
        except Exception as exc:
            logger.debug("drain-control on_change callback failed: %s", exc)
