"""R-04 durable tool-attempt markers and resume notice."""

import json
import logging
import sqlite3
from types import SimpleNamespace

import pytest

from agent.tool_attempts import (
    ToolAttemptWriteError,
    build_resume_tool_attempt_note,
    commit_pending_tool_attempts,
    consume_managed_tool_attempt_call,
    finish_tool_attempt,
    format_attempt_write_failure,
    format_unresolved_note,
    get_pending_tool_attempt_ids,
    get_tool_attempt_context,
    managed_tool_attempt_call,
    start_tool_attempt,
    tool_attempt_context,
)
from intellect_state import SessionDB


@pytest.fixture
def db(tmp_path):
    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


def test_attempt_lifecycle_marks_unknown_until_finished(db):
    attempt = db.record_tool_attempt("s1", "call_1", "write_file", started_at=100.0)
    assert attempt

    pending = db.list_unresolved_tool_attempts("s1")
    assert [row["attempt_id"] for row in pending] == [attempt]
    assert pending[0]["tool_name"] == "write_file"

    assert db.complete_tool_attempt(attempt, outcome="success", finished_at=101.0) is True
    assert db.list_unresolved_tool_attempts("s1") == []
    # Idempotent: a completed attempt can't be completed again.
    assert db.complete_tool_attempt(attempt) is False


def test_unresolved_attempt_query_is_session_scoped(db):
    db.record_tool_attempt("s1", "c1", "terminal")
    db.record_tool_attempt("s2", "c2", "send_message")
    assert [r["tool_name"] for r in db.list_unresolved_tool_attempts("s1")] == ["terminal"]
    assert [r["tool_name"] for r in db.list_unresolved_tool_attempts("s2")] == ["send_message"]


def test_reported_attempts_are_not_repeated(db):
    db.record_tool_attempt("s1", "c1", "write_file", started_at=1.0)
    db.record_tool_attempt("s1", "c2", "send_message", started_at=2.0)

    note = build_resume_tool_attempt_note(db, "s1")
    assert "write_file" in note and "send_message" in note
    assert "outcome is unknown" in note
    assert "before repeating any action" in note

    assert db.list_unresolved_tool_attempts("s1") == []
    assert build_resume_tool_attempt_note(db, "s1") == ""


def test_resume_note_handles_empty_and_many_names(db):
    assert build_resume_tool_attempt_note(None, "s1") == ""
    assert build_resume_tool_attempt_note(db, None) == ""
    assert format_unresolved_note([]) == ""

    for i in range(7):
        db.record_tool_attempt("s1", f"c{i}", f"tool_{i}", started_at=float(i))
    note = format_unresolved_note(db.list_unresolved_tool_attempts("s1"))
    assert "tool_0" in note and "tool_4" in note
    assert "2 more" in note
    assert "tool_6" not in note


def test_agent_helpers_record_and_finish(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "terminal")
    assert attempt
    assert len(db.list_unresolved_tool_attempts("s1")) == 1

    finish_tool_attempt(agent, attempt, outcome="success")
    assert db.list_unresolved_tool_attempts("s1") == []
    assert start_tool_attempt(SimpleNamespace(), "c", "terminal") is None
    # Nothing to finish is a silent no-op.
    finish_tool_attempt(agent, None)


class _RaisingRecordDB:
    def record_tool_attempt(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def complete_tool_attempt(self, *args, **kwargs):
        return True

    def list_unresolved_tool_attempts(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def mark_tool_attempts_notified(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")


class _EmptyRecordDB(_RaisingRecordDB):
    def record_tool_attempt(self, *args, **kwargs):
        return None


class _RaisingCompleteDB(_RaisingRecordDB):
    def complete_tool_attempt(self, *args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")


def test_start_tool_attempt_fails_closed_when_record_raises():
    agent = SimpleNamespace(_session_db=_RaisingRecordDB(), session_id="s1")
    with pytest.raises(ToolAttemptWriteError):
        start_tool_attempt(agent, "call_1", "terminal")


def test_start_tool_attempt_fails_closed_when_record_returns_empty():
    agent = SimpleNamespace(_session_db=_EmptyRecordDB(), session_id="s1")
    with pytest.raises(ToolAttemptWriteError):
        start_tool_attempt(agent, "call_1", "terminal")


def test_start_tool_attempt_skips_recording_without_persistent_session(db):
    # Either half of the persistence pair missing keeps the legacy
    # execute-without-recording behaviour.
    assert start_tool_attempt(
        SimpleNamespace(_session_db=db, session_id=""), "c", "terminal"
    ) is None
    assert start_tool_attempt(
        SimpleNamespace(_session_db=None, session_id="s1"), "c", "terminal"
    ) is None
    assert db.list_unresolved_tool_attempts("s1") == []


def test_attempt_write_failure_result_is_generic_json():
    payload = json.loads(format_attempt_write_failure("write_file"))
    error = payload["error"]
    assert "tool not started" in error
    assert "attempt record failed" in error
    assert "write_file" in error
    assert "database" not in error.lower()
    assert "OperationalError" not in error


def test_finish_tool_attempt_failure_is_warning_only(caplog):
    agent = SimpleNamespace(_session_db=_RaisingCompleteDB(), session_id="s1")
    with caplog.at_level(logging.WARNING, logger="agent.tool_attempts"):
        finish_tool_attempt(agent, "attempt-1", outcome="success")
    assert "tool attempt finish failed" in caplog.text


def test_resume_note_lookup_failure_is_fail_open(caplog):
    with caplog.at_level(logging.WARNING, logger="agent.tool_attempts"):
        note = build_resume_tool_attempt_note(_RaisingRecordDB(), "s1")
    assert note == ""
    assert "unresolved tool attempt lookup failed" in caplog.text


def test_attempt_context_snapshots_agent_and_resets(db):
    agent = SimpleNamespace(_session_db=db, session_id="sess-ctx")
    assert get_tool_attempt_context() is None
    with tool_attempt_context(agent) as ctx:
        assert get_tool_attempt_context() is ctx
        assert ctx.agent is agent
        assert ctx._session_db is db
        assert ctx.session_id == "sess-ctx"
        assert ctx.managed_call is False
    assert get_tool_attempt_context() is None


def test_managed_marker_is_noop_without_context():
    assert get_tool_attempt_context() is None
    with managed_tool_attempt_call():
        assert get_tool_attempt_context() is None
    with consume_managed_tool_attempt_call() as managed:
        assert managed is False


def test_managed_marker_one_shot_consumed_for_dispatch_and_restored(db):
    agent = SimpleNamespace(_session_db=db, session_id="sess-ctx")
    with tool_attempt_context(agent):
        with managed_tool_attempt_call():
            assert get_tool_attempt_context().managed_call is True
            with consume_managed_tool_attempt_call() as managed:
                assert managed is True
                # Inside the handler, nested/direct calls see the unmanaged
                # state so they can record their own attempts.
                assert get_tool_attempt_context().managed_call is False
            assert get_tool_attempt_context().managed_call is True
        assert get_tool_attempt_context().managed_call is False


# ── P2-12: two-phase finish / result-commit semantics ────────────────────


def test_complete_with_committed_false_stays_unresolved_until_commit(db):
    attempt = db.record_tool_attempt("s1", "call_1", "write_file")
    assert db.complete_tool_attempt(attempt, outcome="success", committed=False) is True

    pending = db.list_unresolved_tool_attempts("s1")
    assert [row["attempt_id"] for row in pending] == [attempt]
    assert pending[0]["status"] == "finished"
    assert pending[0]["outcome"] == "success"
    assert pending[0]["result_committed_at"] is None

    # A started row can never be committed; only finished-uncommitted rows.
    started = db.record_tool_attempt("s1", "call_2", "terminal")
    assert db.commit_tool_attempts([started]) == 0
    assert {row["attempt_id"] for row in db.list_unresolved_tool_attempts("s1")} == {
        attempt, started,
    }

    assert db.commit_tool_attempts([attempt]) == 1
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("s1")] == [started]
    # Idempotent: the committed row is no longer touched.
    assert db.commit_tool_attempts([attempt]) == 0


def test_finish_committed_false_tracks_pending_until_commit(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "terminal")
    finish_tool_attempt(agent, attempt, outcome="success", committed=False)

    assert get_pending_tool_attempt_ids(agent) == [attempt]
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("s1")] == [attempt]

    assert commit_pending_tool_attempts(agent) == 1
    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []


def test_finish_default_commits_immediately_without_pending(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "terminal")
    finish_tool_attempt(agent, attempt, outcome="success")

    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []
    assert commit_pending_tool_attempts(agent) == 0


def test_finish_tool_attempt_context_tracks_pending_on_underlying_agent(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    with tool_attempt_context(agent) as ctx:
        attempt = start_tool_attempt(ctx, "call_ctx", "write_file")
        finish_tool_attempt(ctx, attempt, outcome="success", committed=False)
        assert get_pending_tool_attempt_ids(ctx) == [attempt]

    # Both the context and the underlying agent resolve to the same store.
    assert get_pending_tool_attempt_ids(agent) == [attempt]
    assert commit_pending_tool_attempts(ctx) == 1
    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []


def test_finish_failure_does_not_track_pending():
    agent = SimpleNamespace(_session_db=_RaisingCompleteDB(), session_id="s1")
    finish_tool_attempt(agent, "attempt-1", outcome="success", committed=False)
    # The failed finish leaves the row unresolved; there is nothing safe to
    # mark committed later, so no pending entry is recorded.
    assert get_pending_tool_attempt_ids(agent) == []


def test_finish_noop_on_already_finished_attempt_does_not_track_pending(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "terminal")
    finish_tool_attempt(agent, attempt, outcome="success", committed=True)
    # Second finish returns False (row already finished) -> not tracked.
    finish_tool_attempt(agent, attempt, outcome="success", committed=False)
    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []


def test_commit_pending_failure_retains_pending_and_retries(db, monkeypatch, caplog):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "write_file")
    finish_tool_attempt(agent, attempt, outcome="success", committed=False)
    real_commit = db.commit_tool_attempts

    def _raising_commit(_ids):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "commit_tool_attempts", _raising_commit)
    with caplog.at_level(logging.WARNING, logger="agent.tool_attempts"):
        assert commit_pending_tool_attempts(agent) == 0
    assert "tool attempt commit failed" in caplog.text
    assert get_pending_tool_attempt_ids(agent) == [attempt]
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("s1")] == [attempt]

    monkeypatch.setattr(db, "commit_tool_attempts", real_commit)
    assert commit_pending_tool_attempts(agent) == 1
    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []


def test_commit_pending_incomplete_result_retains_pending(db, monkeypatch, caplog):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    attempt = start_tool_attempt(agent, "call_1", "write_file")
    finish_tool_attempt(agent, attempt, outcome="success", committed=False)
    monkeypatch.setattr(db, "commit_tool_attempts", lambda _ids: 0)

    with caplog.at_level(logging.WARNING, logger="agent.tool_attempts"):
        assert commit_pending_tool_attempts(agent) == 0
    assert "retaining pending" in caplog.text
    assert get_pending_tool_attempt_ids(agent) == [attempt]
    assert [row["attempt_id"] for row in db.list_unresolved_tool_attempts("s1")] == [attempt]


def test_commit_pending_without_pending_does_no_db_work():
    # _RaisingRecordDB has no commit_tool_attempts method: any DB access would
    # raise AttributeError and be logged as a warning, so assert it is unused.
    agent = SimpleNamespace(_session_db=_RaisingRecordDB(), session_id="s1")
    assert commit_pending_tool_attempts(agent) == 0
    assert commit_pending_tool_attempts(SimpleNamespace()) == 0
    assert commit_pending_tool_attempts(None) == 0


def test_pending_commit_is_thread_safe(db):
    import threading

    agent = SimpleNamespace(_session_db=db, session_id="s1")
    barrier = threading.Barrier(8)
    lock = threading.Lock()
    attempt_ids = []

    def _worker():
        barrier.wait()
        attempt = start_tool_attempt(agent, None, "write_file")
        finish_tool_attempt(agent, attempt, outcome="success", committed=False)
        with lock:
            attempt_ids.append(attempt)

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(attempt_ids) == 8
    assert sorted(get_pending_tool_attempt_ids(agent)) == sorted(attempt_ids)
    assert commit_pending_tool_attempts(agent) == 8
    assert get_pending_tool_attempt_ids(agent) == []
    assert db.list_unresolved_tool_attempts("s1") == []


# ── P2-12 / §5.3: resume note covers both unresolved states + truncation ──


def test_resume_note_covers_started_and_finished_uncommitted(db):
    agent = SimpleNamespace(_session_db=db, session_id="s1")
    started = start_tool_attempt(agent, "c1", "write_file")
    finished = start_tool_attempt(agent, "c2", "send_message")
    finish_tool_attempt(agent, finished, outcome="success", committed=False)

    unresolved = db.list_unresolved_tool_attempts("s1")
    assert {row["attempt_id"] for row in unresolved} == {started, finished}
    assert {row["status"] for row in unresolved} == {"started", "finished"}

    note = build_resume_tool_attempt_note(db, "s1")
    assert "write_file" in note and "send_message" in note
    assert "outcome is unknown" in note
    assert "may not have been saved" in note
    assert "before repeating any action" in note

    # One-shot: both states are marked notified and not repeated.
    assert db.list_unresolved_tool_attempts("s1") == []
    assert build_resume_tool_attempt_note(db, "s1") == ""


def test_resume_note_reports_truncation_beyond_limit(db):
    for i in range(23):
        db.record_tool_attempt("s1", f"c{i}", f"tool_{i % 3}", started_at=float(i))

    note = build_resume_tool_attempt_note(db, "s1")
    assert "outcome is unknown" in note
    assert "Additional unresolved tool calls remain" in note
    # Only the 20 rows included in the notice were marked; the rest are
    # reported on a later resume rather than silently marked.
    remaining = db.list_unresolved_tool_attempts("s1")
    assert len(remaining) == 3

    note2 = build_resume_tool_attempt_note(db, "s1")
    assert "tool_" in note2
    assert "Additional unresolved tool calls remain" not in note2
    assert db.list_unresolved_tool_attempts("s1") == []


def test_resume_note_falls_back_for_legacy_db_without_limit_kwarg():
    class _LegacyDB:
        def __init__(self):
            self.notified = []

        def list_unresolved_tool_attempts(self, session_id, *, only_unnotified=True):
            return [
                {"attempt_id": "a1", "tool_name": "write_file", "status": "started"},
            ]

        def mark_tool_attempts_notified(self, attempt_ids):
            self.notified.extend(attempt_ids)
            return len(attempt_ids)

    legacy = _LegacyDB()
    note = build_resume_tool_attempt_note(legacy, "s1")
    assert "write_file" in note
    assert "outcome is unknown" in note
    assert legacy.notified == ["a1"]
