"""Deterministic late-only slot spreading for cron jobs with ``jitter_seconds``.

Jobs on one cron slot all become due in the same tick. Instead of sleeping
after a claim (which still starts every run in that tick), the due scan holds
an opted-in job until its fixed offset passes. The offset is derived from a
profile-local salt, the job id and the nominal slot, so it is:

* late-only (never starts before the nominal slot),
* stable across restarts and repeated scans,
* tied to the nominal slot (one fire per slot, same identity),
* bounded below both the slot's catch-up window and the deterministic gap to
  the next occurrence, so a spread run is never booked as missed and a delayed
  slot never swallows the next one.

The gap is computed with croniter anchored at the slot itself (in the
configured timezone), not sampled from ``now``. That keeps the bound
deterministic for a slot and correct for irregular expressions such as
``*/10 9-10 * * *`` whose 10:50 slot is followed by ~22h rather than 10
minutes. Short-period schedules whose interval leaves no room -- notably
``* * * * *`` where interval == 60s -- get ``bound == 0`` and no delay at all.

Only cron-expression schedules are spread. One-shot reminders and ``every``
intervals run exactly, manual runs never wait, and ``catch_up=True``
(external-trigger provider) fires are exact.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# The gateway ticker fires up to one tick (60s) after a slot; a spread never
# reaches into the catch-up window and never starts so late that the next
# occurrence is already due (which would let advance_next_run skip it).
_SPREAD_TICK_SLACK_SECONDS = 60
_SPREAD_SAFETY_MARGIN_SECONDS = 1
_MIN_GRACE_SECONDS = 120
_MAX_GRACE_SECONDS = 7200
_SALT_FILENAME = "spread_salt"
_SALT_MAX_LENGTH = 256
# Serializes first creation / self-heal between threads in one process. Cross-
# process creation is protected by the atomic link/replace below.
_SALT_CREATE_LOCK = threading.Lock()


def _cron_dir() -> Path:
    """Resolve the active cron store directory at call time (profile/test aware)."""
    from cron.jobs import CRON_DIR

    return Path(CRON_DIR)


def _read_valid_salt(path: Path) -> Optional[str]:
    """Return a usable single-token salt from *path*, or None if missing/invalid."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("Could not read cron spread salt %s: %s", path, exc)
        return None
    salt = raw.strip()
    if not salt or len(salt) > _SALT_MAX_LENGTH:
        return None
    if any(ch.isspace() or not ch.isprintable() for ch in salt):
        return None
    return salt


def _fsync_directory(directory: Path) -> None:
    """Best-effort fsync of *directory* after a link/replace (POSIX durability)."""
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _create_salt_atomically(path: Path) -> str:
    """Publish a new salt atomically, never exposing an empty/partial file.

    The temp file is written, fsynced and closed before it becomes visible at
    *path*. First creation uses a hard link (atomic no-overwrite create, so a
    racing process's salt wins cleanly); an existing empty/corrupt legacy salt
    is atomically replaced and self-healed. Falls back to ``os.replace`` on
    filesystems without hard-link support.
    """
    salt = secrets.token_hex(16)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(salt)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        try:
            os.link(tmp_path, path)
        except FileExistsError:
            existing = _read_valid_salt(path)
            if existing is not None:
                return existing
            # Legacy empty/corrupt salt (e.g. a crash between the old O_EXCL
            # create and write): replace it atomically with the complete salt.
            os.replace(tmp_path, path)
        except OSError as exc:
            # Filesystems without hard-link support: fall back to atomic
            # replace unless a valid salt appeared in the meantime.
            existing = _read_valid_salt(path)
            if existing is not None:
                return existing
            logger.debug(
                "Could not hard-link cron spread salt %s (%s); replacing atomically",
                path,
                exc,
            )
            os.replace(tmp_path, path)
        else:
            _fsync_directory(path.parent)
            return salt
        _fsync_directory(path.parent)
        return _read_valid_salt(path) or salt
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


def _spread_salt() -> str:
    """Profile-local random salt, created once and kept, so offsets survive restarts
    but differ between installs that share job ids.

    Published atomically (temp file + fsync + link/replace) so concurrent
    readers never observe an empty or partial salt; an empty/corrupt legacy
    file self-heals on next use. Empty string only when the store cannot hold
    it (offsets then key on job and slot only, still stable).
    """
    path = _cron_dir() / _SALT_FILENAME
    existing = _read_valid_salt(path)
    if existing is not None:
        return existing
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.debug("Could not create cron spread salt dir %s: %s", path.parent, exc)
        return ""
    with _SALT_CREATE_LOCK:
        existing = _read_valid_salt(path)
        if existing is not None:
            return existing
        try:
            return _create_salt_atomically(path)
        except OSError as exc:
            logger.debug("Could not create cron spread salt %s: %s", path, exc)
            return ""


def _canonical_instant(instant: Any) -> Optional[str]:
    """Canonical UTC ISO form of a scheduled instant, for stable hashing."""
    if instant is None:
        return None
    if isinstance(instant, datetime):
        dt = instant
    else:
        try:
            dt = datetime.fromisoformat(str(instant).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    try:
        from cron.jobs import _ensure_aware

        dt = _ensure_aware(dt)
    except Exception:
        if dt.tzinfo is None:
            return None
    return dt.astimezone(timezone.utc).isoformat()


def _grace_seconds_for_interval(interval_seconds: int) -> int:
    """Half-period catch-up grace clamped to the same 120s..2h window as jobs."""
    return max(_MIN_GRACE_SECONDS, min(interval_seconds // 2, _MAX_GRACE_SECONDS))


def _slot_interval_seconds(schedule: dict, slot_iso: str) -> int:
    """Seconds from *slot_iso* to the next occurrence of the cron expression.

    Anchored at the slot itself so the bound is deterministic for that slot,
    independent of when the due scan runs, and correct for irregular
    expressions. Returns 0 when croniter is unavailable or evaluation fails;
    callers then treat the slot as having no safe spread (offset 0).
    """
    if not isinstance(schedule, dict):
        return 0
    try:
        from cron.jobs import HAS_CRONITER

        if not HAS_CRONITER:
            return 0
        from croniter import croniter

        expr = schedule.get("expr")
        if not expr:
            return 0
        slot_dt = datetime.fromisoformat(slot_iso.replace("Z", "+00:00"))
        if slot_dt.tzinfo is None:
            slot_dt = slot_dt.replace(tzinfo=timezone.utc)
        # Cron expressions are evaluated in the configured timezone; the
        # instant stays absolute, so DST gaps count as their real seconds.
        try:
            from intellect_time import get_timezone

            tz = get_timezone()
            if tz is not None:
                slot_dt = slot_dt.astimezone(tz)
        except Exception:
            pass
        nxt = croniter(expr, slot_dt).get_next(datetime)
        interval = int((nxt - slot_dt).total_seconds())
    except Exception as exc:
        logger.debug("Could not compute cron slot interval for %s: %s", schedule, exc)
        return 0
    return interval if interval > 0 else 0


def spread_slot_grace_seconds(schedule: dict, instant: Any) -> int:
    """Catch-up grace derived from this slot's deterministic cron interval.

    Uses the same half-period clamp as ``cron.jobs._compute_grace_seconds``
    (120s..2h) but anchors the period at the slot instead of sampling from
    ``now``, so irregular schedules cannot fast-forward a legitimately spread
    slot as "missed". Returns 0 when the interval cannot be determined.
    """
    if not isinstance(schedule, dict) or schedule.get("kind") != "cron":
        return 0
    slot_iso = _canonical_instant(instant)
    if slot_iso is None:
        return 0
    interval = _slot_interval_seconds(schedule, slot_iso)
    if interval <= 0:
        return 0
    return _grace_seconds_for_interval(interval)


def spread_offset_seconds(job: dict, instant: Any) -> int:
    """Fixed late-only start offset for one cron slot of an opted-in job.

    Deterministic in (profile-local salt, job id, nominal slot), so a restart,
    a second scan or a restored pending slot all wait the same amount and the
    slot keeps its nominal identity. The offset is bounded by the smallest of:

    * ``jitter_seconds``,
    * the slot's catch-up grace (from its deterministic interval) minus one
      tick, so the spread start is never booked as missed,
    * the interval to the next occurrence minus one tick and a 1s safety
      margin, so ``advance_next_run`` can never skip over the next slot.

    When no positive bound remains (notably ``* * * * *``, interval 60s), the
    offset is 0 and the slot starts immediately. Also zero for one-shots,
    interval jobs (their next slot follows the run), manual fires, and jobs
    without ``jitter_seconds``.
    """
    raw_jitter = job.get("jitter_seconds")
    if not raw_jitter:
        return 0
    try:
        max_jitter = int(raw_jitter)
    except (TypeError, ValueError):
        return 0
    if max_jitter <= 0:
        return 0

    schedule = job.get("schedule") or {}
    if not isinstance(schedule, dict) or schedule.get("kind") != "cron":
        return 0
    # A manual trigger replaces next_run_at with "now" and stamps the same value
    # in manual_run_at. Such fires start immediately.
    if job.get("manual_run_at") and job.get("manual_run_at") == job.get("next_run_at"):
        return 0

    slot = _canonical_instant(instant)
    if slot is None:
        return 0

    interval = _slot_interval_seconds(schedule, slot)
    if interval <= 0:
        return 0
    grace = _grace_seconds_for_interval(interval)
    bound = min(
        max_jitter,
        max(0, grace - _SPREAD_TICK_SLACK_SECONDS),
        max(
            0,
            interval - _SPREAD_TICK_SLACK_SECONDS - _SPREAD_SAFETY_MARGIN_SECONDS,
        ),
    )

    try:
        # Touch the profile salt even when this schedule leaves no safe spread
        # (bound == 0), matching the long-standing side effect that an opted-in
        # jitter job initializes the profile-local salt once.
        salt = _spread_salt()
        if bound <= 0:
            return 0
        job_id = str(job.get("id") or "")
        key = f"{salt}|{job_id}|{slot}".encode("utf-8")
        digest = hashlib.sha256(key).digest()
        return int.from_bytes(digest[:8], "big") % (bound + 1)
    except Exception as exc:  # defensive: spread must never break the due scan
        logger.debug("Could not compute cron spread offset for %s: %s", job.get("id"), exc)
        return 0


def spread_holds(job: dict, due_at: Any, now: datetime, *, catch_up: bool = False) -> bool:
    """Whether an opted-in job's due slot is still inside its spread offset.

    Stamps the offset (and nominal slot identity) on the due-job copy so the
    scheduler can log the late start. ``catch_up=True`` (external trigger)
    never holds: those fires are exact.
    """
    if not job.get("jitter_seconds"):
        return False

    job["_scheduled_instant"] = job.get("next_run_at") or (
        due_at.isoformat() if isinstance(due_at, datetime) else str(due_at)
    )
    if catch_up:
        job["_spread_seconds"] = 0
        return False

    offset = spread_offset_seconds(job, job.get("next_run_at") or due_at)
    job["_spread_seconds"] = offset
    if offset <= 0:
        return False

    if isinstance(due_at, str):
        try:
            due_at_dt = datetime.fromisoformat(due_at.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return False
        if due_at_dt.tzinfo is None:
            return False
        due_at = due_at_dt
    try:
        elapsed = (now - due_at).total_seconds()
    except TypeError:
        return False
    return elapsed < offset
