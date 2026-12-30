"""R-07 residual: importable agent session rows paginate without limit*8 truncation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from intellect_state import SessionDB

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))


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
        "UPDATE sessions SET started_at = ? WHERE id = ?",
        (started_at, sid),
    )
    if ended_at is not None or end_reason is not None:
        db._conn.execute(
            "UPDATE sessions SET ended_at = ?, end_reason = ? WHERE id = ?",
            (ended_at, end_reason, sid),
        )
    for idx, (role, content) in enumerate(messages):
        db.append_message(sid, role=role, content=content)
        if last_ts is not None:
            # Spread timestamps slightly so the newest row defines last_activity.
            ts = last_ts - (len(messages) - 1 - idx) * 0.01
            db._conn.execute(
                "UPDATE messages SET timestamp = ? WHERE session_id = ? AND content = ?",
                (ts, sid, content),
            )


@pytest.fixture
def seeded_db(tmp_path):
    SessionDB.reset_process_caches()
    db_path = tmp_path / "state.db"
    db = SessionDB(db_path=db_path)
    try:
        # Excluded sources with very recent activity (filtered by exclude_sources).
        for i in range(6):
            _add_session(
                db,
                f"cron-{i}",
                "cron",
                started_at=6000.0 + i,
                title=f"Cron {i}",
                messages=[("user", f"cron-u-{i}"), ("assistant", f"cron-a-{i}")],
                last_ts=6000.0 + i,
            )
            _add_session(
                db,
                f"webui-{i}",
                "webui",
                started_at=6100.0 + i,
                title=f"WebUI {i}",
                messages=[("user", f"webui-u-{i}"), ("assistant", f"webui-a-{i}")],
                last_ts=6100.0 + i,
            )
        # Empty CLI sessions: newest candidates that projection must filter out.
        for i in range(20):
            _add_session(
                db,
                f"empty-{i}",
                "cli",
                started_at=5000.0 + i,
                title=f"Empty {i}",
            )
        # A compression chain (root has no messages; tip has two) that must
        # collapse into one visible conversation.
        _add_session(
            db,
            "chain-root",
            "cli",
            started_at=3000.0,
            title="Chain Root Title",
            ended_at=3100.0,
            end_reason="compression",
        )
        _add_session(
            db,
            "chain-tip",
            "cli",
            started_at=3200.0,
            title="Chain Tip Title",
            parent_session_id="chain-root",
            messages=[("user", "chain-u"), ("assistant", "chain-a")],
            last_ts=4000.0,
        )
        # Visible standalone CLI conversations.
        for i in range(8):
            _add_session(
                db,
                f"vis-{i}",
                "cli",
                started_at=100.0 + i,
                title=f"Visible {i}",
                messages=[("user", f"vis-u-{i}"), ("assistant", f"vis-a-{i}")],
                last_ts=200.0 + i,
            )
        db._conn.commit()
    finally:
        db.close()
    return db_path


def _profile_reader(monkeypatch, db_path):
    import api.storage_bridge as storage_bridge

    monkeypatch.setattr(
        storage_bridge,
        "get_session_db",
        lambda profile=None: SessionDB(db_path=db_path),
    )


def test_profile_reader_returns_limit_visible_rows_past_filtered_candidates(
    monkeypatch, seeded_db
):
    import api.agent_sessions as agent_sessions

    _profile_reader(monkeypatch, seeded_db)

    limited = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=3
    )
    assert len(limited) == 3
    assert [row["id"] for row in limited] == [
        "chain-tip",
        "vis-7",
        "vis-6",
    ]
    chain = limited[0]
    assert chain["title"] == "Chain Root Title"
    assert chain["_lineage_root_id"] == "chain-root"
    assert chain["_lineage_tip_id"] == "chain-tip"
    assert chain["_compression_segment_count"] == 2
    assert chain["session_source"] == "cli"
    assert chain["raw_source"] == "cli"
    assert chain["source_label"] == "CLI"
    assert chain["actual_message_count"] == 2
    assert "actual_user_message_count" in chain

    # The old candidate_limit=max(limit*8, limit) for limit=3 (24 rows) only
    # saw excluded/empty rows and returned zero visible rows.
    all_visible = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=None
    )
    assert [row["id"] for row in all_visible] == [
        "chain-tip",
        "vis-7",
        "vis-6",
        "vis-5",
        "vis-4",
        "vis-3",
        "vis-2",
        "vis-1",
        "vis-0",
    ]
    # Compression segments never leak as standalone rows.
    assert "chain-root" not in {row["id"] for row in all_visible}

    assert (
        agent_sessions.read_importable_agent_session_rows_for_profile(None, limit=0)
        == []
    )


def test_profile_reader_loops_keyset_pages_and_preserves_chain_boundary(
    monkeypatch, seeded_db
):
    import api.agent_sessions as agent_sessions

    _profile_reader(monkeypatch, seeded_db)
    monkeypatch.setattr(agent_sessions, "_IMPORTABLE_SESSION_PAGE_SIZE", 4)

    limited = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=3
    )
    assert [row["id"] for row in limited] == ["chain-tip", "vis-7", "vis-6"]

    all_visible = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=None
    )
    assert len(all_visible) == 9
    assert [row["id"] for row in all_visible] == [
        "chain-tip",
        "vis-7",
        "vis-6",
        "vis-5",
        "vis-4",
        "vis-3",
        "vis-2",
        "vis-1",
        "vis-0",
    ]


def test_profile_reader_page_cursor_calls_are_used(monkeypatch, seeded_db):
    """The reader must walk list_sessions_page cursors instead of list_sessions_rich."""

    class _RecordingDb:
        def __init__(self, inner):
            self._inner = inner
            self.page_calls = []
            self.rich_calls = 0

        def list_sessions_page(self, **kwargs):
            self.page_calls.append(kwargs)
            return self._inner.list_sessions_page(**kwargs)

        def list_sessions_rich(self, **kwargs):
            self.rich_calls += 1
            return self._inner.list_sessions_rich(**kwargs)

        def get_session(self, session_id, **kwargs):
            return self._inner.get_session(session_id, **kwargs)

        def close(self):
            self._inner.close()

    import api.agent_sessions as agent_sessions

    handles = []

    def _open_db(profile=None):
        db = _RecordingDb(SessionDB(db_path=seeded_db))
        handles.append(db)
        return db

    import api.storage_bridge as storage_bridge

    monkeypatch.setattr(storage_bridge, "get_session_db", _open_db)
    monkeypatch.setattr(agent_sessions, "_IMPORTABLE_SESSION_PAGE_SIZE", 5)

    rows = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=3
    )
    assert [row["id"] for row in rows] == ["chain-tip", "vis-7", "vis-6"]
    assert handles
    db = handles[0]
    assert db.rich_calls == 0
    assert len(db.page_calls) >= 2
    assert db.page_calls[0]["cursor"] is None
    assert all(
        call["exclude_sources"] == ["cron", "webui"] for call in db.page_calls
    )
    assert all(call["include_children"] is True for call in db.page_calls)
    assert all(call["project_compression_tips"] is False for call in db.page_calls)
    assert all(call["order_by_last_active"] is True for call in db.page_calls)
    assert db.page_calls[1]["cursor"]
    assert db.page_calls[1]["cursor"] != db.page_calls[0]["cursor"]


def test_profile_reader_exclude_sources_none_keeps_cron_and_webui(monkeypatch, seeded_db):
    import api.agent_sessions as agent_sessions

    _profile_reader(monkeypatch, seeded_db)
    rows = agent_sessions.read_importable_agent_session_rows_for_profile(
        None, limit=None, exclude_sources=None
    )
    ids = {row["id"] for row in rows}
    assert {f"cron-{i}" for i in range(6)} <= ids
    assert {f"webui-{i}" for i in range(6)} <= ids
    assert "chain-tip" in ids
    assert not any(row_id.startswith("empty-") for row_id in ids)


def test_legacy_raw_sqlite_reader_is_not_truncated_and_collapses_chains(monkeypatch, seeded_db):
    import api.agent_sessions as agent_sessions

    monkeypatch.setattr(agent_sessions, "_IMPORTABLE_SESSION_PAGE_SIZE", 3)
    with pytest.warns(DeprecationWarning):
        limited = agent_sessions.read_importable_agent_session_rows(seeded_db, limit=3)
    assert [row["id"] for row in limited] == ["chain-tip", "vis-7", "vis-6"]
    assert limited[0]["title"] == "Chain Root Title"
    assert limited[0]["_lineage_root_id"] == "chain-root"
    assert limited[0]["_compression_segment_count"] == 2
    assert limited[0]["actual_user_message_count"] == 1

    with pytest.warns(DeprecationWarning):
        all_visible = agent_sessions.read_importable_agent_session_rows(
            seeded_db, limit=None
        )
    assert [row["id"] for row in all_visible] == [
        "chain-tip",
        "vis-7",
        "vis-6",
        "vis-5",
        "vis-4",
        "vis-3",
        "vis-2",
        "vis-1",
        "vis-0",
    ]

    with pytest.warns(DeprecationWarning):
        excluded_opt_out = agent_sessions.read_importable_agent_session_rows(
            seeded_db, limit=None, exclude_sources=None
        )
    ids = {row["id"] for row in excluded_opt_out}
    assert {f"cron-{i}" for i in range(6)} <= ids
    assert {f"webui-{i}" for i in range(6)} <= ids
    assert not any(row_id.startswith("empty-") for row_id in ids)
