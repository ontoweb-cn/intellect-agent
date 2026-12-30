"""R-07: stable message identity and cursor pagination on session APIs."""

import asyncio
import json

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from intellect_state import (
    MESSAGE_MAX_AFTER_ID,
    MESSAGES_CURSOR_KIND,
    SESSIONS_CURSOR_KIND,
    SessionDB,
    decode_message_cursor,
    encode_message_cursor,
    encode_state_cursor,
)


class _Req:
    def __init__(self, *, query=None, session_id="s1"):
        self.query = query or {}
        self.headers = {}
        self.match_info = {"session_id": session_id}
        self.method = "GET"
        self.path_qs = "/api/sessions"
        self.remote = "127.0.0.1"
        self.transport = None

    def get(self, key, default=None):
        if key == "member_info":
            return None
        return default


@pytest.fixture()
def db(tmp_path):
    SessionDB.reset_process_caches()
    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


def _seed_messages(db, session_id="s1", count=5):
    db.create_session(session_id, "test")
    ids = []
    for i in range(count):
        ids.append(
            db.append_message(session_id, role="user", content=f"message-{i}")
        )
    return ids


def _json(response):
    return json.loads(response.text)


def test_messages_have_stable_uid_and_page_without_gaps(db):
    ids = _seed_messages(db)
    full = db.get_messages("s1")
    assert [m["message_uid"] for m in full] == [str(i) for i in ids]

    first = db.get_messages_page("s1", limit=2)
    assert [m["message_uid"] for m in first["messages"]] == [str(i) for i in ids[:2]]
    assert first["has_more"] is True
    assert first["next_cursor"] is not None

    second = db.get_messages_page("s1", limit=2, cursor=first["next_cursor"])
    third = db.get_messages_page("s1", limit=2, cursor=second["next_cursor"])
    got = [m["message_uid"] for m in first["messages"] + second["messages"] + third["messages"]]
    assert got == [str(i) for i in ids]
    assert second["has_more"] is True and third["has_more"] is False
    assert third["next_cursor"] is None


def test_message_page_defaults_to_full_history_and_rejects_bad_cursors(db):
    ids = _seed_messages(db, "s1", 3)
    full = db.get_messages_page("s1")
    assert [m["message_uid"] for m in full["messages"]] == [str(i) for i in ids]
    assert full["has_more"] is False and full["next_cursor"] is None
    assert full["limit"] is None

    with pytest.raises(ValueError):
        decode_message_cursor("not-a-cursor")
    with pytest.raises(ValueError):
        db.get_messages_page("s1", limit=0)
    with pytest.raises(ValueError):
        db.get_messages_page("s1", cursor=encode_message_cursor(1), after_id=1)


def test_api_messages_cursor_pagination_and_errors(db):
    _seed_messages(db, "s1", 3)
    adapter = APIServerAdapter(PlatformConfig())
    adapter._session_db = db

    page1 = asyncio.run(adapter._handle_session_messages(_Req(query={"limit": "2"})))
    body1 = _json(page1)
    assert page1.status == 200
    assert len(body1["data"]) == 2 and body1["has_more"] is True
    assert body1["next_cursor"]
    assert all(row["message_uid"] for row in body1["data"])

    page2 = asyncio.run(
        adapter._handle_session_messages(_Req(query={"limit": "2", "cursor": body1["next_cursor"]}))
    )
    body2 = _json(page2)
    assert [r["message_uid"] for r in body1["data"] + body2["data"]] == [
        m["message_uid"] for m in db.get_messages("s1")
    ]
    assert body2["has_more"] is False and body2["next_cursor"] is None

    full = _json(asyncio.run(adapter._handle_session_messages(_Req())))
    assert len(full["data"]) == 3 and full["next_cursor"] is None

    bad = asyncio.run(adapter._handle_session_messages(_Req(query={"cursor": "bad"})))
    assert bad.status == 400
    missing = asyncio.run(
        adapter._handle_session_messages(_Req(query={}, session_id="missing"))
    )
    assert missing.status == 404


def test_session_list_cursor_pages_do_not_repeat(db):
    for i in range(5):
        db.create_session(f"s{i}", "test")
        db.set_session_title(f"s{i}", f"session-{i}")
    adapter = APIServerAdapter(PlatformConfig())
    adapter._session_db = db

    seen = []
    cursor = None
    for _ in range(4):
        query = {"limit": "2"}
        if cursor:
            query["cursor"] = cursor
        resp = asyncio.run(adapter._handle_list_sessions(_Req(query=query)))
        body = _json(resp)
        assert resp.status == 200
        page_ids = [row["id"] for row in body["data"]]
        assert not (set(seen) & set(page_ids))
        seen.extend(page_ids)
        cursor = body.get("next_cursor")
        if not cursor:
            break
    assert set(seen) == {f"s{i}" for i in range(5)}
    # legacy offset/limit response keys remain present
    last = _json(asyncio.run(adapter._handle_list_sessions(_Req(query={"limit": "2"}))))
    assert {"limit", "offset", "has_more", "next_cursor"} <= set(last)


def test_api_messages_cross_session_cursor_and_after_id_bounds(db):
    _seed_messages(db, "s1", 3)
    _seed_messages(db, "s2", 2)
    adapter = APIServerAdapter(PlatformConfig())
    adapter._session_db = db

    page1 = asyncio.run(
        adapter._handle_session_messages(_Req(query={"limit": "2"}, session_id="s1"))
    )
    body1 = _json(page1)
    assert page1.status == 200
    cursor = body1["next_cursor"]
    assert cursor

    # A cursor minted for s1 cannot be replayed against s2.
    cross = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"limit": "2", "cursor": cursor}, session_id="s2")
        )
    )
    assert cross.status == 400
    assert "different session" in _json(cross)["error"]["message"].lower()

    # Same-session continuation still works and completes the keyset walk.
    page2 = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"limit": "2", "cursor": cursor}, session_id="s1")
        )
    )
    body2 = _json(page2)
    assert page2.status == 200
    assert [r["message_uid"] for r in body1["data"] + body2["data"]] == [
        m["message_uid"] for m in db.get_messages("s1")
    ]
    assert body2["has_more"] is False and body2["next_cursor"] is None

    # after_id must fit SQLite's signed 64-bit range.
    for bad in ("-1", str(MESSAGE_MAX_AFTER_ID + 1), str(2**63)):
        resp = asyncio.run(
            adapter._handle_session_messages(
                _Req(query={"after_id": bad}, session_id="s1")
            )
        )
        assert resp.status == 400
        assert _json(resp)["error"]["code"] == "invalid_after_id"
    for bad in ("abc", "1.5", ""):
        resp = asyncio.run(
            adapter._handle_session_messages(
                _Req(query={"after_id": bad}, session_id="s1")
            )
        )
        assert resp.status == 400

    max_ok = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"after_id": str(MESSAGE_MAX_AFTER_ID)}, session_id="s1")
        )
    )
    assert max_ok.status == 200
    assert _json(max_ok)["data"] == []
    assert _json(max_ok)["has_more"] is False

    # Forged oversized after_id inside a valid cursor envelope -> 400, not 500.
    forged = encode_state_cursor(MESSAGES_CURSOR_KIND, {"after_id": 10**30})
    forged_resp = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"cursor": forged}, session_id="s1")
        )
    )
    assert forged_resp.status == 400

    # cursor + after_id remains mutually exclusive.
    combo = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"cursor": cursor, "after_id": "1"}, session_id="s1")
        )
    )
    assert combo.status == 400


def test_api_sessions_scope_cursor_limit_zero_and_forged_cursor(db):
    for i in range(4):
        db.create_session(f"a{i}", "alpha" if i < 2 else "beta")
    adapter = APIServerAdapter(PlatformConfig())
    adapter._session_db = db

    first = _json(
        asyncio.run(
            adapter._handle_list_sessions(
                _Req(query={"limit": "1", "source": "alpha"})
            )
        )
    )
    cursor = first["next_cursor"]
    assert cursor

    second_resp = asyncio.run(
        adapter._handle_list_sessions(
            _Req(query={"limit": "1", "source": "alpha", "cursor": cursor})
        )
    )
    second = _json(second_resp)
    assert second_resp.status == 200
    assert {r["id"] for r in first["data"]} & {r["id"] for r in second["data"]} == set()

    # Cross-filter replay (source / include_children / offset) -> 400.
    cross = asyncio.run(
        adapter._handle_list_sessions(
            _Req(query={"limit": "1", "source": "beta", "cursor": cursor})
        )
    )
    assert cross.status == 400
    assert "scope" in _json(cross)["error"]["message"].lower()

    toggle = asyncio.run(
        adapter._handle_list_sessions(
            _Req(
                query={
                    "limit": "1",
                    "source": "alpha",
                    "include_children": "true",
                    "cursor": cursor,
                }
            )
        )
    )
    assert toggle.status == 400

    combo = asyncio.run(
        adapter._handle_list_sessions(
            _Req(query={"cursor": cursor, "offset": "1"})
        )
    )
    assert combo.status == 400

    # Forged huge numeric cursor fields -> 400 (never an uncaught OverflowError).
    forged = encode_state_cursor(
        SESSIONS_CURSOR_KIND,
        {
            "mode": "last_active",
            "started_at": 10**400,
            "last_active": 10**400,
            "id": "a0",
            "scope": "x",
        },
    )
    forged_resp = asyncio.run(
        adapter._handle_list_sessions(_Req(query={"cursor": forged}))
    )
    assert forged_resp.status == 400

    # limit=0 contract: empty page, exhausted, no cursor.
    zero_resp = asyncio.run(
        adapter._handle_list_sessions(_Req(query={"limit": "0"}))
    )
    zero = _json(zero_resp)
    assert zero_resp.status == 200
    assert zero["data"] == []
    assert zero["limit"] == 0
    assert zero["has_more"] is False
    assert zero["next_cursor"] is None

    unscoped_cursor = _json(
        asyncio.run(adapter._handle_list_sessions(_Req(query={"limit": "1"})))
    )["next_cursor"]
    assert unscoped_cursor
    zero_with_cursor = _json(
        asyncio.run(
            adapter._handle_list_sessions(
                _Req(query={"limit": "0", "cursor": unscoped_cursor})
            )
        )
    )
    assert zero_with_cursor["data"] == []
    assert zero_with_cursor["has_more"] is False
    assert zero_with_cursor["next_cursor"] is None


def test_api_handlers_return_400_for_overflow_and_type_errors(db, monkeypatch):
    _seed_messages(db, "s1", 2)
    adapter = APIServerAdapter(PlatformConfig())
    adapter._session_db = db

    def _boom(*args, **kwargs):
        raise OverflowError("integer too large")

    def _bad_type(*args, **kwargs):
        raise TypeError("unexpected type")

    monkeypatch.setattr(db, "list_sessions_page", _boom)
    resp = asyncio.run(adapter._handle_list_sessions(_Req(query={"limit": "2"})))
    assert resp.status == 400

    monkeypatch.setattr(db, "list_sessions_page", _bad_type)
    resp = asyncio.run(adapter._handle_list_sessions(_Req(query={"limit": "2"})))
    assert resp.status == 400

    monkeypatch.setattr(db, "get_messages_page", _boom)
    resp = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"limit": "2"}, session_id="s1")
        )
    )
    assert resp.status == 400

    monkeypatch.setattr(db, "get_messages_page", _bad_type)
    resp = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"limit": "2"}, session_id="s1")
        )
    )
    assert resp.status == 400

    # ValueError from the DB layer also maps to 400 (not 500).
    def _bad_value(*args, **kwargs):
        raise ValueError("cursor scope mismatch")

    monkeypatch.setattr(db, "get_messages_page", _bad_value)
    resp = asyncio.run(
        adapter._handle_session_messages(
            _Req(query={"cursor": "whatever"}, session_id="s1")
        )
    )
    assert resp.status == 400
