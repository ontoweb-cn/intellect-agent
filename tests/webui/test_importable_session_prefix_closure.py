"""Review fixes P2-14 / P3: importable prefix closure and parent lookup cache."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from intellect_state import SessionDB

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))


def _row(
    sid: str,
    *,
    parent=None,
    source="cli",
    session_source=None,
    end_reason=None,
    started_at=100.0,
    ended_at=None,
):
    return {
        "id": sid,
        "source": source,
        "session_source": session_source,
        "parent_session_id": parent,
        "end_reason": end_reason,
        "started_at": started_at,
        "ended_at": ended_at,
    }


def test_cli_close_root_alone_is_open_and_end_reason_is_case_insensitive():
    import api.agent_sessions as agent_sessions

    for end_reason in ("cli_close", " CLI_CLOSE ", "Cli_Close"):
        root = _row("root", end_reason=end_reason, ended_at=200.0)
        assert (
            agent_sessions._importable_session_raw_prefix_is_closed([root]) is False
        ), end_reason
    compression_root = _row("root-c", end_reason="compression", ended_at=200.0)
    assert (
        agent_sessions._importable_session_raw_prefix_is_closed([compression_root])
        is False
    )


def test_cli_close_root_with_continuation_child_in_prefix_is_closed():
    import api.agent_sessions as agent_sessions

    root = _row("root", end_reason=" cli_close ", ended_at=200.0)
    child = _row("tip", parent="root", started_at=300.0)
    assert (
        agent_sessions._importable_session_raw_prefix_is_closed([root, child])
        is True
    )
    # Child that is not a continuation (started before parent ended) leaves
    # the CLI-close segment without a continuation child -> still open.
    early_child = _row("early", parent="root", started_at=150.0)
    assert (
        agent_sessions._importable_session_raw_prefix_is_closed([root, early_child])
        is False
    )


def test_missing_non_continuation_parent_does_not_block_closure():
    import api.agent_sessions as agent_sessions

    child = _row("child", parent="parent", started_at=200.0)
    cases = [
        None,
        {"id": "parent", "source": "cli", "end_reason": None, "ended_at": None},
        {"id": "parent", "source": "cli", "end_reason": "completed", "ended_at": 100.0},
        # Continuation end_reason alone is not enough: boundary timestamp must
        # also make the child a continuation.
        {"id": "parent", "source": "cli", "end_reason": "compression", "ended_at": 500.0},
        {"id": "parent", "source": "cli", "end_reason": "cli_close", "ended_at": 500.0},
        # Different source cannot collapse under the parent.
        {"id": "parent", "source": "telegram", "end_reason": "compression", "ended_at": 100.0},
    ]
    for parent in cases:
        assert (
            agent_sessions._importable_session_raw_prefix_is_closed(
                [child],
                parent_lookup=lambda _pid, parent=parent: parent,
            )
            is True
        ), parent


def test_missing_continuation_parent_keeps_closure_open():
    import api.agent_sessions as agent_sessions

    child = _row("child", parent="parent", started_at=200.0)
    for end_reason in ("compression", "cli_close", " CLI_CLOSE "):
        parent = {
            "id": "parent",
            "source": "cli",
            "end_reason": end_reason,
            "ended_at": 100.0,
        }
        assert (
            agent_sessions._importable_session_raw_prefix_is_closed(
                [child],
                parent_lookup=lambda _pid, parent=parent: parent,
            )
            is False
        ), end_reason

    # A continuation parent excluded from the listing can never be admitted,
    # so it must not keep the prefix open.
    excluded_parent = {
        "id": "parent",
        "source": "cron",
        "end_reason": "compression",
        "ended_at": 100.0,
    }
    cron_child = _row("child", parent="parent", source="cron", started_at=200.0)
    assert (
        agent_sessions._importable_session_raw_prefix_is_closed(
            [cron_child],
            parent_lookup=lambda _pid: excluded_parent,
            exclude_sources=["cron"],
        )
        is True
    )


def test_parent_lookup_is_cached_per_missing_parent():
    import api.agent_sessions as agent_sessions

    lookup_calls = []
    parent = {"id": "parent", "source": "cli", "end_reason": None, "ended_at": None}

    def _lookup(parent_id):
        lookup_calls.append(parent_id)
        return parent if parent_id == "parent" else None

    rows = [
        _row("child-1", parent="parent"),
        _row("child-2", parent="parent"),
        _row("child-3", parent="parent"),
        _row("child-4", parent="missing-other"),
    ]
    assert (
        agent_sessions._importable_session_raw_prefix_is_closed(
            rows, parent_lookup=_lookup
        )
        is True
    )
    assert lookup_calls.count("parent") == 1
    assert lookup_calls.count("missing-other") == 1
    assert len(lookup_calls) == 2


def _add_session(
    db: SessionDB,
    sid: str,
    source: str,
    *,
    started_at: float,
    title: str | None = None,
    messages=(),
    last_ts: float | None = None,
    parent_session_id: str | None = None,
    ended_at: float | None = None,
    end_reason: str | None = None,
):
    db.create_session(
        sid,
        source,
        model="test-model",
        parent_session_id=parent_session_id,
    )
    if title:
        db.set_session_title(sid, title)
    db._conn.execute(
        "UPDATE sessions SET started_at = ?, ended_at = ?, end_reason = ? WHERE id = ?",
        (started_at, ended_at, end_reason, sid),
    )
    for idx, (role, content) in enumerate(messages):
        db.append_message(sid, role=role, content=content)
        if last_ts is not None:
            ts = last_ts - (len(messages) - 1 - idx) * 0.01
            db._conn.execute(
                "UPDATE messages SET timestamp = ? WHERE session_id = ? AND content = ?",
                (ts, sid, content),
            )


class _RecordingDb:
    def __init__(self, inner):
        self._inner = inner
        self.page_calls = 0

    def list_sessions_page(self, **kwargs):
        self.page_calls += 1
        return self._inner.list_sessions_page(**kwargs)

    def list_sessions_rich(self, **kwargs):
        return self._inner.list_sessions_rich(**kwargs)

    def get_session(self, session_id, **kwargs):
        return self._inner.get_session(session_id, **kwargs)

    def close(self):
        self._inner.close()


def _run_profile_reader(monkeypatch, db_path, *, page_size, **kwargs):
    import api.agent_sessions as agent_sessions
    import api.storage_bridge as storage_bridge

    handles = []

    def _open_db(profile=None):
        db = _RecordingDb(SessionDB(db_path=db_path))
        handles.append(db)
        return db

    monkeypatch.setattr(storage_bridge, "get_session_db", _open_db)
    monkeypatch.setattr(agent_sessions, "_IMPORTABLE_SESSION_PAGE_SIZE", page_size)
    result = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, **kwargs
    )
    return result, handles


def test_cli_close_chain_across_page_boundary_projects_tip(tmp_path, monkeypatch):
    SessionDB.reset_process_caches()
    db_path = tmp_path / "state.db"
    db = SessionDB(db_path=db_path)
    try:
        # Old DB shape: end_reason='cli_close' but ended_at is NULL, and the
        # root's activity sorts ahead of its continuation child. A page boundary
        # can therefore expose the root before its continuation child.
        _add_session(
            db,
            "close-root",
            "cli",
            started_at=100.0,
            ended_at=None,
            end_reason="cli_close",
            title="Close Root Title",
            messages=[("user", "root-u"), ("assistant", "root-a")],
            last_ts=500.0,
        )
        _add_session(
            db,
            "close-tip",
            "cli",
            started_at=300.0,
            parent_session_id="close-root",
            title="Close Tip",
            messages=[("user", "tip-u"), ("assistant", "tip-a")],
            last_ts=310.0,
        )
        for idx, last_ts in enumerate((450.0, 400.0, 350.0, 250.0, 200.0)):
            _add_session(
                db,
                f"vis-{idx}",
                "cli",
                started_at=200.0 + idx,
                title=f"Visible {idx}",
                messages=[("user", f"vis-u-{idx}"), ("assistant", f"vis-a-{idx}")],
                last_ts=last_ts,
            )
        db._conn.commit()
    finally:
        db.close()

    limited, limited_handles = _run_profile_reader(
        monkeypatch, db_path, page_size=2, limit=2
    )
    full, full_handles = _run_profile_reader(
        monkeypatch, db_path, page_size=2, limit=None
    )

    # The boundary page must keep fetching until the continuation child is
    # included, then project the merged tip.
    assert limited_handles[0].page_calls > 1
    assert [row["id"] for row in limited] == [row["id"] for row in full[:2]]
    assert "close-root" not in {row["id"] for row in limited}
    chain_rows = [row for row in full if row["id"] == "close-tip"]
    assert len(chain_rows) == 1
    chain = chain_rows[0]
    assert chain["title"] == "Close Root Title"
    assert chain["_lineage_root_id"] == "close-root"
    assert chain["_lineage_tip_id"] == "close-tip"
    assert chain["_compression_segment_count"] == 2


def test_non_continuation_parent_does_not_force_extra_page_fetches(
    tmp_path, monkeypatch
):
    SessionDB.reset_process_caches()
    db_path = tmp_path / "state.db"
    db = SessionDB(db_path=db_path)
    try:
        # Child row points at a plain (non-compression/non-cli_close) parent
        # that sorts much later. The parent link can never collapse the child,
        # so reaching the visible limit on page 1 must stop pagination.
        _add_session(
            db,
            "late-parent",
            "cli",
            started_at=100.0,
            title="Late Parent",
        )
        _add_session(
            db,
            "child-orphan",
            "cli",
            started_at=950.0,
            parent_session_id="late-parent",
            title="Child Orphan",
            messages=[("user", "child-u"), ("assistant", "child-a")],
            last_ts=990.0,
        )
        for idx, last_ts in enumerate((980.0, 970.0, 960.0, 950.0)):
            _add_session(
                db,
                f"vis-{idx}",
                "cli",
                started_at=300.0 + idx,
                title=f"Visible {idx}",
                messages=[("user", f"vis-u-{idx}"), ("assistant", f"vis-a-{idx}")],
                last_ts=last_ts,
            )
        db._conn.commit()
    finally:
        db.close()

    limited, handles = _run_profile_reader(
        monkeypatch, db_path, page_size=2, limit=2
    )
    full, _ = _run_profile_reader(monkeypatch, db_path, page_size=2, limit=None)

    assert handles[0].page_calls == 1
    assert [row["id"] for row in limited] == [row["id"] for row in full[:2]]
    assert limited[0]["id"] == "child-orphan"
    assert limited[0]["relationship_type"] == "child_session"


def test_legacy_sqlite_reader_cli_close_boundary_and_parent_lookup(tmp_path):
    SessionDB.reset_process_caches()
    db_path = tmp_path / "legacy.db"
    db = SessionDB(db_path=db_path)
    try:
        _add_session(
            db,
            "close-root",
            "cli",
            started_at=100.0,
            ended_at=None,
            end_reason="cli_close",
            title="Legacy Close Root",
            messages=[("user", "root-u"), ("assistant", "root-a")],
            last_ts=500.0,
        )
        _add_session(
            db,
            "close-tip",
            "cli",
            started_at=300.0,
            parent_session_id="close-root",
            title="Legacy Close Tip",
            messages=[("user", "tip-u"), ("assistant", "tip-a")],
            last_ts=310.0,
        )
        for idx, last_ts in enumerate((450.0, 400.0, 350.0)):
            _add_session(
                db,
                f"vis-{idx}",
                "cli",
                started_at=200.0 + idx,
                title=f"Visible {idx}",
                messages=[("user", f"vis-u-{idx}"), ("assistant", f"vis-a-{idx}")],
                last_ts=last_ts,
            )
        db._conn.commit()
    finally:
        db.close()

    import api.agent_sessions as agent_sessions

    agent_sessions._IMPORTABLE_SESSION_PAGE_SIZE = 2
    try:
        with pytest.warns(DeprecationWarning):
            limited = agent_sessions.read_importable_agent_session_rows(
                db_path, limit=2
            )
        with pytest.warns(DeprecationWarning):
            full = agent_sessions.read_importable_agent_session_rows(
                db_path, limit=None
            )
    finally:
        agent_sessions._IMPORTABLE_SESSION_PAGE_SIZE = 500

    assert [row["id"] for row in limited] == [row["id"] for row in full[:2]]
    assert "close-root" not in {row["id"] for row in limited}
    chain = next(row for row in full if row["id"] == "close-tip")
    assert chain["_lineage_root_id"] == "close-root"
    assert chain["_lineage_tip_id"] == "close-tip"
