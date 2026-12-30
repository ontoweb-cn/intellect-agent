"""R-04 DB contract: two-phase attempt commit, migration, cleanup and retention."""

from __future__ import annotations

import sqlite3
import time

import pytest

from intellect_state import SCHEMA_VERSION, SessionDB
from state.schema import SCHEMA_SQL


DAY = 86400.0


@pytest.fixture()
def db(tmp_path):
    SessionDB.reset_process_caches()
    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


def _attempt_rows(db, session_id=None):
    sql = (
        "SELECT attempt_id, session_id, status, outcome, finished_at, "
        "result_committed_at, notified_at FROM tool_attempts"
    )
    params = []
    if session_id is not None:
        sql += " WHERE session_id = ?"
        params.append(session_id)
    sql += " ORDER BY attempt_id"
    return [dict(r) for r in db._conn.execute(sql, params).fetchall()]


def _set_session_times(db, session_id, started_at, ended_at):
    def _do(conn):
        conn.execute(
            "UPDATE sessions SET started_at = ?, ended_at = ? WHERE id = ?",
            (started_at, ended_at, session_id),
        )

    db._execute_write(_do)


def _set_notified_at(db, attempt_id, notified_at):
    def _do(conn):
        conn.execute(
            "UPDATE tool_attempts SET notified_at = ? WHERE attempt_id = ?",
            (notified_at, attempt_id),
        )

    db._execute_write(_do)


def _build_legacy_attempts_db(path, *, with_schema_version_row=True):
    """Create a pre-two-phase DB: old tool_attempts table + legacy rows."""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(
            """
            DROP TABLE tool_attempts;
            CREATE TABLE tool_attempts (
                attempt_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                tool_call_id TEXT,
                tool_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'started',
                outcome TEXT,
                started_at REAL NOT NULL,
                finished_at REAL,
                notified_at REAL
            );
            CREATE INDEX idx_tool_attempts_session_status
                ON tool_attempts(session_id, status, started_at);
            """
        )
        conn.execute(
            "INSERT INTO tool_attempts "
            "(attempt_id, session_id, tool_call_id, tool_name, status, outcome, started_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-finished", "s1", "c1", "write_file", "finished", "success", 100.0, 101.0),
        )
        conn.execute(
            "INSERT INTO tool_attempts "
            "(attempt_id, session_id, tool_call_id, tool_name, status, outcome, started_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-finished-null-finished", "s1", "c2", "read_file", "finished", "error", 103.0, None),
        )
        conn.execute(
            "INSERT INTO tool_attempts "
            "(attempt_id, session_id, tool_call_id, tool_name, status, outcome, started_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-started", "s1", "c3", "terminal", "started", None, 102.0, None),
        )
        if with_schema_version_row:
            conn.execute("INSERT INTO schema_version (version) VALUES (26)")
        conn.commit()
    finally:
        conn.close()


# ── complete_tool_attempt / commit_tool_attempts ────────────────────────────


def test_complete_default_commits_result(db):
    attempt = db.record_tool_attempt("s1", "c1", "write_file", started_at=100.0)
    assert db.complete_tool_attempt(attempt, outcome="success", finished_at=101.0) is True

    row = _attempt_rows(db, "s1")[0]
    assert row["status"] == "finished"
    assert row["outcome"] == "success"
    assert row["result_committed_at"] == 101.0
    assert db.list_unresolved_tool_attempts("s1") == []
    # Idempotent: a completed attempt cannot transition again.
    assert db.complete_tool_attempt(attempt, outcome="error", finished_at=102.0) is False
    assert db.commit_tool_attempts([attempt]) == 0


def test_uncommitted_finish_stays_unresolved_until_commit(db):
    attempt = db.record_tool_attempt("s1", "c1", "write_file", started_at=100.0)
    assert db.complete_tool_attempt(
        attempt, outcome="success", finished_at=101.0, committed=False
    ) is True

    row = _attempt_rows(db, "s1")[0]
    assert row["status"] == "finished"
    assert row["outcome"] == "success"
    assert row["result_committed_at"] is None

    pending = db.list_unresolved_tool_attempts("s1")
    assert [r["attempt_id"] for r in pending] == [attempt]
    assert pending[0]["status"] == "finished"
    assert pending[0]["outcome"] == "success"
    assert pending[0]["result_committed_at"] is None

    # Only finished-uncommitted rows are touched by commit_tool_attempts.
    started = db.record_tool_attempt("s1", "c2", "terminal", started_at=99.0)
    assert db.commit_tool_attempts([started, "does-not-exist"]) == 0
    assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1")] == [
        started,
        attempt,
    ]

    before = time.time()
    assert db.commit_tool_attempts([attempt, attempt]) == 1
    committed = _attempt_rows(db, "s1")
    committed_row = next(r for r in committed if r["attempt_id"] == attempt)
    assert committed_row["result_committed_at"] >= before
    assert committed_row["finished_at"] == 101.0  # completion time untouched
    assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1")] == [started]
    assert db.commit_tool_attempts([attempt]) == 0


def test_commit_tool_attempts_empty_and_invalid_ids(db):
    assert db.commit_tool_attempts([]) == 0
    assert db.commit_tool_attempts(["", None]) == 0


def test_unresolved_query_order_limit_and_notified_filter(db):
    for attempt_id, started_at in (("b", 200.0), ("a", 100.0), ("c", 200.0)):
        db.record_tool_attempt(
            "s1", f"call-{attempt_id}", "write_file",
            attempt_id=attempt_id, started_at=started_at,
        )
    db.record_tool_attempt("s2", "other", "terminal", attempt_id="z", started_at=1.0)
    # A finished-but-uncommitted row sorts with the other unresolved rows.
    db.record_tool_attempt("s1", "call-d", "send_message", attempt_id="d", started_at=150.0)
    db.complete_tool_attempt("d", outcome="success", finished_at=160.0, committed=False)

    pending = db.list_unresolved_tool_attempts("s1", only_unnotified=False)
    assert [r["attempt_id"] for r in pending] == ["a", "d", "b", "c"]
    assert [r["attempt_id"] for r in pending[:2]] == ["a", "d"]

    limited = db.list_unresolved_tool_attempts("s1", only_unnotified=False, limit=2)
    assert [r["attempt_id"] for r in limited] == ["a", "d"]

    # Marking notified hides only unnotified-filtered rows; all rows remain.
    assert db.mark_tool_attempts_notified(["a", "d"]) == 2
    assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1")] == ["b", "c"]
    assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1", only_unnotified=False)] == [
        "a", "d", "b", "c"
    ]
    assert db.list_unresolved_tool_attempts("") == []


# ── cleanup on delete / clear / prune ───────────────────────────────────────


def test_clear_messages_deletes_attempts_and_keeps_session(db):
    db.create_session("s1", "cli")
    db.append_message("s1", role="user", content="hello")
    started = db.record_tool_attempt("s1", "c1", "terminal")
    done = db.record_tool_attempt("s1", "c2", "write_file")
    db.complete_tool_attempt(done, outcome="success")
    other = db.record_tool_attempt("s2", "c3", "terminal")

    db.clear_messages("s1")

    assert db.get_session("s1") is not None
    assert db.get_messages("s1") == []
    assert _attempt_rows(db, "s1") == []
    assert [r["attempt_id"] for r in _attempt_rows(db, "s2")] == [other]
    assert started  # recorded pre-clear; just documenting both lifecycle states


def test_delete_session_deletes_only_its_attempts(db):
    db.create_session("s1", "cli")
    db.create_session("s2", "cli")
    a1 = db.record_tool_attempt("s1", "c1", "terminal")
    a2 = db.record_tool_attempt("s2", "c2", "write_file")
    db.complete_tool_attempt(a2, outcome="success")

    assert db.delete_session("s1") is True
    assert db.delete_session("s1") is False

    assert _attempt_rows(db, "s1") == []
    assert [r["attempt_id"] for r in _attempt_rows(db, "s2")] == [a2]
    assert a1


def test_delete_missing_session_cleans_orphan_attempts(db):
    """Attempts keyed to an already-missing session are still cleaned up."""
    orphan = db.record_tool_attempt("ghost", "c1", "terminal")
    assert db.delete_session("ghost") is False
    assert _attempt_rows(db, "ghost") == []
    assert orphan


def test_prune_empty_ghost_sessions_deletes_attempts(db):
    db.create_session("ghost", "tui")
    _set_session_times(db, "ghost", time.time() - 2 * DAY, time.time() - DAY)
    attempt = db.record_tool_attempt("ghost", "c1", "terminal")

    assert db.prune_empty_ghost_sessions() == 1
    assert db.get_session("ghost") is None
    assert _attempt_rows(db, "ghost") == []
    assert attempt


def test_prune_sessions_cleans_attempts_and_applies_retention(db):
    now = time.time()
    db.create_session("old", "cli")
    _set_session_times(db, "old", now - 200 * DAY, now - 199 * DAY)
    db.create_session("recent", "cli")

    old_attempt = db.record_tool_attempt("old", "c1", "terminal", started_at=now - 200 * DAY)
    db.complete_tool_attempt(old_attempt, outcome="success", finished_at=now - 199 * DAY)
    recent_attempt = db.record_tool_attempt("recent", "c2", "write_file", started_at=now - 5 * DAY)
    db.complete_tool_attempt(recent_attempt, outcome="success", finished_at=now - 5 * DAY)
    # Old committed attempt attached to the surviving recent session: pruned
    # by prune_tool_attempts using the same older_than_days window.
    stale_attempt = db.record_tool_attempt("recent", "c3", "read_file", started_at=now - 60 * DAY)
    db.complete_tool_attempt(stale_attempt, outcome="success", finished_at=now - 60 * DAY)

    assert db.prune_sessions(older_than_days=30) == 1
    assert db.get_session("old") is None
    assert db.get_session("recent") is not None
    assert _attempt_rows(db, "old") == []
    remaining = [r["attempt_id"] for r in _attempt_rows(db, "recent")]
    assert remaining == [recent_attempt]


def test_prune_sessions_applies_attempt_retention_without_pruned_sessions(db):
    now = time.time()
    db.create_session("recent", "cli")
    stale = db.record_tool_attempt("recent", "c1", "write_file", started_at=now - 60 * DAY)
    db.complete_tool_attempt(stale, outcome="success", finished_at=now - 60 * DAY)

    # No ended old session is pruned, but attempt retention still runs.
    assert db.prune_sessions(older_than_days=30) == 0
    assert db.get_session("recent") is not None
    assert _attempt_rows(db, "recent") == []


# ── prune_tool_attempts retention ───────────────────────────────────────────


def test_prune_tool_attempts_retention_policy(db):
    now = time.time()

    old_committed = db.record_tool_attempt("s1", "c-old", "write_file", attempt_id="old-committed", started_at=now - 41 * DAY)
    db.complete_tool_attempt(old_committed, outcome="success", finished_at=now - 40 * DAY)

    recent_committed = db.record_tool_attempt("s1", "c-new", "write_file", attempt_id="recent-committed", started_at=now - DAY)
    db.complete_tool_attempt(recent_committed, outcome="success", finished_at=now - DAY)

    # Unnotified unresolved rows are durable evidence and must survive.
    old_started = db.record_tool_attempt("s1", "c-started", "terminal", attempt_id="old-started-unnotified", started_at=now - 200 * DAY)
    old_uncommitted = db.record_tool_attempt("s1", "c-uncommitted", "send_message", attempt_id="old-uncommitted-unnotified", started_at=now - 200 * DAY)
    db.complete_tool_attempt(old_uncommitted, outcome="success", finished_at=now - 200 * DAY, committed=False)

    # Notified unresolved rows: retained twice as long as committed history.
    notified_very_old = db.record_tool_attempt("s1", "c-notified1", "terminal", attempt_id="notified-old-started", started_at=now - 200 * DAY)
    _set_notified_at(db, notified_very_old, now - 100 * DAY)
    notified_old_uncommitted = db.record_tool_attempt("s1", "c-notified2", "write_file", attempt_id="notified-old-uncommitted", started_at=now - 200 * DAY)
    db.complete_tool_attempt(notified_old_uncommitted, outcome="error", finished_at=now - 200 * DAY, committed=False)
    _set_notified_at(db, notified_old_uncommitted, now - 100 * DAY)
    # Notified recently does not reset the attempt age: old unresolved rows
    # still age out once they pass the 2x threshold.
    notified_old_just_notified = db.record_tool_attempt("s1", "c-notified4", "write_file", attempt_id="notified-old-fresh-notify", started_at=now - 100 * DAY)
    db.complete_tool_attempt(notified_old_just_notified, outcome="error", finished_at=now - 100 * DAY, committed=False)
    _set_notified_at(db, notified_old_just_notified, now)
    # Older than the committed cutoff (30d) but younger than the unresolved
    # 2x threshold (60d): kept only because it is an unresolved attempt.
    notified_recent = db.record_tool_attempt("s1", "c-notified3", "write_file", attempt_id="notified-recent-uncommitted", started_at=now - 40 * DAY)
    db.complete_tool_attempt(notified_recent, outcome="error", finished_at=now - 40 * DAY, committed=False)
    _set_notified_at(db, notified_recent, now - 40 * DAY)

    deleted = db.prune_tool_attempts(older_than_days=30)
    assert deleted == 4
    remaining = {r["attempt_id"] for r in _attempt_rows(db, "s1")}
    assert remaining == {
        "recent-committed",
        "old-started-unnotified",
        "old-uncommitted-unnotified",
        "notified-recent-uncommitted",
    }
    assert old_started and old_uncommitted and notified_old_uncommitted
    assert db.prune_tool_attempts(older_than_days=30) == 0

    with pytest.raises(ValueError):
        db.prune_tool_attempts(older_than_days=-1)
    with pytest.raises(ValueError):
        db.prune_tool_attempts(older_than_days=True)  # type: ignore[arg-type]


# ── legacy migration / one-time backfill ────────────────────────────────────


def test_legacy_attempts_table_migrates_and_backfills_once(tmp_path):
    db_path = tmp_path / "legacy.db"
    _build_legacy_attempts_db(db_path, with_schema_version_row=True)

    SessionDB.reset_process_caches()
    db = SessionDB(db_path=db_path)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(tool_attempts)").fetchall()}
        assert "result_committed_at" in cols
        version = db._conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == SCHEMA_VERSION

        rows = {
            r["attempt_id"]: r["result_committed_at"]
            for r in db._conn.execute(
                "SELECT attempt_id, result_committed_at FROM tool_attempts"
            ).fetchall()
        }
        # Legacy finished rows were committed under the old code; they keep
        # their completion timestamp instead of becoming "unresolved".
        assert rows["legacy-finished"] == 101.0
        assert rows["legacy-finished-null-finished"] == 103.0
        assert rows["legacy-started"] is None

        unresolved = db.list_unresolved_tool_attempts("s1", only_unnotified=False)
        assert [r["attempt_id"] for r in unresolved] == ["legacy-started"]

        # A new finished-but-uncommitted attempt must not be backfilled when
        # the database is reopened (the one-time migration already ran).
        new_attempt = db.record_tool_attempt("s1", "c4", "write_file", started_at=110.0)
        db.complete_tool_attempt(
            new_attempt, outcome="success", finished_at=111.0, committed=False
        )
    finally:
        db.close()

    SessionDB.reset_process_caches()
    reopened = SessionDB(db_path=db_path)
    try:
        unresolved = reopened.list_unresolved_tool_attempts("s1", only_unnotified=False)
        assert [r["attempt_id"] for r in unresolved] == [
            "legacy-started",
            new_attempt,
        ]
        assert reopened.commit_tool_attempts([new_attempt]) == 1
        assert [r["attempt_id"] for r in reopened.list_unresolved_tool_attempts("s1", only_unnotified=False)] == [
            "legacy-started"
        ]
    finally:
        reopened.close()


def test_legacy_attempts_backfilled_without_schema_version_row(tmp_path):
    db_path = tmp_path / "raw_legacy.db"
    _build_legacy_attempts_db(db_path, with_schema_version_row=False)

    SessionDB.reset_process_caches()
    db = SessionDB(db_path=db_path)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(tool_attempts)").fetchall()}
        assert "result_committed_at" in cols
        assert db._conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
        rows = {
            r["attempt_id"]: r["result_committed_at"]
            for r in db._conn.execute(
                "SELECT attempt_id, result_committed_at FROM tool_attempts"
            ).fetchall()
        }
        assert rows["legacy-finished"] == 101.0
        assert rows["legacy-started"] is None
        assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1", only_unnotified=False)] == [
            "legacy-started"
        ]
    finally:
        db.close()


def test_legacy_backfill_runs_once_even_when_version_bump_is_deferred(tmp_path):
    """The one-time marker survives a deferred schema-version update.

    On runtimes without FTS5 the version bump can be skipped; the v27 block
    then runs again on the next startup.  It must not mistake newly persisted
    finished-uncommitted attempts for legacy pre-two-phase rows.
    """
    db_path = tmp_path / "deferred_version.db"
    _build_legacy_attempts_db(db_path, with_schema_version_row=True)

    SessionDB.reset_process_caches()
    db = SessionDB(db_path=db_path)
    try:
        assert [r["attempt_id"] for r in db.list_unresolved_tool_attempts("s1", only_unnotified=False)] == [
            "legacy-started"
        ]
        # Simulate the version bump being deferred (e.g. FTS5 unavailable).
        db._execute_write(
            lambda conn: conn.execute("UPDATE schema_version SET version = 26")
        )
        new_attempt = db.record_tool_attempt("s1", "c4", "write_file", started_at=110.0)
        db.complete_tool_attempt(
            new_attempt, outcome="success", finished_at=111.0, committed=False
        )
    finally:
        db.close()

    SessionDB.reset_process_caches()
    reopened = SessionDB(db_path=db_path)
    try:
        assert reopened._conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
        unresolved = reopened.list_unresolved_tool_attempts("s1", only_unnotified=False)
        assert [r["attempt_id"] for r in unresolved] == ["legacy-started", new_attempt]
        assert reopened.commit_tool_attempts([new_attempt]) == 1
        assert [r["attempt_id"] for r in reopened.list_unresolved_tool_attempts("s1", only_unnotified=False)] == [
            "legacy-started"
        ]
    finally:
        reopened.close()


def test_pre_attempts_database_creates_new_table_on_open(tmp_path):
    """A DB from before R-04 has no tool_attempts table at all."""
    db_path = tmp_path / "pre_r04.db"
    conn = sqlite3.connect(str(db_path))
    try:
        legacy_schema = SCHEMA_SQL.split("-- Tool-dispatch attempts")[0]
        conn.executescript(legacy_schema)
        conn.execute("INSERT INTO schema_version (version) VALUES (26)")
        conn.commit()
    finally:
        conn.close()

    SessionDB.reset_process_caches()
    db = SessionDB(db_path=db_path)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(tool_attempts)").fetchall()}
        assert "result_committed_at" in cols
        attempt = db.record_tool_attempt("s1", "c1", "terminal")
        assert db.list_unresolved_tool_attempts("s1")[0]["attempt_id"] == attempt
    finally:
        db.close()
