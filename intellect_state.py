#!/usr/bin/env python3
"""
SQLite State Store for Intellect Agent.

Provides persistent session storage with FTS5 full-text search, replacing
the per-session JSONL file approach. Stores session metadata, full message
history, and model configuration for CLI and gateway sessions.

Key design decisions:
- WAL mode for concurrent readers + one writer (gateway multi-platform)
- FTS5 virtual table for fast text search across all session messages
- Compression-triggered session splitting via parent_session_id chains
- Batch runner and RL trajectories are NOT stored here (separate systems)
- Session source tagging ('cli', 'telegram', 'discord', etc.) for filtering
"""

import base64
import binascii
import hashlib
import json
import logging
import math
import random
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from agent.memory_manager import sanitize_context
from intellect_constants import get_intellect_home
from intellect_rust import rust_contains_cjk as _rust_contains_cjk
from intellect_rust import rust_count_cjk as _rust_count_cjk
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_DB_PATH = get_intellect_home() / "state.db"

SCHEMA_VERSION = 27

# One-time R-04 marker: records that legacy ``tool_attempts`` rows (finished
# before ``result_committed_at`` existed) were backfilled as result-committed.
_TOOL_ATTEMPTS_BACKFILL_META_KEY = "tool_attempts_result_committed_backfill_v1"

# ---------------------------------------------------------------------------
# WAL-compatibility fallback
# ---------------------------------------------------------------------------
# SQLite's WAL mode requires shared-memory (mmap) coordination and fcntl
# byte-range locks that don't reliably work on network filesystems (NFS,
# SMB/CIFS, some FUSE mounts, WSL1).  Upstream documents this explicitly:
# https://www.sqlite.org/wal.html#sometimes_queries_return_sqlite_busy_in_wal_mode
#
# On those filesystems ``PRAGMA journal_mode=WAL`` raises
# ``sqlite3.OperationalError: locking protocol`` (SQLITE_PROTOCOL).  If we
# propagate that, every feature backed by state.db / kanban.db breaks
# silently — /resume, /title, /history, /branch, kanban dispatcher, etc.
#
# Instead, fall back to ``journal_mode=DELETE`` (the pre-WAL default) which
# works on NFS.  Concurrency drops — concurrent readers are blocked during
# a write — but the feature works.
_WAL_INCOMPAT_MARKERS = (
    "locking protocol",       # SQLITE_PROTOCOL on NFS/SMB
    "not authorized",         # Some FUSE mounts block WAL pragma outright
)

# Last SessionDB() init error, per-process.  Surfaced in /resume and
# related slash-command error strings so users know WHY the DB is
# unavailable instead of getting a bare "Session database not available."
# Only SessionDB.__init__ writes to this; kanban_db.connect() failures
# do not update it (by design — kanban failures are reported via their
# own caller's error handling, not via /resume-style slash commands).
_last_init_error: Optional[str] = None
_last_init_error_lock = threading.Lock()

# Paths for which we've already logged a WAL-fallback WARNING.  Without
# this, kanban_db.connect() (called on every kanban operation — see
# intellect_cli/kanban_db.py for ~30 call sites) would re-log the same
# filesystem-incompat warning on every connection, filling errors.log.
_wal_fallback_warned_paths: set[str] = set()
_wal_fallback_warned_lock = threading.Lock()

from state.schema import (  # noqa: E402
    _FTS_TABLES,
    _FTS_TRIGGERS,
    _ALLOWED_FTS_TRIGGERS,
    validate_fts_identifier as _validate_fts_identifier,
)


def allow_explicit_session_db_path() -> bool:
    """Return True when ``SessionDB(db_path=…)`` overrides are permitted.

    Tests and one-off migrate tooling may set ``INTELLECT_ALLOW_SQLITE_DB_PATH=1``.
    """
    import os
    import sys

    if os.environ.get("INTELLECT_ALLOW_SQLITE_DB_PATH", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return True
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return False


def _set_last_init_error(msg: Optional[str]) -> None:
    """Record (or clear) the most recent state.db init failure.

    Thread-safe via _last_init_error_lock.  Callers pass a message to
    record a failure or None to clear.  SessionDB.__init__ only calls
    this to SET on failure — it deliberately does NOT clear on success,
    because in a multi-threaded caller (e.g. gateway / web_server per-
    request SessionDB() instantiation), a concurrent successful open
    racing past a different thread's failure would erase the cause
    string that thread's /resume handler is about to format.  Explicit
    clears (e.g. test fixtures) are still supported by passing None.
    """
    global _last_init_error
    with _last_init_error_lock:
        _last_init_error = msg


def get_last_init_error() -> Optional[str]:
    """Return the most recent state.db init failure, if any.

    Slash-command handlers (``/resume``, ``/title``, ``/history``, ``/branch``)
    call this to surface the underlying cause in their error messages when
    ``_session_db is None``.  Returns ``None`` if SessionDB initialized
    successfully (or hasn't been attempted).
    """
    return _last_init_error


def format_session_db_unavailable(prefix: str = "Session database not available") -> str:
    """Format a user-facing 'session DB unavailable' message with cause.

    When ``SessionDB()`` init fails, callers set ``_session_db = None`` and
    several slash commands (/resume, /title, /history, /branch) previously
    responded with a bare ``"Session database not available."`` — no
    indication of WHY.  This helper includes the captured cause (typically
    ``"locking protocol"`` from NFS/SMB) and points users at the known
    culprit so they can fix it themselves.

    Example output:
        Session database not available: locking protocol (state.db may be
        on NFS/SMB — see https://www.sqlite.org/wal.html).
    """
    cause = get_last_init_error()
    if not cause:
        return f"{prefix}."
    hint = ""
    if any(marker in cause.lower() for marker in _WAL_INCOMPAT_MARKERS):
        hint = " (state.db may be on NFS/SMB/FUSE — see https://www.sqlite.org/wal.html)"
    return f"{prefix}: {cause}{hint}."


def _on_disk_journal_mode(conn: sqlite3.Connection) -> Optional[str]:
    """Read the journal mode from the SQLite DB header on disk.

    Returns the mode string (e.g. ``"wal"``, ``"delete"``), or ``None``
    if the value cannot be determined (new DB, or PRAGMA read failed).
    """
    try:
        row = conn.execute("PRAGMA journal_mode").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    mode = row[0]
    if isinstance(mode, bytes):  # defensive: sqlite3 occasionally returns bytes
        try:
            mode = mode.decode("ascii")
        except UnicodeDecodeError:
            return None
    return str(mode).strip().lower() if mode is not None else None


def apply_wal_with_fallback(
    conn: sqlite3.Connection,
    *,
    db_label: str = "state.db",
) -> str:
    """Set ``journal_mode=WAL`` on ``conn``, falling back to DELETE on failure.

    Returns the journal mode actually set (``"wal"`` or ``"delete"``).

    On WAL-incompatible filesystems (NFS, SMB, some FUSE), SQLite raises
    ``OperationalError("locking protocol")`` when setting WAL.  We fall
    back to DELETE mode — the pre-WAL default, which works on NFS — and
    log one WARNING explaining why.

    The WARNING is deduplicated per ``db_label``: repeated connections
    to the same underlying DB (e.g. kanban_db.connect() which is called
    on every kanban operation) log once per process, not once per call.
    Different db_labels log independently, so state.db and kanban.db
    each get one warning on the same NFS mount.

    Shared by :class:`SessionDB` and ``intellect_cli.kanban_db.connect`` so
    both databases get identical fallback behavior.

    Never downgrades to DELETE if the on-disk DB header reports WAL — see _on_disk_journal_mode.
    """
    # Read-only probe — no flock, no checkpoint, no WAL/SHM unlink.
    # Skipping the set-pragma prevents WAL-init from unlinking files other connections hold open.
    try:
        current_mode = conn.execute("PRAGMA journal_mode").fetchone()
        if current_mode and current_mode[0] == "wal":
            return "wal"
    except sqlite3.DatabaseError:
        # Best-effort probe — a transient "file is not a database" (e.g. a
        # WAL/connection race during reopen) must not mask the set-pragma path.
        pass

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        return "wal"
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if not any(marker in msg for marker in _WAL_INCOMPAT_MARKERS):
            # Unrelated OperationalError — don't silently swallow.
            raise
        # Don't downgrade if another process already set WAL on disk.
        existing = _on_disk_journal_mode(conn)
        if existing == "wal":
            raise
        _log_wal_fallback_once(db_label, exc)
        conn.execute("PRAGMA journal_mode=DELETE")
        return "delete"


def _log_wal_fallback_once(db_label: str, exc: Exception) -> None:
    """Log a single WARNING per (process, db_label) about WAL fallback.

    Without this dedup, NFS users running kanban (which opens a fresh
    connection on every operation — see intellect_cli/kanban_db.py) would
    fill errors.log with hundreds of identical warnings per hour.
    """
    with _wal_fallback_warned_lock:
        if db_label in _wal_fallback_warned_paths:
            return
        _wal_fallback_warned_paths.add(db_label)
    logger.warning(
        "%s: WAL journal_mode unsupported on this filesystem (%s) — "
        "falling back to journal_mode=DELETE (slower rollback-journal "
        "mode; reduces concurrency but works on NFS/SMB/FUSE). See "
        "https://www.sqlite.org/wal.html for details. This warning "
        "fires once per process per database.",
        db_label,
        exc,
    )

from state.schema import SCHEMA_SQL, FTS_SQL, FTS_TRIGRAM_SQL  # noqa: E402
from state.fts import (  # noqa: E402
    drop_fts_triggers,
    fts_trigger_count,
    is_fts5_unavailable_error,
    rebuild_fts_indexes,
)
from state.compression import get_compression_tip as _get_tip  # noqa: E402

# =========================================================================
# SessionDB


def _seed_oauth_providers(cursor) -> None:
    """Seed built-in OAuth providers from ``agent/oauth/catalog/builtin_providers.json``."""
    from agent.oauth.builtin_catalog import seed_builtin_oauth_providers

    seed_builtin_oauth_providers(cursor)



# Deprecated: merged into FTS_SQL above. Kept as empty string so
# existing references (FTS_TRIGRAM_SQL) don't break at import time.


# Feature flag: routes all SessionDB reads AND writes through the Rust
# backend (rusqlite) instead of Python sqlite3.
#
# 1 = Rust rusqlite for both reads and writes — default since e2c26bf
#     (2026-06-20), flipped once Rust 156/156, SessionDB 31/31 and CRUD
#     12/12 passed.
# 0 = Python sqlite3 for both reads and writes — still supported.
#
# STATUS (E6 verdict, 2026-10-05): documented-keep as a debug/emergency
# lever. Removal is NOT trivial: the Python connections remain load-bearing
# even at 1 — the G-14 per-thread read pool (_get_read_conn) and the
# backward-compat execute() run on Python sqlite3, and WAL read-consistency
# coupling is documented in docs/plans/2026-08-30-agent-core-hermes-gap-analysis.md
# (§"非低改动"). Unifying them onto Rust connections is future work, not a
# flag flip.
SESSIONDB_USE_RUST_RW = 1


# ── Opaque pagination cursors (R-07) ──────────────────────────────────────
#
# Cursors are base64url-encoded JSON envelopes.  They are opaque to clients;
# decoding validates the version, kind, and field types strictly so a
# corrupted or cross-endpoint cursor is rejected instead of silently
# restarting from the beginning.

STATE_CURSOR_VERSION = 1
MESSAGES_CURSOR_KIND = "messages"
SESSIONS_CURSOR_KIND = "sessions"

MESSAGE_DEFAULT_PAGE_LIMIT = 50
MESSAGE_MAX_PAGE_LIMIT = 500
# SQLite INTEGER values are signed 64-bit; message ids/after_id cursors are
# bounded to the same range so out-of-range forged cursors fail validation
# instead of overflowing at bind time.
MESSAGE_MAX_AFTER_ID = (1 << 63) - 1


def _cursor_b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _cursor_b64decode(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise ValueError("cursor must be a non-empty string")
    if len(text) > 4096:
        raise ValueError("cursor is too long")
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.b64decode(
            padded.encode("ascii"), altchars=b"-_", validate=True
        )
    except (binascii.Error, UnicodeEncodeError, TypeError, ValueError) as exc:
        raise ValueError("cursor is not valid base64") from exc


def encode_state_cursor(kind: str, payload: Dict[str, Any]) -> str:
    """Encode an opaque, versioned cursor envelope for *kind*."""
    body: Dict[str, Any] = {"v": STATE_CURSOR_VERSION, "k": kind}
    body.update(payload)
    raw = json.dumps(
        body, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("utf-8")
    return _cursor_b64encode(raw)


def decode_state_cursor(cursor: str, kind: str) -> Dict[str, Any]:
    """Decode and validate a cursor envelope; raises ValueError when invalid."""
    raw = _cursor_b64decode(cursor)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("cursor payload is not valid JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("cursor payload must be an object")
    if body.get("v") != STATE_CURSOR_VERSION:
        raise ValueError("unsupported cursor version")
    if body.get("k") != kind:
        raise ValueError(f"cursor is not a {kind} cursor")
    return body


def _cursor_float(payload: Dict[str, Any], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"cursor is missing a valid {key}")
    try:
        value = float(value)
    except (OverflowError, ValueError, TypeError) as exc:
        raise ValueError(f"cursor {key} is out of range") from exc
    if not math.isfinite(value):
        raise ValueError(f"cursor {key} must be finite")
    return value


def encode_message_cursor(after_id: int, *, session_id: Optional[str] = None) -> str:
    """Encode a message-list cursor pointing just past *after_id*.

    When *session_id* is provided the cursor is bound to that session: replaying
    it against a different session raises ``ValueError``.  Omitting it keeps
    the legacy unbound cursor form.
    """
    payload: Dict[str, Any] = {"after_id": int(after_id)}
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session_id must be a non-empty string")
        payload["session_id"] = session_id
    return encode_state_cursor(MESSAGES_CURSOR_KIND, payload)


def decode_message_cursor(
    cursor: str, *, expected_session_id: Optional[str] = None
) -> int:
    """Decode a message-list cursor into its ``after_id`` integer.

    ``after_id`` must be a non-negative SQLite 64-bit integer.  When
    *expected_session_id* is provided, the cursor must carry a matching
    ``session_id`` binding; an unbound (legacy) or foreign cursor raises
    ``ValueError``.  Without an expectation, legacy unbound cursors remain
    accepted for direct callers.
    """
    body = decode_state_cursor(cursor, MESSAGES_CURSOR_KIND)
    after_id = body.get("after_id")
    if (
        isinstance(after_id, bool)
        or not isinstance(after_id, int)
        or after_id < 0
        or after_id > MESSAGE_MAX_AFTER_ID
    ):
        raise ValueError("message cursor has an invalid after_id")
    if expected_session_id is not None:
        bound_session_id = body.get("session_id")
        if not isinstance(bound_session_id, str) or not bound_session_id:
            raise ValueError("message cursor is not bound to a session")
        if bound_session_id != expected_session_id:
            raise ValueError("message cursor belongs to a different session")
    return after_id


def encode_session_cursor(
    *,
    last_active: Optional[float],
    started_at: float,
    session_id: str,
    order_by_last_active: bool,
    scope: Optional[str] = None,
) -> str:
    """Encode a session-list keyset cursor for the SQL ordering key.

    When *scope* is provided the cursor is bound to the filter/sort scope that
    produced it; :func:`decode_session_cursor` rejects it under any other
    scope.  Omitting it keeps the legacy unbound cursor form.
    """
    payload: Dict[str, Any] = {
        "mode": "last_active" if order_by_last_active else "started_at",
        "started_at": float(started_at),
        "id": str(session_id),
    }
    if order_by_last_active:
        payload["last_active"] = float(last_active if last_active is not None else started_at)
    if scope is not None:
        if not isinstance(scope, str) or not scope:
            raise ValueError("scope must be a non-empty string")
        payload["scope"] = scope
    return encode_state_cursor(SESSIONS_CURSOR_KIND, payload)


def decode_session_cursor(
    cursor: str,
    *,
    order_by_last_active: bool,
    expected_scope: Optional[str] = None,
) -> Dict[str, Any]:
    """Decode a session-list keyset cursor, validating ordering mode and scope.

    When *expected_scope* is provided, the cursor must carry a matching
    ``scope`` binding; an unbound (legacy) or foreign cursor raises
    ``ValueError``.  Without an expectation, legacy unbound cursors remain
    accepted for direct callers.
    """
    body = decode_state_cursor(cursor, SESSIONS_CURSOR_KIND)
    expected_mode = "last_active" if order_by_last_active else "started_at"
    if body.get("mode") != expected_mode:
        raise ValueError("session cursor ordering mode does not match request")
    if expected_scope is not None:
        bound_scope = body.get("scope")
        if not isinstance(bound_scope, str) or not bound_scope:
            raise ValueError("session cursor is not bound to a filter scope")
        if bound_scope != expected_scope:
            raise ValueError("session cursor filter scope does not match request")
    session_id = body.get("id")
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session cursor has an invalid id")
    result: Dict[str, Any] = {
        "mode": expected_mode,
        "started_at": _cursor_float(body, "started_at"),
        "id": session_id,
    }
    if order_by_last_active:
        result["last_active"] = _cursor_float(body, "last_active")
    if expected_scope is not None:
        result["scope"] = expected_scope
    return result


def _sessions_scope_fingerprint(
    *,
    source: Optional[str],
    exclude_sources: Optional[List[str]],
    include_children: bool,
    project_compression_tips: bool,
    order_by_last_active: bool,
    member_id: Optional[str],
) -> str:
    """Return a stable fingerprint of the filters/sort used for a session page.

    Two requests produce the same fingerprint when their filters are
    semantically identical: ``exclude_sources`` order/duplicates are
    normalized, and ``None``/empty values collapse to the same representation.
    """
    normalized_exclude: List[str] = []
    if exclude_sources:
        normalized_exclude = sorted({str(s) for s in exclude_sources})
    canonical = json.dumps(
        {
            "source": "" if source is None else str(source),
            "exclude_sources": normalized_exclude,
            "include_children": bool(include_children),
            "project_compression_tips": bool(project_compression_tips),
            "order_by_last_active": bool(order_by_last_active),
            "member_id": "" if member_id is None else str(member_id),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


class SessionDB:
    """
    SQLite-backed session storage with FTS5 search.

    Thread-safe for the common gateway pattern (multiple reader threads,
    single writer via WAL mode). Each method opens its own cursor.
    """

    # ── Write-contention tuning ──
    # With multiple intellect processes (gateway + CLI sessions + worktree agents)
    # all sharing one state.db, WAL write-lock contention causes visible TUI
    # freezes.  SQLite's built-in busy handler uses a deterministic sleep
    # schedule that causes convoy effects under high concurrency.
    #
    # Instead, we keep the SQLite timeout short (1s) and handle retries at the
    # application level with random jitter, which naturally staggers competing
    # writers and avoids the convoy.
    _WRITE_MAX_RETRIES = 15
    _WRITE_RETRY_MIN_S = 0.020   # 20ms
    _WRITE_RETRY_MAX_S = 0.150   # 150ms
    # Attempt a PASSIVE WAL checkpoint every N successful writes.
    _CHECKPOINT_EVERY_N_WRITES = 50
    # Transient-open retry.  A single state.db open can fail transiently (WAL
    # mid-checkpoint, a sibling process holding the lock during a boot race, a
    # flaky mount) — that should not take the whole gateway down on one
    # attempt.  Bounded + jittered like the write path so a genuinely-broken DB
    # still fails fast instead of hanging the boot.
    _INIT_MAX_RETRIES = 3
    _INIT_RETRY_MIN_S = 0.020   # 20ms
    _INIT_RETRY_MAX_S = 0.150   # 150ms

    def __init__(self, db_path: Path = None):
        self.db_path = db_path or (get_intellect_home() / "state.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._write_count = 0
        self._fts_enabled = False
        self._fts_unavailable_warned = False
        self._storage_backend = None
        self._conn = None

        for attempt in range(self._INIT_MAX_RETRIES):
            try:
                self._open()
                return
            except Exception as exc:
                # Close a partially-initialized backend to avoid leaking WAL
                # file handles when init fails after the backend was created.
                if self._storage_backend is not None:
                    try:
                        self._storage_backend.close()
                    except Exception:
                        pass  # intentionally silent — cleanup/teardown path
                    self._storage_backend = None
                self._conn = None

                if attempt >= self._INIT_MAX_RETRIES - 1:
                    # Exhausted retries.  Capture the cause so /resume and
                    # friends can surface WHY the session DB is unavailable
                    # instead of a bare "Session database not available."
                    # Callers that catch this exception keep their existing
                    # ``self._session_db = None`` degradation path.
                    #
                    # Note: we deliberately do NOT clear _last_init_error on
                    # the success path (the ``return`` above).  In
                    # multi-threaded callers (gateway, web_server per-request
                    # SessionDB()), a concurrent successful open racing past
                    # this failure would erase the cause that another thread's
                    # /resume is about to format.  Tests that need to reset the
                    # state can call
                    # ``intellect_state._set_last_init_error(None)`` explicitly.
                    _set_last_init_error(f"{type(exc).__name__}: {exc}")
                    raise

                # Transient open failure — jittered backoff then retry,
                # mirroring the write-path convoy-avoidance rationale above.
                time.sleep(
                    random.uniform(
                        self._INIT_RETRY_MIN_S, self._INIT_RETRY_MAX_S
                    )
                )

    def _open(self) -> None:
        """Open the storage backend and initialize schema (one attempt)."""
        from agent.storage.sqlite_backend import create_backend

        self._storage_backend = create_backend(self.db_path)
        self._storage_backend.initialize()
        self._conn = self._storage_backend.connection
        self._lock = getattr(
            self._storage_backend, "_lock", threading.Lock()
        )
        self._init_schema()

    @property
    def _query_conn(self):
        """Read connection for SELECT-heavy paths."""
        return self._conn

    # ── FTS5 helpers ──

    @staticmethod
    def _is_fts5_unavailable_error(exc: sqlite3.OperationalError) -> bool:
        return is_fts5_unavailable_error(exc)

    def _warn_fts5_unavailable(self, exc: sqlite3.OperationalError) -> None:
        self._fts_enabled = False
        if self._fts_unavailable_warned:
            return
        self._fts_unavailable_warned = True
        logger.warning(
            "SQLite FTS5 unavailable for %s; full-text session search "
            "disabled. This usually means Intellect is running on an "
            "unsupported install (e.g. a pip-installed or pip-managed "
            "Python whose bundled SQLite lacks FTS5) rather than a "
            "mainline install. Some features may be missing or behave "
            "differently. Install the supported way: "
            "https://www.intellect-agent.ai (underlying error: %s)",
            self.db_path,
            exc,
        )

    # Process-level FTS5 support cache (probing creates+drops a temp table).
    _fts5_support_cached: bool | None = None

    @classmethod
    def reset_process_caches(cls) -> None:
        """Clear process-level caches (tests, env-switching fixtures)."""
        cls._fts5_support_cached = None
        cls._schema_columns_cache = None

    def _sqlite_supports_fts5(self, cursor: sqlite3.Cursor) -> bool:
        if SessionDB._fts5_support_cached is not None:
            return SessionDB._fts5_support_cached
        try:
            cursor.execute("CREATE VIRTUAL TABLE temp._intellect_fts5_probe USING fts5(x)")
            cursor.execute("DROP TABLE temp._intellect_fts5_probe")
            SessionDB._fts5_support_cached = True
            return True
        except sqlite3.OperationalError as exc:
            if not self._is_fts5_unavailable_error(exc):
                raise
            self._warn_fts5_unavailable(exc)
            SessionDB._fts5_support_cached = False
            return False

    def _rust_backend(self):
        """Return the Rust SQLiteBackend if available, else None."""
        sb = self._storage_backend
        if sb is not None:
            return getattr(sb, '_backend', None)
        return None

    def _drop_fts_triggers(self, cursor: sqlite3.Cursor) -> None:
        drop_fts_triggers(cursor, backend=self._rust_backend())

    def _fts_trigger_count(self, cursor: sqlite3.Cursor) -> int:
        return fts_trigger_count(cursor, backend=self._rust_backend())

    def _rebuild_fts_indexes(self, cursor: sqlite3.Cursor) -> None:
        rebuild_fts_indexes(cursor, backend=self._rust_backend())

    def _fts_table_probe(self, cursor: sqlite3.Cursor, table_name: str) -> Optional[bool]:
        try:
            _validate_fts_identifier(table_name, _FTS_TABLES)
            cursor.execute(f"SELECT * FROM {table_name} LIMIT 0")
            return True
        except sqlite3.OperationalError as exc:
            if self._is_fts5_unavailable_error(exc):
                self._warn_fts5_unavailable(exc)
                return None
            if "no such table" in str(exc).lower():
                return False
            raise

    def _ensure_fts_schema(
        self,
        cursor: sqlite3.Cursor,
        table_name: str,
        ddl: str,
    ) -> bool:
        status = self._fts_table_probe(cursor, table_name)
        if status is None:
            return False
        try:
            cursor.executescript(ddl)
            return True
        except sqlite3.OperationalError as exc:
            if not self._is_fts5_unavailable_error(exc):
                raise
            self._warn_fts5_unavailable(exc)
            return False

    # ── Core write helper ──

    def _execute_write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Execute a write transaction with BEGIN IMMEDIATE and jitter retry."""
        if self._storage_backend is not None:
            return self._storage_backend.execute_write(fn)
        raise RuntimeError("SessionDB storage backend is not initialized")

    def _execute_read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run a read on the backend's per-thread read-only connection (G-14).

        Falls back to the shared write connection whenever the backend read
        pool is inactive (kill-switch, DELETE journal fallback, pre-init).
        Only hot reads route here today; wider migration is incremental.
        """
        backend = self._storage_backend
        if backend is not None and hasattr(backend, "execute_read"):
            return backend.execute_read(fn)
        with self._lock:
            if self._storage_backend is not None:
                return fn(self._storage_backend.connection)
            return fn(self._conn)

    def _try_wal_checkpoint(self) -> None:
        """Best-effort PASSIVE WAL checkpoint.  Never blocks, never raises."""
        if self._storage_backend is not None:
            self._storage_backend.try_wal_checkpoint()

    def close(self):
        """Close the database connection and release backend handles.

        Dropping the backend reference matters for Rust-backed stores: its
        native connections stay open while any Python reference remains, and a
        lingering connection from a closed ``SessionDB`` can keep WAL readers
        pinned to a pre-reopen snapshot when the same path is opened again.
        """
        backend = self._storage_backend
        self._conn = None
        self._storage_backend = None
        if backend is not None:
            backend.close()

    # Process-level schema column cache — SCHEMA_SQL is a module constant.
    _schema_columns_cache: dict | None = None

    @staticmethod
    def _parse_schema_columns(schema_sql: str) -> Dict[str, Dict[str, str]]:
        """Extract expected columns per table from SCHEMA_SQL.

        Uses an in-memory SQLite database to parse. Results are cached
        per process since SCHEMA_SQL never changes at runtime.
        """
        if SessionDB._schema_columns_cache is not None:
            return SessionDB._schema_columns_cache

        ref = sqlite3.connect(":memory:")
        try:
            ref.executescript(schema_sql)
            table_columns: Dict[str, Dict[str, str]] = {}
            for (tbl,) in ref.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall():
                cols: Dict[str, str] = {}
                for row in ref.execute(
                    f'PRAGMA table_info("{tbl}")'
                ).fetchall():
                    # row: (cid, name, type, notnull, dflt_value, pk)
                    col_name = row[1]
                    col_type = row[2] or ""
                    notnull = row[3]
                    default = row[4]
                    pk = row[5]
                    # Reconstruct the type expression for ALTER TABLE ADD COLUMN
                    parts = [col_type] if col_type else []
                    if notnull and not pk:
                        parts.append("NOT NULL")
                    if default is not None:
                        parts.append(f"DEFAULT {default}")
                    cols[col_name] = " ".join(parts)
                table_columns[tbl] = cols
            SessionDB._schema_columns_cache = table_columns
            return table_columns
        finally:
            ref.close()

    def _reconcile_columns(self, cursor: sqlite3.Cursor) -> None:
        """Ensure live tables have every column declared in SCHEMA_SQL.

        Follows the Beets/sqlite-utils pattern: the CREATE TABLE definition
        in SCHEMA_SQL is the single source of truth for the desired schema.
        On every startup this method diffs the live columns (via PRAGMA
        table_info) against the declared columns, and ADDs any that are
        missing.

        This makes column additions a declarative operation — just add
        the column to SCHEMA_SQL and it appears on the next startup.
        Version-gated migration blocks are no longer needed for ADD COLUMN.
        """
        expected = self._parse_schema_columns(SCHEMA_SQL)
        for table_name, declared_cols in expected.items():
            # Get current columns from the live table
            try:
                rows = cursor.execute(
                    f'PRAGMA table_info("{table_name}")'
                ).fetchall()
            except sqlite3.OperationalError:
                continue  # Table doesn't exist yet (shouldn't happen after executescript)
            live_cols = set()
            for row in rows:
                # PRAGMA table_info returns (cid, name, type, notnull, dflt_value, pk)
                name = row[1] if isinstance(row, (tuple, list)) else row["name"]
                live_cols.add(name)

            for col_name, col_type in declared_cols.items():
                if col_name not in live_cols:
                    safe_name = col_name.replace('"', '""')
                    try:
                        cursor.execute(
                            f'ALTER TABLE "{table_name}" ADD COLUMN "{safe_name}" {col_type}'
                        )
                    except sqlite3.OperationalError as exc:
                        # Expected: "duplicate column name" from a race or
                        # re-run.  Unexpected: "Cannot add a NOT NULL column
                        # with default value NULL" from a schema mistake.
                        # Log at DEBUG so it's visible in agent.log.
                        logger.debug(
                            "reconcile %s.%s: %s", table_name, col_name, exc,
                        )

    @staticmethod
    def _backfill_legacy_tool_attempts(cursor: sqlite3.Cursor) -> int:
        """One-time backfill for pre-two-phase ``tool_attempts`` rows.

        Before ``result_committed_at`` existed, every ``finished`` attempt had
        its result committed by definition (the old code marked finished only
        after the handler returned and there was no separate commit phase).
        Mark those legacy rows committed so they are not later reported as
        "finished but result never committed".  The ``state_meta`` marker
        guarantees the backfill runs at most once per database, even when
        schema-version advancement is deferred (e.g. FTS5 unavailable).
        """
        row = cursor.execute(
            "SELECT value FROM state_meta WHERE key = ?",
            (_TOOL_ATTEMPTS_BACKFILL_META_KEY,),
        ).fetchone()
        if row is not None:
            return 0
        cursor.execute(
            "UPDATE tool_attempts SET result_committed_at = "
            "COALESCE(finished_at, started_at) "
            "WHERE status = 'finished' AND result_committed_at IS NULL"
        )
        updated = cursor.rowcount
        cursor.execute(
            "INSERT OR REPLACE INTO state_meta (key, value) VALUES (?, ?)",
            (_TOOL_ATTEMPTS_BACKFILL_META_KEY, str(time.time())),
        )
        return updated if isinstance(updated, int) and updated > 0 else 0

    def _init_schema(self):
        """Create tables and FTS if they don't exist, reconcile columns.

        Schema management follows the declarative reconciliation pattern
        (Beets, sqlite-utils): SCHEMA_SQL is the single source of truth.
        On existing databases, _reconcile_columns() diffs live columns
        against SCHEMA_SQL and ADDs any missing ones.  This eliminates
        the version-gated migration chain for column additions, making
        it impossible for reordered or inserted migrations to skip columns.

        The schema_version table is retained for future data migrations
        (transforming existing rows) which cannot be handled declaratively.

        Schema init always uses the Python sqlite3 connection (one-time
        operation, not affected by SESSIONDB_USE_RUST_RW).
        """
        conn = self._storage_backend._python_conn
        # Detect a pre-two-phase ``tool_attempts`` table before
        # _reconcile_columns adds ``result_committed_at``.  Rows already
        # ``finished`` under the old schema had their result committed by
        # definition and must be backfilled once so they are not later
        # mistaken for "finished but result never committed".
        legacy_tool_attempts_schema = False
        try:
            _attempt_cols = {
                (row[1] if isinstance(row, (tuple, list)) else row["name"])
                for row in conn.execute(
                    'PRAGMA table_info("tool_attempts")'
                ).fetchall()
            }
        except sqlite3.OperationalError:
            _attempt_cols = set()
        if _attempt_cols and "result_committed_at" not in _attempt_cols:
            legacy_tool_attempts_schema = True

        conn.executescript(SCHEMA_SQL)

        cursor = conn.cursor()

        # Seed built-in OAuth providers on fresh databases (idempotent INSERT OR IGNORE)
        _seed_oauth_providers(cursor)

        # ── Declarative column reconciliation ──────────────────────────
        # Diff live tables against SCHEMA_SQL and ADD any missing columns.
        # This is idempotent and self-healing: even if a version-gated
        # migration was skipped (e.g. due to version renumbering), the
        # column gets created here.
        self._reconcile_columns(cursor)

        if legacy_tool_attempts_schema:
            self._backfill_legacy_tool_attempts(cursor)

        # Indexes that reference reconciler-added columns must be created
        # AFTER _reconcile_columns runs — declaring them in SCHEMA_SQL
        # makes the initial executescript fail on legacy DBs (the index's
        # WHERE clause references a column that doesn't exist yet).
        try:
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_platform_msg_id "
                "ON messages(session_id, platform_message_id) "
                "WHERE platform_message_id IS NOT NULL"
            )
        except sqlite3.OperationalError as exc:
            logger.debug("idx_messages_platform_msg_id create skipped: %s", exc)

        # ``result_committed_at`` is a reconciler-added column on legacy DBs,
        # so its index must also wait until after _reconcile_columns().
        try:
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_tool_attempts_committed "
                "ON tool_attempts(status, result_committed_at)"
            )
        except sqlite3.OperationalError as exc:
            logger.debug("idx_tool_attempts_committed create skipped: %s", exc)

        # ── Membership / teams / projects indexes ─────────────────────
        # Created after _reconcile_columns so WHERE clauses referencing
        # reconciler-added columns (member_id, team_id, project_id) work.
        for _idx_sql in [
            "CREATE INDEX IF NOT EXISTS idx_members_login_name ON members(login_name) WHERE login_name IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_members_enabled ON members(enabled)",
            "CREATE INDEX IF NOT EXISTS idx_identities_member ON identities(member_id)",
            "CREATE INDEX IF NOT EXISTS idx_member_api_tokens_hash ON member_api_tokens(token_hash)",
            "CREATE INDEX IF NOT EXISTS idx_member_admin_audit_target "
            "ON member_admin_audit_log(target_member_id, timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_member_admin_audit_actor "
            "ON member_admin_audit_log(actor_member_id, timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_member_admin_audit_time "
            "ON member_admin_audit_log(timestamp DESC)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_display_name_unique "
            "ON members(display_name) WHERE display_name IS NOT NULL AND display_name != ''",
            "CREATE INDEX IF NOT EXISTS idx_member_invites_code ON member_invites(code)",
            "CREATE INDEX IF NOT EXISTS idx_team_memberships_team ON team_memberships(team_id)",
            "CREATE INDEX IF NOT EXISTS idx_team_memberships_member ON team_memberships(member_id)",
            "CREATE INDEX IF NOT EXISTS idx_project_memberships_project ON project_memberships(project_id)",
            "CREATE INDEX IF NOT EXISTS idx_project_memberships_member ON project_memberships(member_id)",
            "CREATE INDEX IF NOT EXISTS idx_project_teams_project ON project_teams(project_id)",
            "CREATE INDEX IF NOT EXISTS idx_project_teams_team ON project_teams(team_id)",
            "CREATE INDEX IF NOT EXISTS idx_projects_team ON projects(team_id)",
            "CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner_member_id)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_member ON sessions(member_id)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id)",
        ]:
            try:
                cursor.execute(_idx_sql)
            except sqlite3.OperationalError as exc:
                logger.debug("Index create skipped: %s — %s", _idx_sql[:60], exc)

        # ── Schema version bookkeeping ─────────────────────────────────
        # Bump to current so future data migrations (if any) can gate on
        # version.  No version-gated column additions remain.

        fts5_available = self._sqlite_supports_fts5(cursor)
        fts_migrations_complete = True
        if not fts5_available:
            # Existing FTS triggers can still fire on messages INSERT/UPDATE
            # even though the current sqlite runtime cannot read the virtual
            # tables they target. Drop only the triggers so core persistence
            # continues; if a future runtime has FTS5, _ensure_fts_schema()
            # recreates them.
            self._drop_fts_triggers(cursor)

        cursor.execute("SELECT version FROM schema_version LIMIT 1")
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO schema_version (version) VALUES (?)",
                (SCHEMA_VERSION,),
            )
        else:
            current_version = row["version"] if isinstance(row, (sqlite3.Row, dict)) else row[0]
            # Data migrations that can't be expressed declaratively (row
            # backfills, index changes tied to a specific version step) stay
            # in a version-gated chain. Column additions are handled by
            # _reconcile_columns() above and no longer need entries here.
            if current_version < 10:
                # v10: trigram FTS5 table for CJK/substring search.
                # Since v0.5.3, messages_fts uses trigram tokenizer natively.
                # Existing DBs may still have the old messages_fts_trigram table;
                # migration v11 handles the drop+recreate.
                if fts5_available:
                    try:
                        cursor.execute("SELECT * FROM messages_fts LIMIT 0")
                    except sqlite3.OperationalError:
                        cursor.executescript(FTS_SQL)
                        cursor.execute(
                            "INSERT INTO messages_fts(rowid, content) "
                            "SELECT id, content FROM messages WHERE content IS NOT NULL"
                        )
                else:
                    fts_migrations_complete = False
            if current_version < 11:
                # v11: re-index FTS5 tables to cover tool_name + tool_calls and
                # switch from external-content to inline mode. Existing DBs have
                # old-schema FTS tables and triggers that IF NOT EXISTS won't
                # overwrite, so we drop them explicitly and let the post-migration
                # existence checks (below) recreate them from FTS_SQL /
                # FTS_TRIGRAM_SQL, then backfill every message row. Fixes #16751.
                if fts5_available:
                    self._drop_fts_triggers(cursor)
                    for _tbl in ("messages_fts",):
                        try:
                            cursor.execute(f"DROP TABLE IF EXISTS {_tbl}")
                        except sqlite3.OperationalError as exc:
                            if not self._is_fts5_unavailable_error(exc):
                                raise
                            self._warn_fts5_unavailable(exc)
                            fts5_available = False
                            fts_migrations_complete = False
                            break

                    if fts5_available:
                        # Recreate virtual tables + triggers with the new inline-mode
                        # schema that indexes content || tool_name || tool_calls.
                        if self._ensure_fts_schema(cursor, "messages_fts", FTS_SQL):
                            # Backfill unified trigram index from every message row.
                            cursor.execute(
                                "INSERT INTO messages_fts(rowid, content) "
                                "SELECT id, "
                                "COALESCE(content, '') || ' ' || "
                                "COALESCE(tool_name, '') || ' ' || "
                                "COALESCE(tool_calls, '') "
                                "FROM messages"
                            )
                        else:
                            fts_migrations_complete = False
                else:
                    fts_migrations_complete = False
            if current_version < 15:
                # v15: members, teams, and projects tables (multi-user foundation).
                # All new tables are created via IF NOT EXISTS in SCHEMA_SQL above;
                # all new session columns (member_id, team_id, project_id,
                # project_workspace) are added by _reconcile_columns().
                # No row backfill — pre-members sessions keep NULL member_id until migration
                # for all four columns, which is the correct legacy representation.
                pass
            if current_version < 16:
                # v16: member_role_bindings table — schema placeholder for v2
                # database-driven RBAC.  Table is created via IF NOT EXISTS in
                # SCHEMA_SQL above.  No row backfill needed; v1 uses hard-coded
                # ROLE_PERMISSIONS in agent/membership.py.
                pass
            if current_version < 17:
                # v17: member password authentication columns.
                # password_hash / password_salt: scrypt-hashed password
                # (hashlib.scrypt, n=32768, r=8, p=1 — Python 3.12+ stdlib)
                # password_reset_code / password_reset_expiry: owner-initiated reset
                # password_set_at: timestamp of last password change
                # failed_login_count / locked_until: brute-force lockout
                # role: global role (owner / admin / member) — NULL = member
                # All columns are added by _reconcile_columns(); no backfill needed.
                pass
            if current_version < 18:
                # v18: member_sessions table for online presence tracking.
                # Table is created via IF NOT EXISTS in SCHEMA_SQL above.
                # members.last_active_at / last_active_platform / online_status
                # are added by _reconcile_columns(); no backfill needed.
                pass
            if current_version < 19:
                # v19: oauth_providers + oauth_tokens tables for unified OAuth.
                # Tables are created via IF NOT EXISTS in SCHEMA_SQL above.
                # identities.metadata column added by _reconcile_columns().
                # Seed built-in providers so the table is immediately usable.
                _seed_oauth_providers(cursor)
            if current_version < 25:
                # v25: wiki_contributions — member → global LLM Wiki merge queue.
                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS wiki_contributions (
                        id TEXT PRIMARY KEY,
                        submitter_id TEXT NOT NULL,
                        source_scope TEXT NOT NULL,
                        source_scope_id TEXT,
                        page_paths TEXT NOT NULL,
                        title TEXT,
                        summary TEXT,
                        note TEXT,
                        status TEXT NOT NULL DEFAULT 'pending',
                        reviewer_id TEXT,
                        review_note TEXT,
                        merge_strategy TEXT,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        merged_at REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_wiki_contributions_status
                        ON wiki_contributions(status, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_wiki_contributions_submitter
                        ON wiki_contributions(submitter_id, created_at DESC);
                    """
                )
            if current_version < 26:
                # v26: verification_evidence — HP-303 test/command verification log.
                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS verification_evidence (
                        id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        task_id TEXT,
                        kind TEXT NOT NULL,
                        command TEXT NOT NULL,
                        exit_code INTEGER,
                        output_summary TEXT NOT NULL DEFAULT '',
                        passed INTEGER,
                        created_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_ve_session ON verification_evidence(session_id);
                    CREATE INDEX IF NOT EXISTS idx_ve_kind ON verification_evidence(kind);
                    CREATE INDEX IF NOT EXISTS idx_ve_created ON verification_evidence(created_at);
                    """
                )
            if current_version < 27:
                # v27: R-04 two-phase result commit. Existing ``finished`` rows
                # predate ``result_committed_at`` tracking, so mark them
                # result-committed once; otherwise legacy completions would be
                # reported as unresolved ("outcome unknown") on resume.
                self._backfill_legacy_tool_attempts(cursor)
            if current_version < 23:
                # v23: oauth_pending_states — member login OAuth state (multi-worker safe).
                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS oauth_pending_states (
                        nonce TEXT PRIMARY KEY,
                        provider_id TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_oauth_pending_expires
                        ON oauth_pending_states(expires_at);
                    """
                )
            if current_version < 22:
                # v22: oauth_pool_entries for multi-credential model OAuth (PR-A7).
                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS oauth_pool_entries (
                        id TEXT PRIMARY KEY,
                        provider_id TEXT NOT NULL REFERENCES oauth_providers(id),
                        profile_scope TEXT NOT NULL DEFAULT '',
                        label TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT '',
                        priority INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'ok',
                        access_token_encrypted TEXT NOT NULL,
                        refresh_token_encrypted TEXT,
                        base_url TEXT NOT NULL DEFAULT '',
                        metadata TEXT NOT NULL DEFAULT '{}',
                        issued_at REAL NOT NULL,
                        updated_at REAL,
                        last_used_at REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_oauth_pool_provider
                        ON oauth_pool_entries(provider_id, profile_scope, priority);
                    """
                )
            if current_version < 21:
                # v21: role_definitions (single-user: skip RBAC seeding)
                # Built-in RBAC roles are not needed in single-user mode.

                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS role_definitions (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL UNIQUE,
                        display_name TEXT,
                        description TEXT,
                        is_builtin INTEGER NOT NULL DEFAULT 0,
                        permissions TEXT NOT NULL,
                        created_at REAL,
                        updated_at REAL
                    );
                    """
                )
                # seed_builtin_role_definitions removed (single-user mode)
            if current_version < 20:
                # v20: member_admin_audit_log + unique display_name per profile.
                cursor.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS member_admin_audit_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL NOT NULL,
                        actor_member_id TEXT NOT NULL,
                        target_member_id TEXT,
                        action TEXT NOT NULL,
                        detail TEXT,
                        source TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_member_admin_audit_target
                        ON member_admin_audit_log(target_member_id, timestamp DESC);
                    CREATE INDEX IF NOT EXISTS idx_member_admin_audit_actor
                        ON member_admin_audit_log(actor_member_id, timestamp DESC);
                    CREATE INDEX IF NOT EXISTS idx_member_admin_audit_time
                        ON member_admin_audit_log(timestamp DESC);
                    """
                )
                try:
                    cursor.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_display_name_unique "
                        "ON members(display_name) WHERE display_name IS NOT NULL "
                        "AND display_name != ''"
                    )
                except sqlite3.IntegrityError:
                    pass  # existing duplicates — doctor should report; app-layer still enforces
            if current_version < SCHEMA_VERSION and fts_migrations_complete:
                cursor.execute(
                    "UPDATE schema_version SET version = ?",
                    (SCHEMA_VERSION,),
                )

        # Unique title among root sessions only — compression continuations often
        # reuse the parent title (e.g. default "Cli Session") and must not collide.
        try:
            cursor.execute("DROP INDEX IF EXISTS idx_sessions_title_unique")
            cursor.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_title_unique "
                "ON sessions(title) "
                "WHERE title IS NOT NULL AND parent_session_id IS NULL"
            )
        except sqlite3.OperationalError:
            pass  # Index already exists

        if fts5_available:
            # FTS5 setup. Run the DDL even when the virtual table exists so
            # CREATE TRIGGER IF NOT EXISTS repairs trigger-only degradation from
            # an earlier no-FTS5 runtime.
            triggers_need_repair = self._fts_trigger_count(cursor) < len(_FTS_TRIGGERS)
            self._fts_enabled = self._ensure_fts_schema(cursor, "messages_fts", FTS_SQL)

            # Trigram FTS5 for CJK/substring search. This is optional relative
            # to the main FTS table; if it cannot be created, CJK search falls
            # back to LIKE.
            if self._fts_enabled:
                trigram_enabled = self._ensure_fts_schema(
                    cursor, "messages_fts", FTS_SQL
                )
                if trigram_enabled and triggers_need_repair:
                    self._rebuild_fts_indexes(cursor)

        conn.commit()

    # =========================================================================
    # Session lifecycle
    # =========================================================================

    def _insert_session_row(
        self,
        session_id: str,
        source: str,
        model: str = None,
        model_config: Dict[str, Any] = None,
        system_prompt: str = None,
        user_id: str = None,
        parent_session_id: str = None,
        member_id: str = None,
        team_id: str = None,
    ) -> None:
        """Shared INSERT OR IGNORE for session rows."""
        params = (
            session_id, source, user_id, member_id, team_id,
            model, json.dumps(model_config) if model_config else None,
            system_prompt, parent_session_id, time.time(),
        )
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(
                "INSERT OR IGNORE INTO sessions (id, source, user_id, member_id, team_id, model, \
                 model_config, system_prompt, parent_session_id, started_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
                list(params),
            )

        def _do(conn):
            conn.execute(
                """INSERT OR IGNORE INTO sessions (id, source, user_id, member_id, team_id, model,
                   model_config, system_prompt, parent_session_id, started_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                params,
            )
        self._execute_write(_do)

    def create_session(self, session_id: str, source: str, **kwargs) -> str:
        """Create a new session record. Returns the session_id."""
        self._insert_session_row(session_id, source, **kwargs)
        return session_id
    def end_session(self, session_id: str, end_reason: str) -> None:
        """Mark a session as ended.

        No-ops when the session is already ended. The first end_reason wins:
        compression-split sessions must keep their ``end_reason = 'compression'``
        record even if a later stale ``end_session()`` call (e.g. from a
        desynced CLI session_id after ``/resume`` or ``/branch``) targets them
        with a different reason. Use ``reopen_session()`` first if you
        intentionally need to re-end a closed session with a new reason.
        """
        sql = "UPDATE sessions SET ended_at = ?1, end_reason = ?2 WHERE id = ?3 AND ended_at IS NULL"
        params = [time.time(), end_reason, session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (params[0], params[1], params[2]))
        self._execute_write(_do)

    def reopen_session(self, session_id: str) -> None:
        """Clear ended_at/end_reason so a session can be resumed."""
        sql = "UPDATE sessions SET ended_at = NULL, end_reason = NULL WHERE id = ?1"
        params = [session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute("UPDATE sessions SET ended_at = NULL, end_reason = NULL WHERE id = ?", (session_id,),)
        self._execute_write(_do)

    # ──────────────────────────────────────────────────────────────────────
    # Compression locks
    # ──────────────────────────────────────────────────────────────────────
    # Atomic per-session locks that prevent two compression paths from
    # racing on the same session_id and producing orphan child sessions.
    #
    # The race: ``conversation_compression.py`` rotates ``agent.session_id``
    # as a side effect of a successful compression (end old session, create
    # new). That mutation is local to the AIAgent instance — but ``state.db``
    # is shared across all instances. Two AIAgents that share the same
    # ``session_id`` at the moment they both decide to compress (most
    # commonly the parent turn's agent + a background-review fork started
    # right after the turn ended) each end the parent and create their own
    # NEW session, parented to the same old id. The gateway SessionEntry
    # only catches one rotation; the other child silently accumulates
    # writes — Damien's "parent → two orphan children" repro shape.
    #
    # The lock is keyed by ``session_id`` and is held for the duration of
    # the compress() call plus the rotation. ``holder`` identifies the
    # current owner (pid:tid:nonce) for diagnostics; the lock is recovered
    # via ``expires_at`` if the holder process crashed without releasing.
    def try_acquire_compression_lock(
        self,
        session_id: str,
        holder: str,
        ttl_seconds: float = 300.0,
    ) -> bool:
        """Try to atomically acquire the compression lock for ``session_id``.

        Returns ``True`` on success (caller now owns the lock and must
        release via :meth:`release_compression_lock`).  Returns ``False``
        if another holder already owns a non-expired lock — the caller
        MUST NOT proceed with compression in that case (its rotation would
        race against the holder's, splitting the session lineage).

        Expired locks (``expires_at < now``) are reclaimed transparently:
        the stale row is deleted and the new holder acquires it. This
        prevents a crashed compressor from permanently blocking the
        session.

        Implementation: single-transaction DELETE-expired + INSERT-or-IGNORE,
        followed by a SELECT to confirm we got the row. SQLite serialises
        writes, so the whole sequence is atomic against other writers.
        """
        if not session_id:
            return False
        now = time.time()
        expires_at = now + ttl_seconds

        def _do(conn):
            # First: reclaim any expired lock for this session_id.
            conn.execute(
                "DELETE FROM compression_locks "
                "WHERE session_id = ? AND expires_at < ?",
                (session_id, now),
            )
            # Then: try to insert. INSERT OR IGNORE returns no rowcount
            # difference — verify ownership via SELECT.
            conn.execute(
                "INSERT OR IGNORE INTO compression_locks "
                "(session_id, holder, acquired_at, expires_at) "
                "VALUES (?, ?, ?, ?)",
                (session_id, holder, now, expires_at),
            )
            row = conn.execute(
                "SELECT holder FROM compression_locks WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            return row is not None and (
                row["holder"] if isinstance(row, (sqlite3.Row, dict)) else row[0]
            ) == holder

        try:
            return bool(self._execute_write(_do))
        except sqlite3.Error as exc:
            logger.warning(
                "try_acquire_compression_lock(%s) failed: %s",
                session_id, exc,
            )
            # Fail open: returning False makes the caller skip compression,
            # which is the safe behaviour when the lock subsystem is broken.
            return False

    def release_compression_lock(self, session_id: str, holder: str) -> None:
        """Release the compression lock for ``session_id`` iff we own it.

        Idempotent: no-op when the lock has already expired and been
        reclaimed by a different holder, or when no lock exists. The
        ``holder`` check prevents a late-returning compressor from
        clobbering a fresh lock held by someone else.
        """
        if not session_id:
            return

        sql = "DELETE FROM compression_locks WHERE session_id = ?1 AND holder = ?2"
        params = [session_id, holder]
        rust = self._rust_backend()
        if rust is not None:
            try:
                rust.execute_simple_write(sql, params)
            except Exception as exc:
                logger.warning("release_compression_lock(%s) rust failed: %s", session_id, exc)
            return

        def _do(conn):
            conn.execute(
                "DELETE FROM compression_locks "
                "WHERE session_id = ? AND holder = ?",
                (session_id, holder),
            )

        try:
            self._execute_write(_do)
        except sqlite3.Error as exc:
            logger.warning(
                "release_compression_lock(%s) failed: %s",
                session_id, exc,
            )

    def get_compression_lock_holder(self, session_id: str) -> Optional[str]:
        """Return the current (non-expired) holder for ``session_id``, or None.

        Diagnostic helper — not used by the locking protocol itself.
        """
        if not session_id:
            return None
        now = time.time()
        row = self._conn.execute(
            "SELECT holder FROM compression_locks "
            "WHERE session_id = ? AND expires_at >= ?",
            (session_id, now),
        ).fetchone()
        if row is None:
            return None
        return row["holder"] if isinstance(row, (sqlite3.Row, dict)) else row[0]


    def update_system_prompt(self, session_id: str, system_prompt: str) -> None:
        """Store the full assembled system prompt snapshot."""
        sql = "UPDATE sessions SET system_prompt = ?1 WHERE id = ?2"
        params = [system_prompt, session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (system_prompt, session_id))
        self._execute_write(_do)

    def update_session_model(self, session_id: str, model: str) -> None:
        """Update the model for a session after a mid-session switch."""
        sql = "UPDATE sessions SET model = ?1 WHERE id = ?2"
        params = [model, session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (model, session_id))
        self._execute_write(_do)

    def update_token_counts(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        model: str = None,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        estimated_cost_usd: Optional[float] = None,
        actual_cost_usd: Optional[float] = None,
        cost_status: Optional[str] = None,
        cost_source: Optional[str] = None,
        pricing_version: Optional[str] = None,
        billing_provider: Optional[str] = None,
        billing_base_url: Optional[str] = None,
        billing_mode: Optional[str] = None,
        api_call_count: int = 0,
        absolute: bool = False,
    ) -> None:
        """Update token counters and backfill model if not already set.

        When *absolute* is False (default), values are **incremented** — use
        this for per-API-call deltas (CLI path).

        When *absolute* is True, values are **set directly** — use this when
        the caller already holds cumulative totals (gateway path, where the
        cached agent accumulates across messages).
        """
        # Ensure the session row exists so the UPDATE doesn't silently affect
        # 0 rows.  Under concurrent load (cron + kanban + delegate_task) the
        # initial create_session() may have failed due to SQLite locking.
        # INSERT OR IGNORE is cheap and idempotent.
        self._insert_session_row(session_id, "unknown", model=model)
        if absolute:
            sql = """UPDATE sessions SET
                   input_tokens = ?,
                   output_tokens = ?,
                   cache_read_tokens = ?,
                   cache_write_tokens = ?,
                   reasoning_tokens = ?,
                   estimated_cost_usd = COALESCE(?, 0),
                   actual_cost_usd = CASE
                       WHEN ? IS NULL THEN actual_cost_usd
                       ELSE ?
                   END,
                   cost_status = COALESCE(?, cost_status),
                   cost_source = COALESCE(?, cost_source),
                   pricing_version = COALESCE(?, pricing_version),
                   billing_provider = COALESCE(billing_provider, ?),
                   billing_base_url = COALESCE(billing_base_url, ?),
                   billing_mode = COALESCE(billing_mode, ?),
                   model = COALESCE(model, ?),
                   api_call_count = ?
                   WHERE id = ?"""
        else:
            sql = """UPDATE sessions SET
                   input_tokens = input_tokens + ?,
                   output_tokens = output_tokens + ?,
                   cache_read_tokens = cache_read_tokens + ?,
                   cache_write_tokens = cache_write_tokens + ?,
                   reasoning_tokens = reasoning_tokens + ?,
                   estimated_cost_usd = COALESCE(estimated_cost_usd, 0) + COALESCE(?, 0),
                   actual_cost_usd = CASE
                       WHEN ? IS NULL THEN actual_cost_usd
                       ELSE COALESCE(actual_cost_usd, 0) + ?
                   END,
                   cost_status = COALESCE(?, cost_status),
                   cost_source = COALESCE(?, cost_source),
                   pricing_version = COALESCE(?, pricing_version),
                   billing_provider = COALESCE(billing_provider, ?),
                   billing_base_url = COALESCE(billing_base_url, ?),
                   billing_mode = COALESCE(billing_mode, ?),
                   model = COALESCE(model, ?),
                   api_call_count = COALESCE(api_call_count, 0) + ?
                   WHERE id = ?"""
        params = (
            input_tokens,
            output_tokens,
            cache_read_tokens,
            cache_write_tokens,
            reasoning_tokens,
            estimated_cost_usd,
            actual_cost_usd,
            actual_cost_usd,
            cost_status,
            cost_source,
            pricing_version,
            billing_provider,
            billing_base_url,
            billing_mode,
            model,
            api_call_count,
            session_id,
        )
        def _do(conn):
            conn.execute(sql, params)
        self._execute_write(_do)

    def ensure_session(
        self,
        session_id: str,
        source: str = "unknown",
        model: str = None,
        **kwargs,
    ) -> str:
        """Ensure a session row exists (INSERT OR IGNORE). Accepts optional kwargs."""
        self._insert_session_row(session_id, source, model=model, **kwargs)
        return session_id

    def prune_empty_ghost_sessions(self, sessions_dir: "Optional[Path]" = None) -> int:
        """Remove empty TUI ghost sessions (no messages, no title, >24hr old)."""
        cutoff = time.time() - 86400  # Only sessions older than 24 hours

        def _do(conn):
            rows = conn.execute("""
                SELECT id FROM sessions
                WHERE source = 'tui'
                  AND title IS NULL
                  AND ended_at IS NOT NULL
                  AND started_at < ?
                  AND NOT EXISTS (
                      SELECT 1 FROM messages WHERE messages.session_id = sessions.id
                  )
            """, (cutoff,)).fetchall()
            ids = [r[0] if isinstance(r, (tuple, list)) else r["id"] for r in rows]
            if ids:
                placeholders = ",".join("?" * len(ids))
                conn.execute(
                    f"DELETE FROM tool_attempts WHERE session_id IN ({placeholders})",
                    ids,
                )
                conn.execute(
                    f"DELETE FROM sessions WHERE id IN ({placeholders})", ids
                )
            return ids

        removed_ids = self._execute_write(_do) or []
        # Clean up any on-disk session files (belt-and-suspenders)
        if sessions_dir and removed_ids:
            for sid in removed_ids:
                self._remove_session_files(sessions_dir, sid)
        return len(removed_ids)

    def finalize_orphaned_compression_sessions(self) -> int:
        """Mark orphaned compression continuation sessions as ended.

        Targets child sessions that were never finalized: parent is ended
        with reason='compression', child has messages but no end_reason/ended_at
        and api_call_count=0.  Non-destructive: preserves all messages and sets
        end_reason='orphaned_compression'.  Fix for #20001.
        """
        cutoff = time.time() - 604800  # 7 days

        def _do(conn):
            now = time.time()
            result = conn.execute(
                """
                UPDATE sessions
                SET ended_at = ?,
                    end_reason = 'orphaned_compression'
                WHERE api_call_count = 0
                  AND end_reason IS NULL
                  AND ended_at IS NULL
                  AND started_at < ?
                  AND parent_session_id IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM sessions p
                      WHERE p.id = sessions.parent_session_id
                        AND p.end_reason = 'compression'
                        AND p.ended_at IS NOT NULL
                  )
                  AND EXISTS (
                      SELECT 1 FROM messages m
                      WHERE m.session_id = sessions.id
                  )
                """,
                (now, cutoff),
            )
            return result.rowcount

        return self._execute_write(_do) or 0

    # Columns excluded from default get_session() queries because they
    # can be very large (system_prompt may exceed 100K). Callers that
    # need these columns should pass include_system_prompt=True.
    _GET_SESSION_BASE_COLS = (
        "id, source, user_id, model, model_config, parent_session_id, "
        "started_at, ended_at, end_reason, message_count, tool_call_count, "
        "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
        "reasoning_tokens, billing_provider, billing_base_url, billing_mode, "
        "estimated_cost_usd, actual_cost_usd, cost_status, cost_source, "
        "pricing_version, title, api_call_count, handoff_state, "
        "handoff_platform, handoff_error, member_id, team_id, project_id, "
        "project_workspace"
    )

    def get_session(
        self,
        session_id: str,
        *,
        actor_member_id: str = None,
        config: dict = None,
        membership_store: Any = None,
        include_system_prompt: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Get a session by ID.

        When *actor_member_id* is provided, visibility follows
        ``webui/api/session_visibility`` (single-user: unrestricted).

        By default excludes ``system_prompt`` (can be 100K+) from the
        result. Pass ``include_system_prompt=True`` to load it.
        """
        cols = (
            f"{self._GET_SESSION_BASE_COLS}, system_prompt"
            if include_system_prompt
            else self._GET_SESSION_BASE_COLS
        )
        cursor = self._conn.execute(
            f"SELECT {cols} FROM sessions WHERE id = ?", (session_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        session = dict(row)
        # (single-user: no session visibility filtering)
        return session

    def resolve_session_id(self, session_id_or_prefix: str) -> Optional[str]:
        """Resolve an exact or uniquely prefixed session ID to the full ID.

        Returns the exact ID when it exists. Otherwise treats the input as a
        prefix and returns the single matching session ID if the prefix is
        unambiguous. Returns None for no matches or ambiguous prefixes.
        """
        exact = self.get_session(session_id_or_prefix)
        if exact:
            return exact["id"]

        escaped = (
            session_id_or_prefix
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        cursor = self._conn.execute(
            "SELECT id FROM sessions WHERE id LIKE ? ESCAPE '\\' ORDER BY started_at DESC LIMIT 2",
            (f"{escaped}%",),
        )
        matches = [row["id"] for row in cursor.fetchall()]
        if len(matches) == 1:
            return matches[0]
        return None

    # Maximum length for session titles
    MAX_TITLE_LENGTH = 100

    @staticmethod
    def sanitize_title(title: Optional[str]) -> Optional[str]:
        """Validate and sanitize a session title.

        - Strips leading/trailing whitespace
        - Removes ASCII control characters (0x00-0x1F, 0x7F) and problematic
          Unicode control chars (zero-width, RTL/LTR overrides, etc.)
        - Collapses internal whitespace runs to single spaces
        - Normalizes empty/whitespace-only strings to None
        - Enforces MAX_TITLE_LENGTH

        Returns the cleaned title string or None.
        Raises ValueError if the title exceeds MAX_TITLE_LENGTH after cleaning.
        """
        if not title:
            return None

        # Remove ASCII control characters (0x00-0x1F, 0x7F) but keep
        # whitespace chars (\t=0x09, \n=0x0A, \r=0x0D) so they can be
        # normalized to spaces by the whitespace collapsing step below
        cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', title)

        # Remove problematic Unicode control characters:
        # - Zero-width chars (U+200B-U+200F, U+FEFF)
        # - Directional overrides (U+202A-U+202E, U+2066-U+2069)
        # - Object replacement (U+FFFC), interlinear annotation (U+FFF9-U+FFFB)
        cleaned = re.sub(
            r'[\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ufffc\ufff9-\ufffb]',
            '', cleaned,
        )

        # Collapse internal whitespace runs and strip
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()

        if not cleaned:
            return None

        if len(cleaned) > SessionDB.MAX_TITLE_LENGTH:
            raise ValueError(
                f"Title too long ({len(cleaned)} chars, max {SessionDB.MAX_TITLE_LENGTH})"
            )

        return cleaned

    def update_session_model_config(self, session_id: str, model_config: dict) -> bool:
        """JSON-merge *model_config* into the session's stored model config.

        Used by flows that persist per-session tuning state (e.g. the
        proactive-prune rearm watermark) without touching other keys.
        Best-effort callers may ignore the return value.

        NOTE: read-merge-write is not transactional (the read happens
        outside the write transaction) — safe under the single-writer
        per-session turn model, but concurrent updaters of the SAME key
        would race. Callers are low-frequency by design.
        """
        import json as _json

        current = {}
        sess = self.get_session(session_id)
        raw = (sess or {}).get("model_config") if isinstance(sess, dict) else None
        if isinstance(raw, str) and raw:
            try:
                current = _json.loads(raw) or {}
            except ValueError:
                current = {}
        elif isinstance(raw, dict):
            current = raw
        current.update(model_config or {})

        def _do(conn):
            conn.execute(
                "UPDATE sessions SET model_config = ?1 WHERE id = ?2",
                (_json.dumps(current, ensure_ascii=False), session_id),
            )

        try:
            self._execute_write(_do)
            return True
        except Exception:
            logger.warning("update_session_model_config(%s) failed", session_id,
                           exc_info=True)
            return False

    def set_session_title(self, session_id: str, title: str) -> bool:
        """Set or update a session's title.

        Returns True if session was found and title was set.
        Raises ValueError if title is already in use by another session,
        or if the title fails validation (too long, invalid characters).
        Empty/whitespace-only strings are normalized to None (clearing the title).
        """
        title = self.sanitize_title(title)
        def _do(conn):
            if title:
                # Check uniqueness (allow the same session to keep its own title)
                cursor = conn.execute(
                    "SELECT id FROM sessions WHERE title = ? AND id != ?",
                    (title, session_id),
                )
                conflict = cursor.fetchone()
                if conflict:
                    raise ValueError(
                        f"Title '{title}' is already in use by session {conflict['id']}"
                    )
            cursor = conn.execute(
                "UPDATE sessions SET title = ? WHERE id = ?",
                (title, session_id),
            )
            return cursor.rowcount
        rowcount = self._execute_write(_do)
        return rowcount > 0

    def get_session_title(self, session_id: str) -> Optional[str]:
        """Get the title for a session, or None."""
        cursor = self._conn.execute(
            "SELECT title FROM sessions WHERE id = ?", (session_id,)
        )
        row = cursor.fetchone()
        return row["title"] if row else None

    def get_session_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        """Look up a session by exact title. Returns session dict or None."""
        cursor = self._conn.execute(
            "SELECT * FROM sessions WHERE title = ?", (title,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def resolve_session_by_title(self, title: str) -> Optional[str]:
        """Resolve a title to a session ID, preferring the latest in a lineage.

        If the exact title exists, returns that session's ID.
        If not, searches for "title #N" variants and returns the latest one.
        If the exact title exists AND numbered variants exist, returns the
        latest numbered variant (the most recent continuation).
        """
        # First try exact match
        exact = self.get_session_by_title(title)

        # Also search for numbered variants: "title #2", "title #3", etc.
        # Escape SQL LIKE wildcards (%, _) in the title to prevent false matches
        escaped = title.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        cursor = self._conn.execute(
            "SELECT id, title, started_at FROM sessions "
            "WHERE title LIKE ? ESCAPE '\\' ORDER BY started_at DESC",
            (f"{escaped} #%",),
        )
        numbered = cursor.fetchall()

        if numbered:
            # Return the most recent numbered variant
            return numbered[0]["id"]
        elif exact:
            return exact["id"]
        return None

    def get_next_title_in_lineage(self, base_title: str) -> str:
        """Generate the next title in a lineage (e.g., "my session" → "my session #2").

        Strips any existing " #N" suffix to find the base name, then finds
        the highest existing number and increments.
        """
        # Strip existing #N suffix to find the true base
        match = re.match(r'^(.*?) #(\d+)$', base_title)
        if match:
            base = match.group(1)
        else:
            base = base_title

        # Find all existing numbered variants
        # Escape SQL LIKE wildcards (%, _) in the base to prevent false matches
        escaped = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        cursor = self._conn.execute(
            "SELECT title FROM sessions WHERE title = ? OR title LIKE ? ESCAPE '\\'",
            (base, f"{escaped} #%"),
        )
        existing = [row["title"] for row in cursor.fetchall()]

        if not existing:
            return base  # No conflict, use the base name as-is

        # Find the highest number
        max_num = 1  # The unnumbered original counts as #1
        for t in existing:
            m = re.match(r'^.* #(\d+)$', t)
            if m:
                max_num = max(max_num, int(m.group(1)))

        return f"{base} #{max_num + 1}"

    def get_compression_tip(self, session_id: str) -> Optional[str]:
        return _get_tip(self._conn, self._lock, session_id, db_path=str(self.db_path))

    def list_sessions_rich(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_children: bool = False,
        project_compression_tips: bool = True,
        order_by_last_active: bool = False,
        member_id: str = None,
        config: dict = None,
        membership_store: Any = None,
    ) -> List[Dict[str, Any]]:
        """List sessions with preview (first user message) and last active timestamp.

        Returns dicts with keys: id, source, model, title, started_at, ended_at,
        message_count, preview (first 60 chars of first user message),
        last_active (timestamp of last message).

        Uses a single query with correlated subqueries instead of N+2 queries.

        By default, child sessions (subagent runs, compression continuations)
        are excluded.  Pass ``include_children=True`` to include them.

        With ``project_compression_tips=True`` (default), sessions that are
        roots of compression chains are projected forward to their latest
        continuation — one logical conversation = one list entry, showing the
        live continuation's id/message_count/title/last_active. This prevents
        compressed continuations from being invisible to users while keeping
        delegate subagents and branches hidden. Pass ``False`` to return the
        raw root rows (useful for admin/debug UIs).

        Pass ``order_by_last_active=True`` to sort by most-recent activity
        instead of original conversation start time. For compression chains,
        the "most-recent activity" is taken from the live tip (not the root),
        so an old conversation that was compressed and continued recently
        surfaces in the correct slot. Ordering is computed at SQL level via
        a recursive CTE that walks compression-continuation edges, so LIMIT
        and OFFSET still apply efficiently.

        When *member_id* is provided (multi-user mode), sessions are scoped per
        ``members.session_isolation`` (strict by default; owner/admin may see all).
        """
        sessions, _has_more, _next_cursor = self._list_sessions_rich_page(
            source=source,
            exclude_sources=exclude_sources,
            limit=limit,
            offset=offset,
            include_children=include_children,
            project_compression_tips=project_compression_tips,
            order_by_last_active=order_by_last_active,
            member_id=member_id,
        )
        return sessions

    def list_sessions_page(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 50,
        offset: int = 0,
        include_children: bool = False,
        project_compression_tips: bool = True,
        order_by_last_active: bool = True,
        member_id: str = None,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List one page of sessions with a stable keyset cursor (R-07).

        Same filtering and compression-tip projection as
        :meth:`list_sessions_rich`, but returns
        ``{"sessions", "has_more", "next_cursor"}``.  When *cursor* is given it
        must be an opaque cursor previously returned by this method; malformed
        cursors, cursor/offset combinations, or cursors replayed under a
        different filter/sort scope raise ``ValueError``.  ``limit=0`` returns
        an empty page with ``has_more=False`` and ``next_cursor=None``.

        The cursor is a keyset over the SQL ordering key — for
        ``order_by_last_active=True`` that is
        ``(effective_last_active, started_at, id)``, otherwise
        ``(started_at, id)`` — so consecutive pages neither repeat nor skip
        rows, including compression-chain roots whose effective activity comes
        from their live tip.  Cursors are bound to the request's filter/sort
        scope (source, normalized exclude_sources, include_children,
        project_compression_tips, ordering mode, member_id) and are rejected
        when replayed against a different scope.  ``next_cursor`` is ``None``
        on the final page.
        """
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 0
            or limit > MESSAGE_MAX_AFTER_ID - 1
        ):
            raise ValueError("limit must be a non-negative integer")
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or offset > MESSAGE_MAX_AFTER_ID
        ):
            raise ValueError("offset must be a non-negative integer")
        if cursor is not None and offset:
            raise ValueError("cursor cannot be combined with a non-zero offset")
        sessions, has_more, next_cursor = self._list_sessions_rich_page(
            source=source,
            exclude_sources=exclude_sources,
            limit=limit,
            offset=offset,
            include_children=include_children,
            project_compression_tips=project_compression_tips,
            order_by_last_active=order_by_last_active,
            member_id=member_id,
            cursor=cursor,
        )
        return {
            "sessions": sessions,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    def _list_sessions_rich_page(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_children: bool = False,
        project_compression_tips: bool = True,
        order_by_last_active: bool = False,
        member_id: str = None,
        cursor: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], bool, Optional[str]]:
        """Shared implementation for :meth:`list_sessions_rich` and
        :meth:`list_sessions_page` (returns sessions, has_more, next_cursor)."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 0
            or limit > MESSAGE_MAX_AFTER_ID - 1
        ):
            raise ValueError("limit must be a non-negative integer")
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or offset > MESSAGE_MAX_AFTER_ID
        ):
            raise ValueError("offset must be a non-negative integer")
        if cursor is not None and offset:
            raise ValueError("cursor cannot be combined with a non-zero offset")

        # Bind session-list cursors to the filters/sort that produced them.
        # The fingerprint uses the normalized effective inputs so semantically
        # identical requests share a scope while cross-filter replay fails.
        cursor_scope = _sessions_scope_fingerprint(
            source=source,
            exclude_sources=exclude_sources,
            include_children=include_children,
            project_compression_tips=project_compression_tips,
            order_by_last_active=order_by_last_active,
            member_id=member_id,
        )
        cursor_key: Optional[Dict[str, Any]] = None
        if cursor is not None:
            cursor_key = decode_session_cursor(
                cursor,
                order_by_last_active=order_by_last_active,
                expected_scope=cursor_scope,
            )
        if limit == 0:
            # limit=0 is a valid "no rows" probe; it must never report
            # has_more=True with no cursor to fetch the remaining rows.
            return [], False, None

        where_clauses = []
        params = []

        # (single-user: no member isolation filtering)

        if not include_children:
            # Show root sessions and branch sessions (whose parent ended with
            # end_reason='branched' before the child was created), while still
            # hiding sub-agent runs and compression continuations (which also
            # carry a parent_session_id but were spawned while the parent was
            # still live — i.e., started_at < parent.ended_at).
            where_clauses.append(
                "(s.parent_session_id IS NULL"
                " OR EXISTS (SELECT 1 FROM sessions p"
                "            WHERE p.id = s.parent_session_id"
                "            AND p.end_reason = 'branched'"
                "            AND s.started_at >= p.ended_at))"
            )

        if source:
            where_clauses.append("s.source = ?")
            params.append(source)
        if exclude_sources:
            placeholders = ",".join("?" for _ in exclude_sources)
            where_clauses.append(f"s.source NOT IN ({placeholders})")
            params.extend(exclude_sources)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        if order_by_last_active:
            # Compute effective_last_active by walking each surfaced session's
            # compression-continuation chain forward in SQL and taking the MAX
            # timestamp across the chain. This lets us ORDER BY + LIMIT at SQL
            # level instead of fetching every row and sorting in Python, while
            # still surfacing old compression roots whose live tip is fresh.
            #
            # The CTE seeds from rows the outer WHERE admits (roots + branch
            # children), then recursively joins forward through
            # compression-continuation edges using the same criteria as
            # get_compression_tip (parent.end_reason='compression' AND
            # child.started_at >= parent.ended_at).
            keyset_sql = ""
            keyset_params: List[Any] = []
            if cursor_key is not None:
                effective_sort_expr = "COALESCE(cm.effective_last_active, s.started_at)"
                keyset_predicate = (
                    f"({effective_sort_expr} < ?"
                    f" OR ({effective_sort_expr} = ?"
                    " AND (s.started_at < ?"
                    " OR (s.started_at = ? AND s.id < ?))))"
                )
                keyset_sql = (" AND " if where_clauses else " WHERE ") + keyset_predicate
                keyset_params = [
                    cursor_key["last_active"],
                    cursor_key["last_active"],
                    cursor_key["started_at"],
                    cursor_key["started_at"],
                    cursor_key["id"],
                ]
            query = f"""
                WITH RECURSIVE chain(root_id, cur_id) AS (
                    SELECT s.id, s.id FROM sessions s {where_sql}
                    UNION ALL
                    SELECT c.root_id, child.id
                    FROM chain c
                    JOIN sessions parent ON parent.id = c.cur_id
                    JOIN sessions child ON child.parent_session_id = c.cur_id
                    WHERE parent.end_reason = 'compression'
                      AND child.started_at >= parent.ended_at
                ),
                chain_max AS (
                    SELECT
                        root_id,
                        MAX(COALESCE(
                            msg_ts.last_ts,
                            (SELECT started_at FROM sessions ss WHERE ss.id = cur_id)
                        )) AS effective_last_active
                    FROM chain
                    LEFT JOIN (
                        SELECT session_id, MAX(timestamp) AS last_ts
                        FROM messages GROUP BY session_id
                    ) msg_ts ON msg_ts.session_id = chain.cur_id
                    GROUP BY root_id
                )
                SELECT s.*,
                    COALESCE(first_msg.first_user_text, '') AS _preview_raw,
                    COALESCE(msg.last_ts, s.started_at) AS last_active,
                    COALESCE(cm.effective_last_active, s.started_at) AS _effective_last_active
                FROM sessions s
                LEFT JOIN chain_max cm ON cm.root_id = s.id
                LEFT JOIN (
                    SELECT session_id, first_user_text
                    FROM (
                        SELECT session_id,
                               SUBSTR(REPLACE(REPLACE(content, X'0A', ' '), X'0D', ' '), 1, 63) AS first_user_text,
                               ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY timestamp, id) AS rn
                        FROM messages
                        WHERE role = 'user' AND content IS NOT NULL
                    )
                    WHERE rn = 1
                ) first_msg ON first_msg.session_id = s.id
                LEFT JOIN (
                    SELECT session_id, MAX(timestamp) AS last_ts
                    FROM messages GROUP BY session_id
                ) msg ON msg.session_id = s.id
                {where_sql}{keyset_sql}
                ORDER BY _effective_last_active DESC, s.started_at DESC, s.id DESC
                LIMIT ? OFFSET ?
            """
            # WHERE params apply twice (CTE seed + outer select); the outer
            # keyset predicate applies only after chain_max has been computed.
            params = params + params + keyset_params + [limit + 1, offset]
        else:
            keyset_sql = ""
            keyset_params = []
            if cursor_key is not None:
                keyset_predicate = (
                    "(s.started_at < ?"
                    " OR (s.started_at = ? AND s.id < ?))"
                )
                keyset_sql = (" AND " if where_clauses else " WHERE ") + keyset_predicate
                keyset_params = [
                    cursor_key["started_at"],
                    cursor_key["started_at"],
                    cursor_key["id"],
                ]
            query = f"""
                SELECT s.*,
                    COALESCE(first_msg.first_user_text, '') AS _preview_raw,
                    COALESCE(msg.last_ts, s.started_at) AS last_active
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id, first_user_text
                    FROM (
                        SELECT session_id,
                               SUBSTR(REPLACE(REPLACE(content, X'0A', ' '), X'0D', ' '), 1, 63) AS first_user_text,
                               ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY timestamp, id) AS rn
                        FROM messages
                        WHERE role = 'user' AND content IS NOT NULL
                    )
                    WHERE rn = 1
                ) first_msg ON first_msg.session_id = s.id
                LEFT JOIN (
                    SELECT session_id, MAX(timestamp) AS last_ts
                    FROM messages GROUP BY session_id
                ) msg ON msg.session_id = s.id
                {where_sql}{keyset_sql}
                ORDER BY s.started_at DESC, s.id DESC
                LIMIT ? OFFSET ?
            """
            params.extend(keyset_params + [limit + 1, offset])
        cursor = self._query_conn.execute(query, params)
        rows = cursor.fetchall()
        has_more = len(rows) > limit
        if has_more:
            rows = rows[:limit]
        sessions = []
        sort_keys: List[Dict[str, Any]] = []
        for row in rows:
            s = dict(row)
            # Capture the SQL ordering key before compression-tip projection
            # replaces row fields (a root's returned id is its tip's id, but
            # the SQL sort key stays the root's id).
            effective_last_active = s.pop("_effective_last_active", None)
            if order_by_last_active:
                sort_keys.append({
                    "last_active": float(
                        effective_last_active
                        if effective_last_active is not None
                        else (s.get("started_at") or 0.0)
                    ),
                    "started_at": float(s.get("started_at") or 0.0),
                    "id": str(s.get("id") or ""),
                })
            else:
                sort_keys.append({
                    "started_at": float(s.get("started_at") or 0.0),
                    "id": str(s.get("id") or ""),
                })
            # Build the preview from the raw substring
            raw = s.pop("_preview_raw", "").strip()
            if raw:
                text = raw[:60]
                s["preview"] = text + ("..." if len(raw) > 60 else "")
            else:
                s["preview"] = ""
            sessions.append(s)

        # Project compression roots to their tips — batched.
        # Each compression session previously triggered get_compression_tip()
        # (now 1 CTE query) + _get_session_rich_row() (1 query + 2 subqueries).
        # Batch the rich-row fetches into a single query for all tip IDs.
        if project_compression_tips and not include_children:
            # First pass: resolve tips and collect needed tip IDs
            tip_targets: dict[str, str] = {}  # root_id -> tip_id
            for s in sessions:
                if s.get("end_reason") == "compression":
                    tip_id = self.get_compression_tip(s["id"])
                    if tip_id != s["id"]:
                        tip_targets[s["id"]] = tip_id

            # Batch fetch all tip rich rows in one query
            tip_rows: dict[str, dict] = {}
            if tip_targets:
                unique_tips = list(set(tip_targets.values()))
                placeholders = ",".join("?" for _ in unique_tips)
                cursor = self._execute_read(
                    lambda conn: conn.execute(
                        f"""SELECT s.*,
                        COALESCE(
                            (SELECT SUBSTR(REPLACE(REPLACE(m.content, X'0A', ' '), X'0D', ' '), 1, 63)
                             FROM messages m WHERE m.session_id = s.id
                             AND m.role = 'user' AND m.content IS NOT NULL
                             ORDER BY m.timestamp, m.id LIMIT 1), ''
                        ) AS _preview_raw,
                        COALESCE(
                            (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                            s.started_at
                        ) AS last_active
                    FROM sessions s WHERE s.id IN ({placeholders})""",
                        unique_tips,
                    )
                )
                for row in cursor.fetchall():
                    r = dict(row)
                    raw = r.pop("_preview_raw", "").strip()
                    r["preview"] = (raw[:60] + "...") if len(raw) > 60 else raw
                    tip_rows[r["id"]] = r

            projected = []
            for s in sessions:
                tip_id = tip_targets.get(s["id"])
                if tip_id is None:
                    projected.append(s)
                    continue
                tip_row = tip_rows.get(tip_id)
                if not tip_row:
                    projected.append(s)
                    continue
                merged = dict(s)
                for key in (
                    "id", "ended_at", "end_reason", "message_count",
                    "tool_call_count", "title", "last_active", "preview",
                    "model", "system_prompt",
                ):
                    if key in tip_row:
                        merged[key] = tip_row[key]
                merged["_lineage_root_id"] = s["id"]
                projected.append(merged)
            sessions = projected

        next_cursor = None
        if has_more and sort_keys:
            key = sort_keys[-1]
            if order_by_last_active:
                next_cursor = encode_session_cursor(
                    last_active=key["last_active"],
                    started_at=key["started_at"],
                    session_id=key["id"],
                    order_by_last_active=True,
                    scope=cursor_scope,
                )
            else:
                next_cursor = encode_session_cursor(
                    last_active=None,
                    started_at=key["started_at"],
                    session_id=key["id"],
                    order_by_last_active=False,
                    scope=cursor_scope,
                )
        return sessions, has_more, next_cursor

    def _get_session_rich_row(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single session with the same enriched columns as
        ``list_sessions_rich`` (preview + last_active). Returns None if the
        session doesn't exist.
        """
        query = """
            SELECT s.*,
                COALESCE(
                    (SELECT SUBSTR(REPLACE(REPLACE(m.content, X'0A', ' '), X'0D', ' '), 1, 63)
                     FROM messages m
                     WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                     ORDER BY m.timestamp, m.id LIMIT 1),
                    ''
                ) AS _preview_raw,
                COALESCE(
                    (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                    s.started_at
                ) AS last_active
            FROM sessions s
            WHERE s.id = ?
        """
        cursor = self._conn.execute(query, (session_id,))
        row = cursor.fetchone()
        if not row:
            return None
        s = dict(row)
        raw = s.pop("_preview_raw", "").strip()
        if raw:
            text = raw[:60]
            s["preview"] = text + ("..." if len(raw) > 60 else "")
        else:
            s["preview"] = ""
        return s

    # =========================================================================
    # Message storage
    # =========================================================================

    # Sentinel prefix used to distinguish JSON-encoded structured content
    # (multimodal messages: lists of parts like text + image_url) from plain
    # string content. The NUL byte is not legal in normal text, so this
    # cannot collide with real user content.
    _CONTENT_JSON_PREFIX = "\x00json:"

    @classmethod
    def _encode_content(cls, content: Any) -> Any:
        """Serialize structured (list/dict) message content for sqlite.

        sqlite3 can only bind ``str``, ``bytes``, ``int``, ``float``, and ``None``
        to query parameters. Multimodal messages have ``content`` as a list of
        parts (``[{"type": "text", ...}, {"type": "image_url", ...}]``), which
        raises ``ProgrammingError: Error binding parameter N: type 'list' is
        not supported`` when bound directly.

        Returns the value unchanged when it's already a safe scalar, or a
        sentinel-prefixed JSON string for lists/dicts. Paired with
        :meth:`_decode_content` on read.
        """
        if content is None or isinstance(content, (str, bytes, int, float)):
            return content
        try:
            return cls._CONTENT_JSON_PREFIX + json.dumps(content)
        except (TypeError, ValueError):
            # Last-resort fallback: stringify so persistence never fails.
            return str(content)

    @classmethod
    def _decode_content(cls, content: Any) -> Any:
        """Reverse :meth:`_encode_content`; returns scalars unchanged."""
        if isinstance(content, str) and content.startswith(cls._CONTENT_JSON_PREFIX):
            try:
                return json.loads(content[len(cls._CONTENT_JSON_PREFIX):])
            except (json.JSONDecodeError, TypeError):
                logger.warning(
                    "Failed to decode JSON-encoded message content; "
                    "returning raw string"
                )
                return content
        return content

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str = None,
        tool_name: str = None,
        tool_calls: Any = None,
        tool_call_id: str = None,
        token_count: int = None,
        finish_reason: str = None,
        reasoning: str = None,
        reasoning_content: str = None,
        reasoning_details: Any = None,
        codex_reasoning_items: Any = None,
        codex_message_items: Any = None,
        platform_message_id: str = None,
        observed: bool = False,
    ) -> int:
        """
        Append a message to a session. Returns the message row ID.

        Also increments the session's message_count (and tool_call_count
        if role is 'tool' or tool_calls is present).

        ``platform_message_id`` is the external messaging platform's own
        message ID (e.g. Telegram update_id, Yuanbao msg_id).  It is
        independent of the SQLite autoincrement primary key and is used by
        platform-specific flows like yuanbao's recall guard to redact a
        message by its platform-side identifier.
        """
        # Serialize structured fields to JSON before entering the write txn
        reasoning_details_json = (
            json.dumps(reasoning_details)
            if reasoning_details else None
        )
        codex_items_json = (
            json.dumps(codex_reasoning_items)
            if codex_reasoning_items else None
        )
        codex_message_items_json = (
            json.dumps(codex_message_items)
            if codex_message_items else None
        )
        tool_calls_json = json.dumps(tool_calls) if tool_calls else None
        # Multimodal content (list of parts) must be JSON-encoded: sqlite3
        # cannot bind list/dict parameters directly.
        stored_content = self._encode_content(content)

        # Pre-compute tool call count
        num_tool_calls = 0
        if tool_calls is not None:
            num_tool_calls = len(tool_calls) if isinstance(tool_calls, list) else 1

        # ── Rust fast path (Stage 1d): direct method, no Python callback ──
        rust = self._rust_backend()
        if rust is not None:
            # Convert bytes content to str (PyO3 can't bind bytes to &str)
            if isinstance(stored_content, bytes):
                stored_content = stored_content.decode("utf-8", errors="replace")
            return rust.append_message(
                session_id, role, stored_content, tool_call_id,
                tool_calls_json, tool_name, time.time(), token_count,
                finish_reason, reasoning, reasoning_content,
                reasoning_details_json, codex_items_json,
                codex_message_items_json, platform_message_id,
                observed, num_tool_calls,
            )

        # ── Python fallback ──────────────────────────────────────────────
        def _do(conn):
            cursor = conn.execute(
                """INSERT INTO messages (session_id, role, content, tool_call_id,
                   tool_calls, tool_name, timestamp, token_count, finish_reason,
                   reasoning, reasoning_content, reasoning_details, codex_reasoning_items,
                   codex_message_items, platform_message_id, observed)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    role,
                    stored_content,
                    tool_call_id,
                    tool_calls_json,
                    tool_name,
                    time.time(),
                    token_count,
                    finish_reason,
                    reasoning,
                    reasoning_content,
                    reasoning_details_json,
                    codex_items_json,
                    codex_message_items_json,
                    platform_message_id,
                    1 if observed else 0,
                ),
            )
            msg_id = cursor.lastrowid

            # Update counters
            if num_tool_calls > 0:
                conn.execute(
                    """UPDATE sessions SET message_count = message_count + 1,
                       tool_call_count = tool_call_count + ? WHERE id = ?""",
                    (num_tool_calls, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET message_count = message_count + 1 WHERE id = ?",
                    (session_id,),
                )
            return msg_id

        return self._execute_write(_do)

    def replace_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        """Atomically replace every message for a session.

        Used by transcript-rewrite flows such as /retry, /undo, and /compress.
        The delete + reinsert sequence must commit as one transaction so a
        mid-rewrite failure does not leave SQLite with a partial transcript.
        """

        # ── Rust fast path (Stage 1f): batch insert in Rust ──────────────
        rust = self._rust_backend()
        if rust is not None:
            # Pre-compute all values outside the transaction
            now_ts = time.time()
            roles: list = []
            contents: list = []
            tool_call_ids: list = []
            tool_calls_jsons: list = []
            tool_names: list = []
            timestamps: list = []
            token_counts: list = []
            finish_reasons: list = []
            reasonings: list = []
            reasoning_contents: list = []
            reasoning_details_jsons: list = []
            codex_items_jsons: list = []
            codex_message_items_jsons: list = []
            platform_msg_ids: list = []
            observed_flags: list = []
            num_tool_calls: list = []

            for msg in messages:
                role = msg.get("role", "unknown")
                tool_calls = msg.get("tool_calls")
                ntc = 0
                if tool_calls is not None:
                    ntc = len(tool_calls) if isinstance(tool_calls, list) else 1
                reasoning_details = msg.get("reasoning_details") if role == "assistant" else None
                codex_reasoning_items = (
                    msg.get("codex_reasoning_items") if role == "assistant" else None
                )
                codex_message_items = (
                    msg.get("codex_message_items") if role == "assistant" else None
                )

                roles.append(role)
                c = self._encode_content(msg.get("content"))
                if isinstance(c, bytes):
                    c = c.decode("utf-8", errors="replace")
                contents.append(c)
                tool_call_ids.append(msg.get("tool_call_id"))
                tool_calls_jsons.append(json.dumps(tool_calls) if tool_calls else None)
                tool_names.append(msg.get("tool_name"))
                timestamps.append(now_ts)
                token_counts.append(msg.get("token_count"))
                finish_reasons.append(msg.get("finish_reason"))
                reasonings.append(msg.get("reasoning") if role == "assistant" else None)
                reasoning_contents.append(msg.get("reasoning_content") if role == "assistant" else None)
                reasoning_details_jsons.append(json.dumps(reasoning_details) if reasoning_details else None)
                codex_items_jsons.append(json.dumps(codex_reasoning_items) if codex_reasoning_items else None)
                codex_message_items_jsons.append(json.dumps(codex_message_items) if codex_message_items else None)
                platform_msg_ids.append(msg.get("platform_message_id") or msg.get("message_id"))
                observed_flags.append(1 if msg.get("observed") else 0)
                num_tool_calls.append(ntc)
                now_ts += 1e-6

            return rust.replace_messages(
                session_id, roles, contents, tool_call_ids, tool_calls_jsons,
                tool_names, timestamps, token_counts, finish_reasons, reasonings,
                reasoning_contents, reasoning_details_jsons, codex_items_jsons,
                codex_message_items_jsons, platform_msg_ids, observed_flags,
                num_tool_calls,
            )

        # ── Python fallback ──────────────────────────────────────────────
        def _do(conn):
            conn.execute(
                "DELETE FROM messages WHERE session_id = ?", (session_id,)
            )
            conn.execute(
                "UPDATE sessions SET message_count = 0, tool_call_count = 0 WHERE id = ?",
                (session_id,),
            )

            now_ts = time.time()
            total_messages = 0
            total_tool_calls = 0
            for msg in messages:
                role = msg.get("role", "unknown")
                tool_calls = msg.get("tool_calls")
                reasoning_details = msg.get("reasoning_details") if role == "assistant" else None
                codex_reasoning_items = (
                    msg.get("codex_reasoning_items") if role == "assistant" else None
                )
                codex_message_items = (
                    msg.get("codex_message_items") if role == "assistant" else None
                )

                reasoning_details_json = (
                    json.dumps(reasoning_details) if reasoning_details else None
                )
                codex_items_json = (
                    json.dumps(codex_reasoning_items) if codex_reasoning_items else None
                )
                codex_message_items_json = (
                    json.dumps(codex_message_items) if codex_message_items else None
                )
                tool_calls_json = json.dumps(tool_calls) if tool_calls else None
                platform_msg_id = (
                    msg.get("platform_message_id") or msg.get("message_id")
                )

                conn.execute(
                    """INSERT INTO messages (session_id, role, content, tool_call_id,
                       tool_calls, tool_name, timestamp, token_count, finish_reason,
                       reasoning, reasoning_content, reasoning_details, codex_reasoning_items,
                       codex_message_items, platform_message_id, observed)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        session_id,
                        role,
                        self._encode_content(msg.get("content")),
                        msg.get("tool_call_id"),
                        tool_calls_json,
                        msg.get("tool_name"),
                        now_ts,
                        msg.get("token_count"),
                        msg.get("finish_reason"),
                        msg.get("reasoning") if role == "assistant" else None,
                        msg.get("reasoning_content") if role == "assistant" else None,
                        reasoning_details_json,
                        codex_items_json,
                        codex_message_items_json,
                        platform_msg_id,
                        1 if msg.get("observed") else 0,
                    ),
                )
                total_messages += 1
                if tool_calls is not None:
                    total_tool_calls += (
                        len(tool_calls) if isinstance(tool_calls, list) else 1
                    )
                now_ts += 1e-6

            conn.execute(
                "UPDATE sessions SET message_count = ?, tool_call_count = ? WHERE id = ?",
                (total_messages, total_tool_calls, session_id),
            )

        self._execute_write(_do)

    # ── Tool dispatch attempts (R-04) ────────────────────────────────

    def record_tool_attempt(
        self,
        session_id: str,
        tool_call_id: Optional[str],
        tool_name: str,
        *,
        attempt_id: Optional[str] = None,
        started_at: Optional[float] = None,
    ) -> Optional[str]:
        """Persist that a tool handler is about to start.

        Must be called before the handler runs.  A row left in ``started``
        state (no matching :meth:`complete_tool_attempt`), or a ``finished``
        row whose result was never committed (see :meth:`commit_tool_attempts`),
        means the process stopped before the tool result was durably persisted;
        callers must surface that as an unknown outcome instead of suggesting
        a blind retry.
        """
        if not session_id:
            return None
        attempt_id = attempt_id or uuid.uuid4().hex
        started_at = time.time() if started_at is None else float(started_at)

        def _do(conn):
            conn.execute(
                "INSERT INTO tool_attempts "
                "(attempt_id, session_id, tool_call_id, tool_name, status, started_at) "
                "VALUES (?, ?, ?, ?, 'started', ?)",
                (attempt_id, session_id, tool_call_id, tool_name, started_at),
            )

        self._execute_write(_do)
        return attempt_id

    def complete_tool_attempt(
        self,
        attempt_id: str,
        *,
        outcome: Optional[str] = None,
        finished_at: Optional[float] = None,
        committed: bool = True,
    ) -> bool:
        """Mark a previously recorded attempt finished (idempotent).

        ``committed=True`` (the default) also records that the tool result is
        durably persisted (``result_committed_at``).  Callers that finish the
        attempt before persisting the result pass ``committed=False``; the row
        stays unresolved until :meth:`commit_tool_attempts` marks it committed.
        Only rows still in ``started`` state transition, so repeat calls are
        no-ops.
        """
        if not attempt_id:
            return False
        finished_at = time.time() if finished_at is None else float(finished_at)
        result_committed_at = finished_at if committed else None

        def _do(conn):
            cur = conn.execute(
                "UPDATE tool_attempts SET status = 'finished', outcome = ?, "
                "finished_at = ?, result_committed_at = ? "
                "WHERE attempt_id = ? AND status = 'started'",
                (outcome, finished_at, result_committed_at, attempt_id),
            )
            return cur.rowcount > 0

        return bool(self._execute_write(_do))

    def commit_tool_attempts(self, attempt_ids: List[str]) -> int:
        """Mark finished-but-uncommitted attempts as result-committed.

        Called once the corresponding tool result messages have been durably
        persisted.  Only ``finished`` rows with ``result_committed_at IS NULL``
        transition; returns the number of rows updated.
        """
        ids = list(dict.fromkeys(str(a) for a in (attempt_ids or []) if a))
        if not ids:
            return 0
        now = time.time()

        def _do(conn):
            updated = 0
            # Chunk to stay well below SQLite's bound-parameter limit.
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"UPDATE tool_attempts SET result_committed_at = ? "
                    f"WHERE attempt_id IN ({placeholders}) "
                    "AND status = 'finished' AND result_committed_at IS NULL",
                    [now, *chunk],
                )
                updated += cur.rowcount
            return updated

        return int(self._execute_write(_do) or 0)

    def list_unresolved_tool_attempts(
        self,
        session_id: str,
        *,
        only_unnotified: bool = True,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Return attempts whose outcome is still unknown for this session.

        Includes rows that are still ``started`` as well as rows marked
        ``finished`` before their result was committed
        (``result_committed_at IS NULL``).
        """
        if not session_id:
            return []
        try:
            limit = max(1, int(limit))
        except (TypeError, ValueError):
            limit = 20
        sql = (
            "SELECT attempt_id, session_id, tool_call_id, tool_name, status, "
            "outcome, started_at, finished_at, result_committed_at, notified_at "
            "FROM tool_attempts WHERE session_id = ? "
            "AND (status = 'started' "
            "OR (status = 'finished' AND result_committed_at IS NULL))"
        )
        if only_unnotified:
            sql += " AND notified_at IS NULL"
        sql += " ORDER BY started_at, attempt_id LIMIT ?"

        def _do(conn):
            rows = conn.execute(sql, (session_id, limit)).fetchall()
            return [dict(row) for row in rows]

        return self._execute_read(_do)

    def mark_tool_attempts_notified(self, attempt_ids: List[str]) -> int:
        """Record that unresolved attempts were shown in a resume notice."""
        ids = [str(a) for a in attempt_ids if a]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        now = time.time()

        def _do(conn):
            cur = conn.execute(
                f"UPDATE tool_attempts SET notified_at = ? "
                f"WHERE attempt_id IN ({placeholders}) AND notified_at IS NULL",
                [now, *ids],
            )
            return cur.rowcount

        return int(self._execute_write(_do) or 0)

    def prune_tool_attempts(self, older_than_days: float = 30) -> int:
        """Delete old tool-attempt rows while preserving unresolved evidence.

        Retention policy:

        * Committed ``finished`` rows older than *older_than_days* are deleted
          (age taken from ``result_committed_at``/``finished_at``/``started_at``).
        * Unnotified unresolved rows (``started`` or finished-uncommitted) are
          retained indefinitely — they are the durable "outcome unknown" signal
          consumed by the resume notice.
        * Already-notified unresolved rows are retained for twice as long as
          committed history (measured from the attempt's finished/started
          time), then pruned so abandoned sessions cannot grow the table
          forever.  ``notified_at`` marks eligibility, not the age anchor, so
          freshly-notified old crashes still age out.

        Returns the number of attempt rows deleted.
        """
        if (
            isinstance(older_than_days, bool)
            or not isinstance(older_than_days, (int, float))
            or not math.isfinite(float(older_than_days))
            or older_than_days < 0
        ):
            raise ValueError("older_than_days must be a non-negative number")
        now = time.time()
        cutoff = now - float(older_than_days) * 86400
        unresolved_cutoff = now - float(older_than_days) * 2 * 86400

        def _do(conn):
            committed_deleted = conn.execute(
                "DELETE FROM tool_attempts "
                "WHERE status = 'finished' "
                "AND result_committed_at IS NOT NULL "
                "AND COALESCE(result_committed_at, finished_at, started_at) < ?",
                (cutoff,),
            ).rowcount
            notified_deleted = conn.execute(
                "DELETE FROM tool_attempts "
                "WHERE notified_at IS NOT NULL "
                "AND (status = 'started' "
                "     OR (status = 'finished' AND result_committed_at IS NULL)) "
                "AND COALESCE(finished_at, started_at) < ?",
                (unresolved_cutoff,),
            ).rowcount
            return int(committed_deleted or 0) + int(notified_deleted or 0)

        return int(self._execute_write(_do) or 0)

    @classmethod
    def _message_row_to_dict(cls, row: Any) -> Dict[str, Any]:
        """Deserialize one message row and attach its stable ``message_uid``.

        ``message_uid`` is derived from the persisted autoincrement row id, so
        it stays identical across reads while the row exists (including across
        compression chains, which keep the original rows intact).
        """
        msg = dict(row)
        if "content" in msg:
            msg["content"] = cls._decode_content(msg["content"])
        if msg.get("tool_calls"):
            try:
                msg["tool_calls"] = json.loads(msg["tool_calls"])
            except (json.JSONDecodeError, TypeError):
                logger.warning(
                    "Failed to deserialize tool_calls in message read, falling back to []"
                )
                msg["tool_calls"] = []
        row_id = msg.get("id")
        if row_id is not None:
            msg["message_uid"] = str(row_id)
        return msg

    def get_messages(self, session_id: str) -> List[Dict[str, Any]]:
        """Load all messages for a session, ordered by insertion order.

        Every message dict carries a stable ``message_uid`` (the persisted row
        id as a string).  Ordering and the full-history behaviour are unchanged
        for existing callers.
        """
        cursor = self._execute_read(
            lambda conn: conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY id",
                (session_id,),
            )
        )
        return [self._message_row_to_dict(row) for row in cursor.fetchall()]

    def get_messages_page(
        self,
        session_id: str,
        *,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return a stable, id-ordered page of messages for *session_id* (R-07).

        Without any paging argument this returns every message — exactly the
        legacy :meth:`get_messages` result — plus ``has_more=False`` and
        ``next_cursor=None``.  When *limit* and/or *cursor* / *after_id* are
        supplied, rows are read with ``ORDER BY id`` after the cursor position
        and a window of at most *limit* messages is returned.

        ``next_cursor`` is an opaque string pointing just past the last message
        of the page; it is ``None`` when there are no more rows.  A corrupt or
        cross-endpoint cursor, a cursor bound to another session, a non-positive
        limit, an out-of-range ``after_id``, or supplying both ``cursor`` and
        ``after_id`` raise ``ValueError``.
        """
        if limit is not None and (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > MESSAGE_MAX_AFTER_ID - 1
        ):
            raise ValueError("limit must be a positive integer")
        if after_id is not None and (
            isinstance(after_id, bool)
            or not isinstance(after_id, int)
            or after_id < 0
            or after_id > MESSAGE_MAX_AFTER_ID
        ):
            raise ValueError(
                "after_id must be an integer between 0 and "
                f"{MESSAGE_MAX_AFTER_ID}"
            )
        if cursor is not None and after_id is not None:
            raise ValueError("cursor and after_id cannot be combined")
        if cursor is not None:
            after_id = decode_message_cursor(
                cursor, expected_session_id=session_id
            )

        if limit is None and after_id is None:
            messages = self.get_messages(session_id)
            return {
                "messages": messages,
                "has_more": False,
                "next_cursor": None,
                "limit": None,
            }

        sql = "SELECT * FROM messages WHERE session_id = ?"
        params: List[Any] = [session_id]
        if after_id is not None:
            sql += " AND id > ?"
            params.append(after_id)
        sql += " ORDER BY id"
        if limit is not None:
            # Fetch one extra row to compute has_more without a second query.
            sql += " LIMIT ?"
            params.append(limit + 1)

        rows = self._execute_read(
            lambda conn: conn.execute(sql, tuple(params))
        ).fetchall()
        has_more = bool(limit is not None and len(rows) > limit)
        if has_more:
            rows = rows[:limit]
        messages = [self._message_row_to_dict(row) for row in rows]
        next_cursor = None
        if has_more and messages:
            next_cursor = encode_message_cursor(
                messages[-1]["id"], session_id=session_id
            )
        return {
            "messages": messages,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "limit": limit,
        }

    def get_messages_around(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
    ) -> Dict[str, Any]:
        """Load a window of messages anchored on a specific message id.

        Returns a dict with:
          - ``window``: up to ``window`` messages before the anchor, the anchor
            itself, and up to ``window`` messages after, ordered by id ascending.
          - ``messages_before``: count of messages strictly before the anchor
            still in the session (== window unless we hit the start).
          - ``messages_after``: count of messages strictly after the anchor
            still in the session (== window unless we hit the end).

        Used by ``session_search`` for both the discovery shape (anchored on the
        FTS5 match) and the scroll shape (anchored on any message id). The
        ``messages_before`` / ``messages_after`` counts let the caller detect
        session boundaries: when either is less than ``window``, the agent has
        reached one end of the session.

        Returns an empty window when ``around_message_id`` is not a real id in
        ``session_id`` — callers decide how to surface that.
        """
        if window < 0:
            window = 0
        # Confirm the anchor exists in this session.
        anchor_exists = self._conn.execute(
            "SELECT 1 FROM messages WHERE id = ? AND session_id = ? LIMIT 1",
            (around_message_id, session_id),
        ).fetchone()
        if not anchor_exists:
            return {"window": [], "messages_before": 0, "messages_after": 0}

        # Two queries: anchor + before (DESC, take window+1), and after
        # (ASC, take window). Final order is id ASC.
        before_rows = self._conn.execute(
            "SELECT * FROM messages "
            "WHERE session_id = ? AND id <= ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, around_message_id, window + 1),
        ).fetchall()
        after_rows = self._conn.execute(
            "SELECT * FROM messages "
            "WHERE session_id = ? AND id > ? "
            "ORDER BY id ASC LIMIT ?",
            (session_id, around_message_id, window),
        ).fetchall()

        # before_rows is DESC; reverse so it's ASC, then concatenate after_rows.
        rows = list(reversed(before_rows)) + list(after_rows)
        result = []
        for row in rows:
            msg = dict(row)
            if "content" in msg:
                msg["content"] = self._decode_content(msg["content"])
            if msg.get("tool_calls"):
                try:
                    msg["tool_calls"] = json.loads(msg["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    logger.warning(
                        "Failed to deserialize tool_calls in get_messages_around, falling back to []"
                    )
                    msg["tool_calls"] = []
            result.append(msg)

        # before_rows includes the anchor itself; subtract 1 for the count of
        # messages strictly before the anchor in the returned slice.
        messages_before = max(0, len(before_rows) - 1)
        messages_after = len(after_rows)
        return {
            "window": result,
            "messages_before": messages_before,
            "messages_after": messages_after,
        }

    def get_anchored_view(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
        bookend: int = 3,
        keep_roles: Optional[Tuple[str, ...]] = ("user", "assistant"),
    ) -> Dict[str, Any]:
        """Return an anchored window plus session bookends.

        Built on top of ``get_messages_around``. Three slices:

          - ``window``: messages immediately surrounding the anchor. Filtered
            to ``keep_roles`` (tool-response noise dropped by default), EXCEPT
            the anchor itself is always preserved regardless of role.
          - ``bookend_start``: first ``bookend`` user/assistant messages of the
            session — but only those whose id is strictly before the window's
            first message id. Empty when the window already overlaps the
            session head. Empty-content messages (tool-call-only assistant
            turns) are skipped so they don't crowd out actual prose openings.
          - ``bookend_end``: last ``bookend`` user/assistant messages of the
            session, same non-overlap rule at the tail.

        Bookends let an FTS5 hit anywhere in a long session yield the goal
        (opening) and the resolution (closing) on a single call — without
        loading the whole transcript.

        Returns ``{"window": [], "messages_before": 0, "messages_after": 0,
        "bookend_start": [], "bookend_end": []}`` when the anchor isn't in
        the session.

        ``keep_roles=None`` disables role filtering (raw window + raw
        bookends).
        """
        if bookend < 0:
            bookend = 0

        # Reuse the primitive — handles anchor-existence, content decoding,
        # tool_calls deserialisation, and boundary counts.
        primitive = self.get_messages_around(
            session_id, around_message_id, window=window
        )
        window_rows = primitive["window"]
        if not window_rows:
            return {
                "window": [],
                "messages_before": 0,
                "messages_after": 0,
                "bookend_start": [],
                "bookend_end": [],
            }

        # Apply role filter to the window, but never drop the anchor itself.
        if keep_roles is not None:
            keep_set = set(keep_roles)
            filtered_window = [
                m for m in window_rows
                if m.get("id") == around_message_id or m.get("role") in keep_set
            ]
        else:
            filtered_window = window_rows

        window_min_id = window_rows[0]["id"]
        window_max_id = window_rows[-1]["id"]

        # Fetch bookends only when there's room outside the window. SQL filters
        # by id range, role, and non-empty content — tool-call-only assistant
        # turns (content='' with tool_calls populated) are excluded so they
        # don't crowd out actual prose openings/closings.
        bookend_start_rows: List[Any] = []
        bookend_end_rows: List[Any] = []
        if bookend > 0:
            role_clause = ""
            role_params: list = []
            if keep_roles is not None:
                role_placeholders = ",".join("?" for _ in keep_roles)
                role_clause = f" AND role IN ({role_placeholders})"
                role_params = list(keep_roles)

            bookend_start_rows = self._conn.execute(
                f"SELECT * FROM messages "
                f"WHERE session_id = ? AND id < ?{role_clause} "
                f"AND length(content) > 0 "
                f"ORDER BY id ASC LIMIT ?",
                (session_id, window_min_id, *role_params, bookend),
            ).fetchall()

            bookend_end_rows = self._conn.execute(
                f"SELECT * FROM messages "
                f"WHERE session_id = ? AND id > ?{role_clause} "
                f"AND length(content) > 0 "
                f"ORDER BY id DESC LIMIT ?",
                (session_id, window_max_id, *role_params, bookend),
            ).fetchall()
            # End rows came back DESC for the LIMIT cap; flip to ASC.
            bookend_end_rows = list(reversed(bookend_end_rows))

        def _hydrate(row) -> Dict[str, Any]:
            msg = dict(row)
            if "content" in msg:
                msg["content"] = self._decode_content(msg["content"])
            if msg.get("tool_calls"):
                try:
                    msg["tool_calls"] = json.loads(msg["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    logger.warning(
                        "Failed to deserialize tool_calls in get_anchored_view, falling back to []"
                    )
                    msg["tool_calls"] = []
            return msg

        return {
            "window": filtered_window,
            "messages_before": primitive["messages_before"],
            "messages_after": primitive["messages_after"],
            "bookend_start": [_hydrate(r) for r in bookend_start_rows],
            "bookend_end": [_hydrate(r) for r in bookend_end_rows],
        }

    def resolve_resume_session_id(self, session_id: str) -> str:
        """Redirect a resume target to the descendant session that holds the messages.

        Context compression ends the current session and forks a new child session
        (linked via ``parent_session_id``). The flush cursor is reset, so the
        child is where new messages actually land — the parent ends up with
        ``message_count = 0`` rows unless messages had already been flushed to
        it before compression. See #15000.

        This helper walks ``parent_session_id`` forward from ``session_id`` and
        returns the first descendant in the chain that has at least one message
        row. If the original session already has messages, or no descendant
        has any, the original ``session_id`` is returned unchanged.

        The chain is always walked via the child whose ``started_at`` is
        latest; that matches the single-chain shape that compression creates.
        A depth cap (32) guards against accidental loops in malformed data.
        """
        if not session_id:
            return session_id

        # If this session already has messages, nothing to redirect.
        try:
            row = self._conn.execute(
                "SELECT 1 FROM messages WHERE session_id = ? LIMIT 1",
                (session_id,),
            ).fetchone()
        except Exception:
            return session_id
        if row is not None:
            return session_id

        # Walk descendants: at each step, pick the most-recently-started
            # child session; stop once we find one with messages.
        current = session_id
        seen = {current}
        for _ in range(32):
            try:
                child_row = self._conn.execute(
                    "SELECT id FROM sessions "
                    "WHERE parent_session_id = ? "
                    "ORDER BY started_at DESC, id DESC LIMIT 1",
                    (current,),
                ).fetchone()
            except Exception:
                return session_id
            if child_row is None:
                return session_id
            child_id = child_row["id"] if hasattr(child_row, "keys") else child_row[0]
            if not child_id or child_id in seen:
                return session_id
            seen.add(child_id)
            try:
                msg_row = self._conn.execute(
                    "SELECT 1 FROM messages WHERE session_id = ? LIMIT 1",
                    (child_id,),
                ).fetchone()
            except Exception:
                return session_id
            if msg_row is not None:
                return child_id
            current = child_id
        return session_id

    def get_messages_as_conversation(
        self, session_id: str, include_ancestors: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Load messages in the OpenAI conversation format (role + content dicts).
        Used by the gateway to restore conversation history.
        """
        session_ids = [session_id]
        if include_ancestors:
            session_ids = self._session_lineage_root_to_tip(session_id)

        placeholders = ",".join("?" for _ in session_ids)
        rows = self._conn.execute(
            "SELECT role, content, tool_call_id, tool_calls, tool_name, "
            "finish_reason, reasoning, reasoning_content, reasoning_details, "
            "codex_reasoning_items, codex_message_items, platform_message_id, observed "
            f"FROM messages WHERE session_id IN ({placeholders}) ORDER BY id",
            tuple(session_ids),
        ).fetchall()

        messages = []
        for row in rows:
            content = self._decode_content(row["content"])
            if row["role"] in {"user", "assistant"} and isinstance(content, str):
                content = sanitize_context(content).strip()
            msg = {"role": row["role"], "content": content}
            if row["tool_call_id"]:
                msg["tool_call_id"] = row["tool_call_id"]
            if row["tool_name"]:
                msg["tool_name"] = row["tool_name"]
            if row["tool_calls"]:
                try:
                    msg["tool_calls"] = json.loads(row["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    logger.warning("Failed to deserialize tool_calls in conversation replay, falling back to []")
                    msg["tool_calls"] = []
            # Surface the platform-side message id (e.g. yuanbao msg_id,
            # telegram update_id) so platform-specific flows like recall
            # can match by external identifier instead of having to fall
            # back to content-match heuristics.  Exposed as ``message_id``
            # for backward compatibility with the JSONL transcript shape.
            if row["platform_message_id"]:
                msg["message_id"] = row["platform_message_id"]
            if row["observed"]:
                msg["observed"] = True
            # Restore reasoning fields on assistant messages so providers
            # that replay reasoning (OpenRouter, OpenAI, OntoWeb) receive
            # coherent multi-turn reasoning context.
            if row["role"] == "assistant":
                if row["finish_reason"]:
                    msg["finish_reason"] = row["finish_reason"]
                if row["reasoning"]:
                    msg["reasoning"] = row["reasoning"]
                if row["reasoning_content"] is not None:
                    msg["reasoning_content"] = row["reasoning_content"]
                if row["reasoning_details"]:
                    try:
                        msg["reasoning_details"] = json.loads(row["reasoning_details"])
                    except (json.JSONDecodeError, TypeError):
                        logger.warning("Failed to deserialize reasoning_details, falling back to None")
                        msg["reasoning_details"] = None
                if row["codex_reasoning_items"]:
                    try:
                        msg["codex_reasoning_items"] = json.loads(row["codex_reasoning_items"])
                    except (json.JSONDecodeError, TypeError):
                        logger.warning("Failed to deserialize codex_reasoning_items, falling back to None")
                        msg["codex_reasoning_items"] = None
                if row["codex_message_items"]:
                    try:
                        msg["codex_message_items"] = json.loads(row["codex_message_items"])
                    except (json.JSONDecodeError, TypeError):
                        logger.warning("Failed to deserialize codex_message_items, falling back to None")
                        msg["codex_message_items"] = None
            if include_ancestors and self._is_duplicate_replayed_user_message(messages, msg):
                continue
            messages.append(msg)
        return messages

    def _session_lineage_root_to_tip(self, session_id: str) -> List[str]:
        if not session_id:
            return [session_id]

        chain = []
        current = session_id
        seen = set()
        for _ in range(100):
            if not current or current in seen:
                break
            seen.add(current)
            chain.append(current)
            row = self._conn.execute(
                "SELECT parent_session_id FROM sessions WHERE id = ?",
                (current,),
            ).fetchone()
            if row is None:
                break
            current = row["parent_session_id"] if hasattr(row, "keys") else row[0]
        return list(reversed(chain)) or [session_id]

    @staticmethod
    def _is_duplicate_replayed_user_message(messages: List[Dict[str, Any]], msg: Dict[str, Any]) -> bool:
        """Check for duplicate user content within the current turn.

        Uses an O(1) hash-set per-turn rather than O(n) reverse scan,
        resetting when an assistant response with content/tool_calls is seen.
        """
        if msg.get("role") != "user":
            return False
        content = msg.get("content")
        if not isinstance(content, str) or not content:
            return False

        # Walk backward to find the turn boundary (last assistant with content).
        # Collect seen user-contents in a set for O(1) lookup vs the O(n) scan.
        seen: set[str] = set()
        for prev in reversed(messages):
            if prev.get("role") == "assistant" and (
                prev.get("content") or prev.get("tool_calls")
            ):
                break
            if prev.get("role") == "user":
                prev_content = prev.get("content")
                if isinstance(prev_content, str) and prev_content:
                    seen.add(prev_content)
        return content in seen

    # =========================================================================
    # Search
    # =========================================================================

    @staticmethod
    def _sanitize_fts5_query(query: str) -> str:
        """Sanitize user input for safe use in FTS5 MATCH queries.

        FTS5 has its own query syntax where characters like ``"``, ``(``, ``)``,
        ``+``, ``*``, ``{``, ``}`` and bare boolean operators (``AND``, ``OR``,
        ``NOT``) have special meaning.  Passing raw user input directly to
        MATCH can cause ``sqlite3.OperationalError``.

        Strategy:
        - Preserve properly paired quoted phrases (``"exact phrase"``)
        - Strip unmatched FTS5-special characters that would cause errors
        - Wrap unquoted hyphenated and dotted terms in quotes so FTS5
          matches them as exact phrases instead of splitting on the
          hyphen/dot (e.g. ``chat-send``, ``P2.2``, ``my-app.config.ts``)
        """
        # Step 1: Extract balanced double-quoted phrases and protect them
        # from further processing via numbered placeholders.
        _quoted_parts: list = []

        def _preserve_quoted(m: re.Match) -> str:
            _quoted_parts.append(m.group(0))
            return f"\x00Q{len(_quoted_parts) - 1}\x00"

        sanitized = re.sub(r'"[^"]*"', _preserve_quoted, query)

        # Step 2: Strip remaining (unmatched) FTS5-special characters
        sanitized = re.sub(r'[+{}()\"^]', " ", sanitized)

        # Step 3: Collapse repeated * (e.g. "***") into a single one,
        # and remove leading * (prefix-only needs at least one char before *)
        sanitized = re.sub(r"\*+", "*", sanitized)
        sanitized = re.sub(r"(^|\s)\*", r"\1", sanitized)

        # Step 4: Remove dangling boolean operators at start/end that would
        # cause syntax errors (e.g. "hello AND" or "OR world")
        sanitized = re.sub(r"(?i)^(AND|OR|NOT)\b\s*", "", sanitized.strip())
        sanitized = re.sub(r"(?i)\s+(AND|OR|NOT)\s*$", "", sanitized.strip())

        # Step 5: Wrap unquoted dotted and/or hyphenated terms in double
        # quotes.  FTS5's tokenizer splits on dots and hyphens, turning
        # ``chat-send`` into ``chat AND send`` and ``P2.2`` into ``p2 AND 2``.
        # Quoting preserves phrase semantics.  A single pass avoids the
        # double-quoting bug that would occur if dotted, hyphenated and underscored
        # patterns were applied sequentially (e.g. ``my-app.config``).
        # Atomic group prevents polynomial backtracking (ReDoS)
        sanitized = re.sub(r"\b((?>\w+(?:[._-]\w+)+))\b", r'"\1"', sanitized)

        # Step 6: Restore preserved quoted phrases
        for i, quoted in enumerate(_quoted_parts):
            sanitized = sanitized.replace(f"\x00Q{i}\x00", quoted)

        return sanitized.strip()


    @staticmethod
    def _is_cjk_codepoint(cp: int) -> bool:
        return (0x4E00 <= cp <= 0x9FFF or    # CJK Unified Ideographs
                0x3400 <= cp <= 0x4DBF or    # CJK Extension A
                0x20000 <= cp <= 0x2A6DF or  # CJK Extension B
                0x3000 <= cp <= 0x303F or    # CJK Symbols
                0x3040 <= cp <= 0x309F or    # Hiragana
                0x30A0 <= cp <= 0x30FF or    # Katakana
                0xAC00 <= cp <= 0xD7AF)      # Hangul Syllables

    @staticmethod
    def _contains_cjk(text: str) -> bool:
        """Check if text contains CJK (Chinese, Japanese, Korean) characters."""
        # rust-core tokens.rs holds the canonical CJK range table (parity-
        # tested in tests/intellect_state/test_rust_parity.py); the loop
        # below is the no-extension fallback only.
        if _rust_contains_cjk is not None:
            return _rust_contains_cjk(text)
        for ch in text:
            cp = ord(ch)
            if (0x4E00 <= cp <= 0x9FFF or    # CJK Unified Ideographs
                0x3400 <= cp <= 0x4DBF or    # CJK Extension A
                0x20000 <= cp <= 0x2A6DF or  # CJK Extension B
                0x3000 <= cp <= 0x303F or    # CJK Symbols
                0x3040 <= cp <= 0x309F or    # Hiragana
                0x30A0 <= cp <= 0x30FF or    # Katakana
                0xAC00 <= cp <= 0xD7AF):     # Hangul Syllables
                return True
        return False

    @classmethod
    def _count_cjk(cls, text: str) -> int:
        """Count CJK characters in text."""
        # Same division of labour as _contains_cjk: Rust table is canonical.
        if _rust_count_cjk is not None:
            return _rust_count_cjk(text)
        return sum(1 for ch in text if cls._is_cjk_codepoint(ord(ch)))

    def _postprocess_context_entries(self, entries: Any) -> List[Dict[str, Any]]:
        """Decode + truncate a context-window entry list into {role, content}."""
        out: List[Dict[str, Any]] = []
        for entry in entries if isinstance(entries, list) else []:
            role = entry.get("role", "") if hasattr(entry, "get") else ""
            raw = entry.get("content", "") if hasattr(entry, "get") else ""
            decoded = self._decode_content(raw)
            if isinstance(decoded, list):
                text_parts = [
                    p.get("text", "") for p in decoded
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                text = " ".join(t for t in text_parts if t).strip()
                preview = text or "[multimodal content]"
            elif isinstance(decoded, str):
                preview = decoded
            else:
                preview = ""
            out.append({"role": role, "content": preview[:200]})
        return out

    def search_messages(
        self,
        query: str,
        source_filter: List[str] = None,
        exclude_sources: List[str] = None,
        role_filter: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        sort: str = None,
    ) -> List[Dict[str, Any]]:
        """
        Full-text search across session messages using FTS5.

        Supports FTS5 query syntax:
          - Simple keywords: "docker deployment"
          - Phrases: '"exact phrase"'
          - Boolean: "docker OR kubernetes", "python NOT java"
          - Prefix: "deploy*"

        Returns matching messages with session metadata, content snippet,
        and surrounding context (1 message before and after the match).

        ``sort`` controls temporal ordering:
          - ``None`` (default): FTS5 BM25 relevance only. Time-neutral.
          - ``"newest"``: order by message timestamp DESC, then by rank.
          - ``"oldest"``: order by message timestamp ASC, then by rank.

        The short-CJK LIKE fallback already orders by timestamp DESC and
        ignores ``sort``. The trigram CJK path honours ``sort`` like the main
        FTS5 path.
        """
        if not self._fts_enabled:
            return []

        if not query or not query.strip():
            return []

        query = self._sanitize_fts5_query(query)
        if not query:
            return []

        # ── Rust fast path: non-CJK FTS5 query → delegate to Rust backend ──
        if not self._contains_cjk(query):
            rust = self._rust_backend()
            if rust is not None:
                try:
                    matches = rust.search_messages(
                        query, source_filter, exclude_sources,
                        role_filter, limit, offset, sort,
                    )
                    # The Rust search returns match rows (with full `content`)
                    # but not the `context` window the Python path attaches.
                    # Replicate the context extraction + content drop here so
                    # the return shape is identical on both paths.
                    if matches:
                        try:
                            match_ids = [m["id"] for m in matches]
                            batch = rust.get_message_context_batch(match_ids)
                            for match, ctx_list in zip(matches, batch):
                                match["context"] = self._postprocess_context_entries(ctx_list)
                        except Exception:
                            for match in matches:
                                match["context"] = []
                    for match in matches:
                        match.pop("content", None)
                    return matches
                except Exception:
                    pass  # Fall through to Python

        # Normalise sort. Anything not in the allowed set falls back to None
        # (FTS5 rank-only) so callers can pass through user input without
        # validation.
        if isinstance(sort, str):
            sort_norm = sort.strip().lower()
            if sort_norm not in ("newest", "oldest"):
                sort_norm = None
        else:
            sort_norm = None

        # ORDER BY shared across the main FTS5 path and trigram CJK path.
        # With sort set, timestamp is primary and rank is the tiebreaker.
        if sort_norm == "newest":
            order_by_sql = "ORDER BY m.timestamp DESC, rank"
        elif sort_norm == "oldest":
            order_by_sql = "ORDER BY m.timestamp ASC, rank"
        else:
            order_by_sql = "ORDER BY rank"

        # Build WHERE clauses dynamically
        where_clauses = ["messages_fts MATCH ?"]
        params: list = [query]

        if source_filter is not None:
            source_placeholders = ",".join("?" for _ in source_filter)
            where_clauses.append(f"s.source IN ({source_placeholders})")
            params.extend(source_filter)

        if exclude_sources is not None:
            exclude_placeholders = ",".join("?" for _ in exclude_sources)
            where_clauses.append(f"s.source NOT IN ({exclude_placeholders})")
            params.extend(exclude_sources)

        if role_filter:
            role_placeholders = ",".join("?" for _ in role_filter)
            where_clauses.append(f"m.role IN ({role_placeholders})")
            params.extend(role_filter)

        where_sql = " AND ".join(where_clauses)
        params.extend([limit, offset])

        sql = f"""
            SELECT
                m.id,
                m.session_id,
                m.role,
                snippet(messages_fts, 0, '>>>', '<<<', '...', 40) AS snippet,
                m.content,
                m.timestamp,
                m.tool_name,
                s.source,
                s.model,
                s.started_at AS session_started
            FROM messages_fts
            JOIN messages m ON m.id = messages_fts.rowid
            JOIN sessions s ON s.id = m.session_id
            WHERE {where_sql}
            {order_by_sql}
            LIMIT ? OFFSET ?
        """

        # CJK queries bypass the unicode61 FTS5 table.  The default tokenizer
        # splits CJK characters into individual tokens, so "大别山项目" becomes
        # "大 AND 别 AND 山 AND 项 AND 目" — producing false positives and
        # missing exact phrase matches.
        #
        # For queries with 3+ CJK characters, we use the trigram FTS5 table
        # (indexed substring matching with ranking and snippets).  For shorter
        # CJK queries (1-2 chars), trigram can't match (it needs ≥9 UTF-8
        # bytes = 3 CJK chars), so we fall back to LIKE.
        is_cjk = self._contains_cjk(query)
        if is_cjk:
            raw_query = query.strip('"').strip()
            cjk_count = self._count_cjk(raw_query)

            # Per-token CJK length check (#20494): trigram needs >=3 CJK chars
            # per token. A query like "广西 OR 桂林 OR 漓江" has cjk_count=6
            # (>=3) but each individual token is only 2 chars — trigram returns 0.
            # Route to LIKE when any non-operator CJK token is <3 CJK chars.
            _tokens_for_check = [
                t for t in raw_query.split()
                if t.upper() not in {"AND", "OR", "NOT"} and self._contains_cjk(t)
            ]
            _any_short_cjk = any(
                self._count_cjk(t) < 3 for t in _tokens_for_check
            )

            if cjk_count >= 3 and not _any_short_cjk:
                # Trigram FTS5 path — quote each non-operator token to handle
                # FTS5 special chars (%, *, etc.) while preserving boolean
                # operators (AND, OR, NOT) for multi-term queries.
                tokens = raw_query.split()
                parts = []
                for tok in tokens:
                    if tok.upper() in {"AND", "OR", "NOT"}:
                        parts.append(tok)
                    else:
                        parts.append('"' + tok.replace('"', '""') + '"')
                trigram_query = " ".join(parts)
                tri_where = ["messages_fts MATCH ?"]
                tri_params: list = [trigram_query]
                if source_filter is not None:
                    tri_where.append(f"s.source IN ({','.join('?' for _ in source_filter)})")
                    tri_params.extend(source_filter)
                if exclude_sources is not None:
                    tri_where.append(f"s.source NOT IN ({','.join('?' for _ in exclude_sources)})")
                    tri_params.extend(exclude_sources)
                if role_filter:
                    tri_where.append(f"m.role IN ({','.join('?' for _ in role_filter)})")
                    tri_params.extend(role_filter)
                tri_sql = f"""
                    SELECT
                        m.id,
                        m.session_id,
                        m.role,
                        snippet(messages_fts, 0, '>>>', '<<<', '...', 40) AS snippet,
                        m.content,
                        m.timestamp,
                        m.tool_name,
                        s.source,
                        s.model,
                        s.started_at AS session_started
                    FROM messages_fts
                    JOIN messages m ON m.id = messages_fts.rowid
                    JOIN sessions s ON s.id = m.session_id
                    WHERE {' AND '.join(tri_where)}
                    {order_by_sql}
                    LIMIT ? OFFSET ?
                """
                tri_params.extend([limit, offset])
                try:
                    tri_cursor = self._query_conn.execute(tri_sql, tri_params)
                except sqlite3.OperationalError:
                    matches = []
                else:
                    matches = [dict(row) for row in tri_cursor.fetchall()]
            else:
                # Short / mixed CJK query: trigram cannot match tokens with
                # <3 CJK chars. Fall back to LIKE substring search.
                # For multi-token OR queries (e.g. "广西 OR 桂林 OR 漓江"),
                # build one LIKE condition per non-operator token so each term
                # is matched independently (#20494).
                non_op_tokens = [
                    t for t in raw_query.split()
                    if t.upper() not in {"AND", "OR", "NOT"}
                ] or [raw_query]
                token_clauses = []
                like_params: list = []
                for tok in non_op_tokens:
                    esc = tok.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    token_clauses.append(
                        "(m.content LIKE ? ESCAPE '\\' OR m.tool_name LIKE ? ESCAPE '\\' OR m.tool_calls LIKE ? ESCAPE '\\')"
                    )
                    like_params += [f"%{esc}%", f"%{esc}%", f"%{esc}%"]
                like_where = [f"({' OR '.join(token_clauses)})"]
                if source_filter is not None:
                    like_where.append(f"s.source IN ({','.join('?' for _ in source_filter)})")
                    like_params.extend(source_filter)
                if exclude_sources is not None:
                    like_where.append(f"s.source NOT IN ({','.join('?' for _ in exclude_sources)})")
                    like_params.extend(exclude_sources)
                if role_filter:
                    like_where.append(f"m.role IN ({','.join('?' for _ in role_filter)})")
                    like_params.extend(role_filter)
                like_sql = f"""
                    SELECT m.id, m.session_id, m.role,
                           substr(m.content,
                                  max(1, instr(m.content, ?) - 40),
                                  120) AS snippet,
                           m.content, m.timestamp, m.tool_name,
                           s.source, s.model, s.started_at AS session_started
                    FROM messages m
                    JOIN sessions s ON s.id = m.session_id
                    WHERE {' AND '.join(like_where)}
                    ORDER BY m.timestamp DESC
                    LIMIT ? OFFSET ?
                """
                like_params.extend([limit, offset])
                # instr() for snippet uses first search token
                like_params = [non_op_tokens[0]] + like_params
                like_cursor = self._query_conn.execute(like_sql, like_params)
                matches = [dict(row) for row in like_cursor.fetchall()]
        else:
            try:
                cursor = self._query_conn.execute(sql, params)
            except sqlite3.OperationalError:
                # FTS5 query syntax error despite sanitization — return empty
                return []
            else:
                matches = [dict(row) for row in cursor.fetchall()]

        # ── Context window extraction ────────────────────────────────────
        # Stage 1e: Rust batch context replaces N+1 CTE queries.
        rust = self._rust_backend()
        if rust is not None and matches:
            match_ids = [m["id"] for m in matches]
            try:
                batch_contexts = rust.get_message_context_batch(match_ids)
                for match, ctx_list in zip(matches, batch_contexts):
                    # ctx_list is a Python list of {role, content} dicts.
                    # Post-process: decode content + truncate (Python-side).
                    context_msgs = []
                    for entry in ctx_list if isinstance(ctx_list, list) else []:
                        role = entry.get("role", "") if hasattr(entry, 'get') else ""
                        raw = entry.get("content", "") if hasattr(entry, 'get') else ""
                        decoded = self._decode_content(raw)
                        if isinstance(decoded, list):
                            text_parts = [
                                p.get("text", "") for p in decoded
                                if isinstance(p, dict) and p.get("type") == "text"
                            ]
                            text = " ".join(t for t in text_parts if t).strip()
                            preview = text or "[multimodal content]"
                        elif isinstance(decoded, str):
                            preview = decoded
                        else:
                            preview = ""
                        context_msgs.append({"role": role, "content": preview[:200]})
                    match["context"] = context_msgs
            except Exception:
                for match in matches:
                    match["context"] = []
        else:
            # ── Python fallback: N+1 CTE context queries ──────────────────
            for match in matches:
                try:
                    ctx_cursor = self._query_conn.execute(
                        """WITH target AS (
                               SELECT session_id, timestamp, id
                               FROM messages
                               WHERE id = ?
                           )
                           SELECT role, content
                           FROM (
                               SELECT m.id, m.timestamp, m.role, m.content
                               FROM messages m
                               JOIN target t ON t.session_id = m.session_id
                               WHERE (m.timestamp < t.timestamp)
                                  OR (m.timestamp = t.timestamp AND m.id < t.id)
                               ORDER BY m.timestamp DESC, m.id DESC
                               LIMIT 1
                           )
                           UNION ALL
                           SELECT role, content
                           FROM messages
                           WHERE id = ?
                           UNION ALL
                           SELECT role, content
                           FROM (
                               SELECT m.id, m.timestamp, m.role, m.content
                               FROM messages m
                               JOIN target t ON t.session_id = m.session_id
                               WHERE (m.timestamp > t.timestamp)
                                  OR (m.timestamp = t.timestamp AND m.id > t.id)
                               ORDER BY m.timestamp ASC, m.id ASC
                               LIMIT 1
                           )""",
                        (match["id"], match["id"]),
                    )
                    context_msgs = []
                    for r in ctx_cursor.fetchall():
                        raw = r["content"]
                        decoded = self._decode_content(raw)
                        if isinstance(decoded, list):
                            text_parts = [
                                p.get("text", "") for p in decoded
                                if isinstance(p, dict) and p.get("type") == "text"
                            ]
                            text = " ".join(t for t in text_parts if t).strip()
                            preview = text or "[multimodal content]"
                        elif isinstance(decoded, str):
                            preview = decoded
                        else:
                            preview = ""
                        context_msgs.append(
                            {"role": r["role"], "content": preview[:200]}
                        )
                    match["context"] = context_msgs
                except Exception:
                    match["context"] = []

        # Remove full content from result (snippet is enough, saves tokens)
        for match in matches:
            match.pop("content", None)

        return matches

    def search_sessions(
        self,
        source: str = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """List sessions, optionally filtered by source.

        Returns rows enriched with a computed ``last_active`` column (latest
        message timestamp for the session, falling back to ``started_at``),
        ordered by most-recently-used first.
        """
        select_with_last_active = (
            "SELECT s.*, COALESCE(m.last_active, s.started_at) AS last_active "
            "FROM sessions s "
            "LEFT JOIN ("
            "SELECT session_id, MAX(timestamp) AS last_active "
            "FROM messages GROUP BY session_id"
            ") m ON m.session_id = s.id "
        )
        if source:
            cursor = self._conn.execute(
                f"{select_with_last_active}"
                "WHERE s.source = ? "
                "ORDER BY last_active DESC, s.started_at DESC, s.id DESC LIMIT ? OFFSET ?",
                (source, limit, offset),
            )
        else:
            cursor = self._conn.execute(
                f"{select_with_last_active}"
                "ORDER BY last_active DESC, s.started_at DESC, s.id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        return [dict(row) for row in cursor.fetchall()]

    # =========================================================================
    # Utility
    # =========================================================================

    def session_count(self, source: str = None) -> int:
        """Count sessions, optionally filtered by source."""
        if source:
            cursor = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM sessions WHERE source = ?", (source,)
            )
        else:
            cursor = self._conn.execute("SELECT COUNT(*) AS cnt FROM sessions")
        row = cursor.fetchone()
        return row["cnt"] if row else 0

    def message_count(self, session_id: str = None) -> int:
        """Count messages, optionally for a specific session."""
        if session_id:
            cursor = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE session_id = ?", (session_id,)
            )
        else:
            cursor = self._conn.execute("SELECT COUNT(*) AS cnt FROM messages")
        row = cursor.fetchone()
        return row["cnt"] if row else 0

    # =========================================================================
    # Export and cleanup
    # =========================================================================

    def export_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Export a single session with all its messages as a dict."""
        session = self.get_session(session_id, include_system_prompt=True)
        if not session:
            return None
        messages = self.get_messages(session_id)
        return {**session, "messages": messages}

    def export_all(self, source: str = None) -> List[Dict[str, Any]]:
        """
        Export all sessions (with messages) as a list of dicts.
        Suitable for writing to a JSONL file for backup/analysis.
        """
        sessions = self.search_sessions(source=source, limit=100000)
        results = []
        for session in sessions:
            messages = self.get_messages(session["id"])
            results.append({**session, "messages": messages})
        return results

    def clear_messages(self, session_id: str) -> None:
        """Delete all messages and tool-dispatch attempts for a session and
        reset its counters."""
        def _do(conn):
            conn.execute(
                "DELETE FROM messages WHERE session_id = ?", (session_id,)
            )
            conn.execute(
                "DELETE FROM tool_attempts WHERE session_id = ?", (session_id,)
            )
            conn.execute(
                "UPDATE sessions SET message_count = 0, tool_call_count = 0 WHERE id = ?",
                (session_id,),
            )
        self._execute_write(_do)

    @staticmethod
    def _remove_session_files(sessions_dir: Optional[Path], session_id: str) -> None:
        """Remove on-disk transcript files for a session.

        Cleans up ``{session_id}.json``, ``{session_id}.jsonl``, and any
        ``request_dump_{session_id}_*.json`` files left by the gateway.
        Silently skips files that don't exist and swallows OSError so a
        filesystem hiccup never blocks a DB operation.
        """
        if sessions_dir is None:
            return
        for suffix in (".json", ".jsonl"):
            p = sessions_dir / f"{session_id}{suffix}"
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        # request_dump files use session_id as a prefix component
        try:
            for p in sessions_dir.glob(f"request_dump_{session_id}_*.json"):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    def delete_session(
        self,
        session_id: str,
        sessions_dir: Optional[Path] = None,
    ) -> bool:
        """Delete a session and all its messages and tool-dispatch attempts.

        Child sessions are orphaned (parent_session_id set to NULL) rather
        than cascade-deleted, so they remain accessible independently.
        When *sessions_dir* is provided, also removes on-disk transcript
        files (``.json`` / ``.jsonl`` / ``request_dump_*``) for the deleted
        session. Returns True if the session was found and deleted.
        """
        def _do(conn):
            # Attempts are keyed by session id; clean them even when the
            # session row is already gone (orphan cleanup), and atomically
            # with the session deletion otherwise.
            conn.execute(
                "DELETE FROM tool_attempts WHERE session_id = ?", (session_id,)
            )
            cursor = conn.execute(
                "SELECT COUNT(*) AS cnt FROM sessions WHERE id = ?", (session_id,)
            )
            row = cursor.fetchone()
            if not row or row["cnt"] == 0:
                return False
            # Orphan child sessions so FK constraint is satisfied
            conn.execute(
                "UPDATE sessions SET parent_session_id = NULL "
                "WHERE parent_session_id = ?",
                (session_id,),
            )
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            return True

        deleted = self._execute_write(_do)
        if deleted:
            self._remove_session_files(sessions_dir, session_id)
        return deleted

    def prune_sessions(
        self,
        older_than_days: int = 90,
        source: str = None,
        sessions_dir: Optional[Path] = None,
    ) -> int:
        """Delete sessions older than N days. Returns count of deleted sessions.

        Only prunes ended sessions (not active ones).  Child sessions outside
        the prune window are orphaned (parent_session_id set to NULL) rather
        than cascade-deleted.  When *sessions_dir* is provided, also removes
        on-disk transcript files (``.json`` / ``.jsonl`` /
        ``request_dump_*``) for every pruned session, outside the DB
        transaction.  Tool-dispatch attempts belonging to pruned sessions are
        deleted in the same transaction, and :meth:`prune_tool_attempts`
        applies the age-based retention policy to the remaining attempts.
        """
        cutoff = time.time() - (older_than_days * 86400)
        removed_ids: list[str] = []

        def _do(conn):
            if source:
                cursor = conn.execute(
                    """SELECT id FROM sessions
                       WHERE started_at < ? AND ended_at IS NOT NULL AND source = ?""",
                    (cutoff, source),
                )
            else:
                cursor = conn.execute(
                    "SELECT id FROM sessions WHERE started_at < ? AND ended_at IS NOT NULL",
                    (cutoff,),
                )
            session_ids = {row["id"] for row in cursor.fetchall()}

            if not session_ids:
                return 0

            # Orphan any sessions whose parent is about to be deleted
            placeholders = ",".join("?" * len(session_ids))
            conn.execute(
                f"UPDATE sessions SET parent_session_id = NULL "
                f"WHERE parent_session_id IN ({placeholders})",
                list(session_ids),
            )
            conn.execute(
                f"DELETE FROM tool_attempts WHERE session_id IN ({placeholders})",
                list(session_ids),
            )

            for sid in session_ids:
                conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
                conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
                removed_ids.append(sid)
            return len(session_ids)

        count = self._execute_write(_do)
        # Clean up on-disk files outside the DB transaction
        for sid in removed_ids:
            self._remove_session_files(sessions_dir, sid)
        try:
            self.prune_tool_attempts(older_than_days=older_than_days)
        except sqlite3.Error as exc:
            logger.warning("tool attempt retention prune failed: %s", exc)
        return count

    # ── Meta key/value (for scheduler bookkeeping) ──

    def get_meta(self, key: str) -> Optional[str]:
        """Read a value from the state_meta key/value store."""
        row = self._conn.execute(
            "SELECT value FROM state_meta WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return row["value"] if isinstance(row, (sqlite3.Row, dict)) else row[0]

    def set_meta(self, key: str, value: str) -> None:
        """Write a value to the state_meta key/value store."""
        sql = "INSERT INTO state_meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        params = [key, value]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (key, value))
        self._execute_write(_do)

    def apply_telegram_topic_migration(self) -> None:
        """Create Telegram DM topic-mode tables on explicit /topic opt-in.

        This migration is deliberately not part of automatic SessionDB startup
        reconciliation. Operators must be able to upgrade Intellect, keep the old
        Telegram bot behavior running, and only mutate topic-mode state when the
        user executes /topic to opt into the feature.

        Schema versions:
          v1 — initial shape (no ON DELETE CASCADE on session_id FK)
          v2 — session_id FK gets ON DELETE CASCADE so session pruning
               automatically clears bindings.
        """
        def _do(conn):
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS telegram_dm_topic_mode (
                    chat_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    activated_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    has_topics_enabled INTEGER,
                    allows_users_to_create_topics INTEGER,
                    capability_checked_at REAL,
                    intro_message_id TEXT,
                    pinned_message_id TEXT
                );

                CREATE TABLE IF NOT EXISTS telegram_dm_topic_bindings (
                    chat_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    session_key TEXT NOT NULL,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    managed_mode TEXT NOT NULL DEFAULT 'auto',
                    linked_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, thread_id)
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_dm_topic_bindings_session
                ON telegram_dm_topic_bindings(session_id);

                CREATE INDEX IF NOT EXISTS idx_telegram_dm_topic_bindings_user
                ON telegram_dm_topic_bindings(user_id, chat_id);
                """
            )

            # v1 → v2: rebuild telegram_dm_topic_bindings if its session_id FK
            # lacks ON DELETE CASCADE. SQLite can't ALTER a foreign key, so we
            # rebuild the table. Only runs once per DB (version gate).
            current = conn.execute(
                "SELECT value FROM state_meta WHERE key = ?",
                ("telegram_dm_topic_schema_version",),
            ).fetchone()
            current_version = int(current[0]) if current and str(current[0]).isdigit() else 0
            if current_version < 2:
                fk_rows = conn.execute(
                    "PRAGMA foreign_key_list('telegram_dm_topic_bindings')"
                ).fetchall()
                needs_rebuild = any(
                    row[2] == "sessions" and (row[6] or "") != "CASCADE"
                    for row in fk_rows
                )
                if needs_rebuild:
                    conn.executescript(
                        """
                        CREATE TABLE telegram_dm_topic_bindings_new (
                            chat_id TEXT NOT NULL,
                            thread_id TEXT NOT NULL,
                            user_id TEXT NOT NULL,
                            session_key TEXT NOT NULL,
                            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                            managed_mode TEXT NOT NULL DEFAULT 'auto',
                            linked_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            PRIMARY KEY (chat_id, thread_id)
                        );
                        INSERT INTO telegram_dm_topic_bindings_new
                            SELECT chat_id, thread_id, user_id, session_key,
                                   session_id, managed_mode, linked_at, updated_at
                            FROM telegram_dm_topic_bindings;
                        DROP TABLE telegram_dm_topic_bindings;
                        ALTER TABLE telegram_dm_topic_bindings_new
                            RENAME TO telegram_dm_topic_bindings;
                        CREATE UNIQUE INDEX idx_telegram_dm_topic_bindings_session
                            ON telegram_dm_topic_bindings(session_id);
                        CREATE INDEX idx_telegram_dm_topic_bindings_user
                            ON telegram_dm_topic_bindings(user_id, chat_id);
                        """
                    )

            conn.execute(
                "INSERT INTO state_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("telegram_dm_topic_schema_version", "2"),
            )
        self._execute_write(_do)

    def enable_telegram_topic_mode(
        self,
        *,
        chat_id: str,
        user_id: str,
        has_topics_enabled: Optional[bool] = None,
        allows_users_to_create_topics: Optional[bool] = None,
    ) -> None:
        """Enable Telegram DM topic mode for one private chat/user.

        This method intentionally owns the explicit topic migration. Ordinary
        SessionDB startup must not create these side tables.
        """
        self.apply_telegram_topic_migration()
        now = time.time()

        def _to_int(value: Optional[bool]) -> Optional[int]:
            if value is None:
                return None
            return 1 if value else 0

        def _do(conn):
            conn.execute(
                """
                INSERT INTO telegram_dm_topic_mode (
                    chat_id, user_id, enabled, activated_at, updated_at,
                    has_topics_enabled, allows_users_to_create_topics,
                    capability_checked_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    enabled = 1,
                    updated_at = excluded.updated_at,
                    has_topics_enabled = excluded.has_topics_enabled,
                    allows_users_to_create_topics = excluded.allows_users_to_create_topics,
                    capability_checked_at = excluded.capability_checked_at
                """,
                (
                    str(chat_id),
                    str(user_id),
                    now,
                    now,
                    _to_int(has_topics_enabled),
                    _to_int(allows_users_to_create_topics),
                    now,
                ),
            )
        self._execute_write(_do)

    def disable_telegram_topic_mode(
        self,
        *,
        chat_id: str,
        clear_bindings: bool = True,
    ) -> None:
        """Disable Telegram DM topic mode for one private chat.

        When ``clear_bindings`` is True (default) the (chat_id, thread_id)
        bindings for this chat are also cleared so re-enabling later
        starts from a clean slate. Set to False if the operator wants to
        preserve bindings for a later re-enable.

        Never creates the topic-mode tables from scratch; if they don't
        exist there is nothing to disable and the call is a no-op.
        """
        def _do(conn):
            try:
                conn.execute(
                    "UPDATE telegram_dm_topic_mode SET enabled = 0, updated_at = ? "
                    "WHERE chat_id = ?",
                    (time.time(), str(chat_id)),
                )
                if clear_bindings:
                    conn.execute(
                        "DELETE FROM telegram_dm_topic_bindings WHERE chat_id = ?",
                        (str(chat_id),),
                    )
            except sqlite3.OperationalError:
                # Tables don't exist yet — nothing to disable.
                return
        self._execute_write(_do)

    def is_telegram_topic_mode_enabled(self, *, chat_id: str, user_id: str) -> bool:
        """Return whether Telegram DM topic mode is enabled for this chat/user."""
        try:
            row = self._conn.execute(
                """
                SELECT enabled FROM telegram_dm_topic_mode
                WHERE chat_id = ? AND user_id = ?
                """,
                (str(chat_id), str(user_id)),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        if row is None:
            return False
        enabled = row["enabled"] if isinstance(row, (sqlite3.Row, dict)) else row[0]
        return bool(enabled)

    def get_telegram_topic_binding(
        self,
        *,
        chat_id: str,
        thread_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the session binding for a Telegram DM topic, if present."""
        try:
            row = self._conn.execute(
                """
                SELECT * FROM telegram_dm_topic_bindings
                WHERE chat_id = ? AND thread_id = ?
                """,
                (str(chat_id), str(thread_id)),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return dict(row) if row else None

    def list_telegram_topic_bindings_for_chat(
        self,
        *,
        chat_id: str,
    ) -> List[Dict[str, Any]]:
        """All Telegram DM topic bindings for one chat, newest first.

        Read-only; returns [] if the bindings table doesn't exist yet
        (does not trigger the topic-mode migration).
        """
        try:
            rows = self._conn.execute(
                "SELECT * FROM telegram_dm_topic_bindings "
                "WHERE chat_id = ? ORDER BY updated_at DESC",
                (str(chat_id),),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in rows]

    def get_telegram_topic_binding_by_session(
        self,
        *,
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the Telegram DM topic binding for a given session_id, if present.

        Uses the UNIQUE INDEX on telegram_dm_topic_bindings(session_id) for an
        efficient reverse lookup. Returns None when the session has no binding or
        the table does not exist yet.
        """
        try:
            row = self._conn.execute(
                """
                SELECT * FROM telegram_dm_topic_bindings
                WHERE session_id = ?
                """,
                (str(session_id),),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return dict(row) if row else None

    def bind_telegram_topic(
        self,
        *,
        chat_id: str,
        thread_id: str,
        user_id: str,
        session_key: str,
        session_id: str,
        managed_mode: str = "auto",
    ) -> None:
        """Bind one Telegram DM topic thread to one Intellect session.

        A Intellect session may only be linked to one Telegram topic in MVP.
        Rebinding the same topic to the same session is idempotent; trying to
        link the same session to a different topic raises ValueError.
        """
        self.apply_telegram_topic_migration()
        now = time.time()
        chat_id = str(chat_id)
        thread_id = str(thread_id)
        user_id = str(user_id)
        session_key = str(session_key)
        session_id = str(session_id)

        def _do(conn):
            existing_session = conn.execute(
                """
                SELECT chat_id, thread_id FROM telegram_dm_topic_bindings
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
            if existing_session is not None:
                linked_chat = existing_session["chat_id"] if isinstance(existing_session, sqlite3.Row) else existing_session[0]
                linked_thread = existing_session["thread_id"] if isinstance(existing_session, sqlite3.Row) else existing_session[1]
                if str(linked_chat) != chat_id or str(linked_thread) != thread_id:
                    raise ValueError("session is already linked to another Telegram topic")

            conn.execute(
                """
                INSERT INTO telegram_dm_topic_bindings (
                    chat_id, thread_id, user_id, session_key, session_id,
                    managed_mode, linked_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    session_key = excluded.session_key,
                    session_id = excluded.session_id,
                    managed_mode = excluded.managed_mode,
                    updated_at = excluded.updated_at
                """,
                (
                    chat_id,
                    thread_id,
                    user_id,
                    session_key,
                    session_id,
                    managed_mode,
                    now,
                    now,
                ),
            )
        self._execute_write(_do)

    def is_telegram_session_linked_to_topic(self, *, session_id: str) -> bool:
        """Return True if a Intellect session is already bound to any Telegram DM topic.

        Read-only: does NOT trigger the telegram-topic migration. If the
        topic-mode tables have not been created yet (i.e. nobody has run
        ``/topic`` in this profile), the session is by definition unbound
        and we return False.
        """
        try:
            row = self._conn.execute(
                """
                SELECT 1 FROM telegram_dm_topic_bindings
                WHERE session_id = ?
                LIMIT 1
                """,
                (str(session_id),),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None

    def list_unlinked_telegram_sessions_for_user(
        self,
        *,
        chat_id: str,
        user_id: str,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """List previous Telegram sessions for this user that are not bound to a topic.

        Read-only: does NOT trigger the telegram-topic migration. If the
        topic-mode tables are absent, fall back to a simpler query that
        just returns this user's Telegram sessions — there can't be any
        bindings yet.
        """
        try:
            rows = self._conn.execute(
                """
                SELECT s.*,
                    COALESCE(
                        (SELECT SUBSTR(REPLACE(REPLACE(m.content, X'0A', ' '), X'0D', ' '), 1, 63)
                         FROM messages m
                         WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                         ORDER BY m.timestamp, m.id LIMIT 1),
                        ''
                    ) AS _preview_raw,
                    COALESCE(
                        (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                        s.started_at
                    ) AS last_active
                FROM sessions s
                WHERE s.source = 'telegram'
                  AND s.user_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM telegram_dm_topic_bindings b
                      WHERE b.session_id = s.id
                  )
                ORDER BY last_active DESC, s.started_at DESC
                LIMIT ?
                """,
                (str(user_id), int(limit)),
            ).fetchall()
        except sqlite3.OperationalError:
            # telegram_dm_topic_bindings doesn't exist yet — no bindings
            # means every telegram session for this user is "unlinked".
            rows = self._conn.execute(
                """
                SELECT s.*,
                    COALESCE(
                        (SELECT SUBSTR(REPLACE(REPLACE(m.content, X'0A', ' '), X'0D', ' '), 1, 63)
                         FROM messages m
                         WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                         ORDER BY m.timestamp, m.id LIMIT 1),
                        ''
                    ) AS _preview_raw,
                    COALESCE(
                        (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                        s.started_at
                    ) AS last_active
                FROM sessions s
                WHERE s.source = 'telegram'
                  AND s.user_id = ?
                ORDER BY last_active DESC, s.started_at DESC
                LIMIT ?
                """,
                (str(user_id), int(limit)),
            ).fetchall()

        sessions: List[Dict[str, Any]] = []
        for row in rows:
            session = dict(row)
            raw = str(session.pop("_preview_raw", "") or "").strip()
            session["preview"] = raw[:60] + ("..." if len(raw) > 60 else "") if raw else ""
            sessions.append(session)
        return sessions

    # ── Space reclamation ──

    # FTS5 virtual tables whose b-tree segments we merge on optimize. The
    # Unified trigram FTS table (see optimize_fts).
    _FTS_TABLES = ("messages_fts",)

    def _fts_table_exists(self, name: str) -> bool:
        """True if an FTS5 virtual table is queryable in this DB."""
        try:
            self._conn.execute(f"SELECT 1 FROM {name} LIMIT 0")
            return True
        except sqlite3.OperationalError:
            return False

    def optimize_fts(self) -> int:
        """Merge fragmented FTS5 b-tree segments into one per index.

        FTS5 indexes grow as a series of incremental segments — one per
        ``INSERT`` batch driven by the message triggers. Over tens of
        thousands of messages these segments accumulate, which both bloats
        the ``*_data`` shadow tables and slows ``MATCH`` queries that must
        scan every segment. The special ``'optimize'`` command rewrites each
        index as a single merged segment.

        This is purely a maintenance operation — it changes neither search
        results nor ``snippet()`` output, only on-disk layout and query
        speed. It is complementary to VACUUM: ``optimize`` compacts the FTS
        index internally, then VACUUM returns the freed pages to the OS.

        Skips any FTS table that does not exist (e.g. the trigram index when
        disabled via ``intellect_DISABLE_FTS_TRIGRAM`` or not yet created), so
        it is safe to call unconditionally.

        Returns the number of FTS indexes that were optimized.
        """
        optimized = 0
        with self._lock:
            for tbl in self._FTS_TABLES:
                if not self._fts_table_exists(tbl):
                    continue
                try:
                    # The column name in the INSERT must match the table name
                    # for FTS5 special commands.
                    self._conn.execute(
                        f"INSERT INTO {tbl}({tbl}) VALUES('optimize')"
                    )
                    optimized += 1
                except sqlite3.OperationalError as exc:
                    logger.warning(
                        "FTS optimize failed for %s: %s", tbl, exc
                    )
        return optimized

    def vacuum(self) -> int:
        """Run VACUUM to reclaim disk space after large deletes.

        SQLite does not shrink the database file when rows are deleted —
        freed pages just get reused on the next insert. After a prune that
        removed hundreds of sessions, the file stays bloated unless we
        explicitly VACUUM.

        VACUUM rewrites the entire DB, so it's expensive (seconds per
        100MB) and cannot run inside a transaction. It also acquires an
        exclusive lock, so callers must ensure no other writers are
        active. Safe to call at startup before the gateway/CLI starts
        serving traffic.

        FTS5 segments are merged first via :meth:`optimize_fts` so the
        subsequent VACUUM reclaims the pages freed by the merge. This is a
        layout-only optimization — search results are unchanged.

        Returns the number of FTS indexes that were optimized (0 if the
        merge step failed or no FTS tables exist).
        """
        # Merge FTS5 segments before VACUUM so the freed pages are returned
        # to the OS in the same pass. optimize_fts() manages its own lock.
        optimized = 0
        try:
            optimized = self.optimize_fts()
        except Exception as exc:
            logger.warning("FTS optimize before VACUUM failed: %s", exc)
        # VACUUM cannot be executed inside a transaction.
        with self._lock:
            # Best-effort WAL checkpoint first, then VACUUM.
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)
            self._conn.execute("VACUUM")
        return optimized

    def maybe_auto_prune_and_vacuum(
        self,
        retention_days: int = 90,
        min_interval_hours: int = 24,
        vacuum: bool = True,
        sessions_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Idempotent auto-maintenance: prune old sessions + optional VACUUM.

        Records the last run timestamp in state_meta so subsequent calls
        within ``min_interval_hours`` no-op. Designed to be called once at
        startup from long-lived entrypoints (CLI, gateway, cron scheduler).

        When *sessions_dir* is provided, on-disk transcript files
        (``.json`` / ``.jsonl`` / ``request_dump_*``) for pruned sessions
        are removed as part of the same sweep (issue #3015).

        Never raises. On any failure, logs a warning and returns a dict
        with ``"error"`` set.

        Returns a dict with keys:
          - ``"skipped"`` (bool) — true if within min_interval_hours of last run
          - ``"pruned"`` (int)   — number of sessions deleted
          - ``"vacuumed"`` (bool) — true if VACUUM ran
          - ``"error"`` (str, optional) — present only on failure
        """
        result: Dict[str, Any] = {"skipped": False, "pruned": 0, "vacuumed": False}
        try:
            # Skip if another process/call did maintenance recently.
            last_raw = self.get_meta("last_auto_prune")
            now = time.time()
            if last_raw:
                try:
                    last_ts = float(last_raw)
                    if now - last_ts < min_interval_hours * 3600:
                        result["skipped"] = True
                        return result
                except (TypeError, ValueError):
                    pass  # corrupt meta; treat as no prior run

            pruned = self.prune_sessions(
                older_than_days=retention_days,
                sessions_dir=sessions_dir,
            )
            result["pruned"] = pruned

            # Only VACUUM if we actually freed rows — VACUUM on a tight DB
            # is wasted I/O. Threshold keeps small DBs from paying the cost.
            if vacuum and pruned > 0:
                try:
                    self.vacuum()
                    result["vacuumed"] = True
                except Exception as exc:
                    logger.warning("state.db VACUUM failed: %s", exc)

            # Record the attempt even if pruned == 0, so we don't retry
            # every startup within the min_interval_hours window.
            self.set_meta("last_auto_prune", str(now))

            if pruned > 0:
                logger.info(
                    "state.db auto-maintenance: pruned %d session(s) older than %d days%s",
                    pruned,
                    retention_days,
                    " + VACUUM" if result["vacuumed"] else "",
                )
        except Exception as exc:
            # Maintenance must never block startup. Log and return error marker.
            logger.warning("state.db auto-maintenance failed: %s", exc)
            result["error"] = str(exc)

        return result

    # ── Handoff (cross-platform session transfer) ──────────────────────────
    #
    # State machine:
    #   None       — no handoff in flight
    #   "pending"  — CLI requested handoff, gateway hasn't picked it up yet
    #   "running"  — gateway is processing (session switch + synthetic turn)
    #   "completed"— gateway successfully delivered the synthetic turn
    #   "failed"   — gateway hit an error; reason in handoff_error
    #
    # The CLI writes "pending" then poll-waits for terminal state. The gateway
    # watcher transitions pending→running→{completed,failed}.

    def request_handoff(self, session_id: str, platform: str) -> bool:
        """Mark a session as pending handoff to the given platform."""
        sql = ("UPDATE sessions SET handoff_state = 'pending', handoff_platform = ?1, "
               "handoff_error = NULL WHERE id = ?2 AND (handoff_state IS NULL "
               "OR handoff_state IN ('completed', 'failed'))")
        params = [platform, session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params) > 0
        def _do(conn):
            cur = conn.execute(
                "UPDATE sessions SET handoff_state = 'pending', "
                "handoff_platform = ?, handoff_error = NULL "
                "WHERE id = ? AND (handoff_state IS NULL "
                "OR handoff_state IN ('completed', 'failed'))",
                (platform, session_id),
            )
            return cur.rowcount > 0
        return self._execute_write(_do)

    def get_handoff_state(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Read the current handoff state for a session.

        Returns ``{"state", "platform", "error"}`` or None if the session has
        no handoff record.
        """
        try:
            cur = self._conn.execute(
                "SELECT handoff_state, handoff_platform, handoff_error "
                "FROM sessions WHERE id = ?",
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "state": row["handoff_state"],
                "platform": row["handoff_platform"],
                "error": row["handoff_error"],
            }
        except Exception:
            return None

    def list_pending_handoffs(self) -> List[Dict[str, Any]]:
        """Return all sessions in handoff_state='pending', oldest first.

        Used by the gateway's handoff watcher.
        """
        try:
            cur = self._conn.execute(
                "SELECT * FROM sessions "
                "WHERE handoff_state = 'pending' "
                "ORDER BY started_at ASC"
            )
            return [dict(r) for r in cur.fetchall()]
        except Exception:
            return []

    def claim_handoff(self, session_id: str) -> bool:
        """Atomically transition pending → running. Returns True if claimed."""
        sql = "UPDATE sessions SET handoff_state = 'running' WHERE id = ?1 AND handoff_state = 'pending'"
        params = [session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params) > 0
        def _do(conn):
            cur = conn.execute(sql, (session_id,))
            return cur.rowcount > 0
        return self._execute_write(_do)

    def complete_handoff(self, session_id: str) -> None:
        """Mark a handoff as completed."""
        sql = "UPDATE sessions SET handoff_state = 'completed', handoff_error = NULL WHERE id = ?1"
        params = [session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (session_id,))
        self._execute_write(_do)

    def fail_handoff(self, session_id: str, error: str) -> None:
        """Mark a handoff as failed and record the reason."""
        sql = "UPDATE sessions SET handoff_state = 'failed', handoff_error = ?1 WHERE id = ?2"
        params = [error[:500], session_id]
        rust = self._rust_backend()
        if rust is not None:
            return rust.execute_simple_write(sql, params)
        def _do(conn):
            conn.execute(sql, (error[:500], session_id))
        self._execute_write(_do)
