"""R-07 state pagination: cursor bounds, session/scope binding, limit=0.

Covers the SessionDB side of the review findings in §5.6: forged/oversized
cursors must raise ValueError (never OverflowError), message cursors are bound
to their session, session cursors are bound to their filter/sort scope, and
``limit=0`` returns an exhausted empty page.
"""

from __future__ import annotations

import time

import pytest

from intellect_state import (
    MESSAGE_MAX_AFTER_ID,
    MESSAGES_CURSOR_KIND,
    SESSIONS_CURSOR_KIND,
    SessionDB,
    _cursor_float,
    decode_message_cursor,
    decode_session_cursor,
    encode_message_cursor,
    encode_session_cursor,
    encode_state_cursor,
)


@pytest.fixture()
def db(tmp_path):
    SessionDB.reset_process_caches()
    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


# ── _cursor_float / forged numeric fields ───────────────────────────────────


def test_cursor_float_rejects_overflow_and_non_finite():
    assert _cursor_float({"x": 1.5}, "x") == 1.5
    assert _cursor_float({"x": 2}, "x") == 2.0
    for bad in (
        10**400,
        -(10**400),
        float("inf"),
        float("-inf"),
        float("nan"),
        True,
        "1.0",
        None,
    ):
        with pytest.raises(ValueError):
            _cursor_float({"x": bad}, "x")


def test_forged_session_cursor_overflow_is_value_error_not_overflow_error(db):
    forged = encode_state_cursor(
        SESSIONS_CURSOR_KIND,
        {"mode": "started_at", "started_at": 10**400, "id": "s1"},
    )
    with pytest.raises(ValueError):
        decode_session_cursor(forged, order_by_last_active=False)
    with pytest.raises(ValueError):
        db.list_sessions_page(cursor=forged)

    forged_last_active = encode_state_cursor(
        SESSIONS_CURSOR_KIND,
        {
            "mode": "last_active",
            "last_active": 10**400,
            "started_at": 1.0,
            "id": "s1",
        },
    )
    with pytest.raises(ValueError):
        decode_session_cursor(forged_last_active, order_by_last_active=True)
    with pytest.raises(ValueError):
        db.list_sessions_page(order_by_last_active=True, cursor=forged_last_active)


# ── message cursor bounds + session binding ─────────────────────────────────


def test_message_cursor_bounds():
    assert decode_message_cursor(encode_message_cursor(0)) == 0
    assert decode_message_cursor(encode_message_cursor(MESSAGE_MAX_AFTER_ID)) == MESSAGE_MAX_AFTER_ID

    for bad in (-1, MESSAGE_MAX_AFTER_ID + 1, 2**63, 10**30):
        forged = encode_state_cursor(MESSAGES_CURSOR_KIND, {"after_id": bad})
        with pytest.raises(ValueError):
            decode_message_cursor(forged)

    for bad in (True, "1", 1.5, None):
        forged = encode_state_cursor(MESSAGES_CURSOR_KIND, {"after_id": bad})
        with pytest.raises(ValueError):
            decode_message_cursor(forged)

    # Malformed base64 / wrong kind / non-dict payloads stay ValueError.
    for bad_cursor in ("not-a-cursor", "", "!!!", "aGVsbG8"):
        with pytest.raises(ValueError):
            decode_message_cursor(bad_cursor)
    with pytest.raises(ValueError):
        decode_message_cursor(encode_state_cursor(SESSIONS_CURSOR_KIND, {"id": "s1"}))


def test_message_cursor_session_binding(db):
    db.create_session("s1", "test")
    db.create_session("s2", "test")
    s1_ids = [db.append_message("s1", role="user", content=f"m{i}") for i in range(3)]
    db.append_message("s2", role="user", content="other")

    page1 = db.get_messages_page("s1", limit=2)
    assert [m["id"] for m in page1["messages"]] == s1_ids[:2]
    cursor = page1["next_cursor"]
    assert cursor

    # Bound cursor validates against its own session and decodes for direct
    # callers that do not pass an expectation.
    assert decode_message_cursor(cursor, expected_session_id="s1") == s1_ids[1]
    assert decode_message_cursor(cursor) == s1_ids[1]
    with pytest.raises(ValueError):
        decode_message_cursor(cursor, expected_session_id="s2")
    with pytest.raises(ValueError):
        db.get_messages_page("s2", cursor=cursor)
    with pytest.raises(ValueError):
        db.get_messages_page("s2", limit=2, cursor=cursor)

    # Same-session replay continues the keyset without gaps.
    page2 = db.get_messages_page("s1", cursor=cursor)
    assert [m["id"] for m in page2["messages"]] == s1_ids[2:]
    assert page2["has_more"] is False and page2["next_cursor"] is None

    # Legacy unbound cursors still decode for one-arg callers, but the
    # session-bound page API requires a matching binding.
    unbound = encode_message_cursor(s1_ids[0])
    assert decode_message_cursor(unbound) == s1_ids[0]
    with pytest.raises(ValueError):
        decode_message_cursor(unbound, expected_session_id="s1")
    with pytest.raises(ValueError):
        db.get_messages_page("s1", cursor=unbound)

    # Encoding validates an explicit binding.
    with pytest.raises(ValueError):
        encode_message_cursor(1, session_id="")
    with pytest.raises(ValueError):
        encode_message_cursor(1, session_id=123)  # type: ignore[arg-type]


def test_get_messages_page_after_id_bounds(db):
    db.create_session("s1", "test")
    ids = [db.append_message("s1", role="user", content=f"m{i}") for i in range(2)]

    for bad in (-1, MESSAGE_MAX_AFTER_ID + 1, 2**63):
        with pytest.raises(ValueError):
            db.get_messages_page("s1", after_id=bad)
    for bad in (True, "1", 1.5):
        with pytest.raises(ValueError):
            db.get_messages_page("s1", after_id=bad)  # type: ignore[arg-type]
    for bad_limit in (MESSAGE_MAX_AFTER_ID, MESSAGE_MAX_AFTER_ID + 1, 10**30):
        with pytest.raises(ValueError):
            db.get_messages_page("s1", limit=bad_limit)

    # The SQLite 64-bit upper bound itself is accepted and simply matches no rows.
    empty = db.get_messages_page("s1", after_id=MESSAGE_MAX_AFTER_ID)
    assert empty["messages"] == [] and empty["has_more"] is False
    assert empty["next_cursor"] is None

    # In-range after_id still pages correctly with a bound next_cursor.
    after_first = db.get_messages_page("s1", after_id=ids[0])
    assert [m["id"] for m in after_first["messages"]] == ids[1:]
    assert after_first["next_cursor"] is None


# ── session cursor scope binding ────────────────────────────────────────────


def test_session_cursor_scope_binding_rejects_cross_filter_replay(db):
    for i, source in enumerate(("a", "a", "b", "b", "c")):
        db.create_session(f"s{i}", source)

    first = db.list_sessions_page(source="a", limit=1)
    assert first["has_more"] is True
    cursor = first["next_cursor"]
    assert cursor

    # Same filter/order scope continues.
    second = db.list_sessions_page(source="a", limit=1, cursor=cursor)
    assert second["sessions"] and second["sessions"][0]["id"] != first["sessions"][0]["id"]

    for kwargs in (
        {"source": "b"},
        {"source": None},
        {"source": "a", "include_children": True},
        {"source": "a", "project_compression_tips": False},
        {"source": "a", "member_id": "member-1"},
        {"source": "a", "order_by_last_active": False},
    ):
        with pytest.raises(ValueError):
            db.list_sessions_page(limit=1, cursor=cursor, **kwargs)


def test_session_cursor_exclude_sources_scope_normalized(db):
    for i, source in enumerate(("a", "b", "c", "d", "e")):
        db.create_session(f"s{i}", source)

    first = db.list_sessions_page(exclude_sources=["c", "b"], limit=1)
    assert first["has_more"] is True
    cursor = first["next_cursor"]
    assert cursor

    # Same effective filter expressed in a different order/with duplicates.
    second = db.list_sessions_page(
        exclude_sources=["b", "c", "c"], limit=1, cursor=cursor
    )
    assert second["sessions"]
    assert second["sessions"][0]["id"] != first["sessions"][0]["id"]

    with pytest.raises(ValueError):
        db.list_sessions_page(exclude_sources=["c"], limit=1, cursor=cursor)
    with pytest.raises(ValueError):
        db.list_sessions_page(exclude_sources=None, limit=1, cursor=cursor)


def test_session_cursor_scope_helpers_keep_legacy_compat():
    legacy = encode_session_cursor(
        last_active=None,
        started_at=123.5,
        session_id="s1",
        order_by_last_active=False,
    )
    decoded = decode_session_cursor(legacy, order_by_last_active=False)
    assert decoded == {"mode": "started_at", "started_at": 123.5, "id": "s1"}

    legacy_last = encode_session_cursor(
        last_active=200.0,
        started_at=123.5,
        session_id="s1",
        order_by_last_active=True,
    )
    assert decode_session_cursor(legacy_last, order_by_last_active=True)["last_active"] == 200.0

    scoped = encode_session_cursor(
        last_active=200.0,
        started_at=123.5,
        session_id="s1",
        order_by_last_active=True,
        scope="fingerprint-1",
    )
    assert decode_session_cursor(
        scoped, order_by_last_active=True, expected_scope="fingerprint-1"
    )["scope"] == "fingerprint-1"
    with pytest.raises(ValueError):
        decode_session_cursor(
            scoped, order_by_last_active=True, expected_scope="fingerprint-2"
        )
    # Missing binding is rejected whenever an expectation is given.
    with pytest.raises(ValueError):
        decode_session_cursor(
            legacy_last, order_by_last_active=True, expected_scope="fingerprint-1"
        )

    with pytest.raises(ValueError):
        encode_session_cursor(
            last_active=None,
            started_at=1.0,
            session_id="s1",
            order_by_last_active=False,
            scope="",
        )


def test_list_sessions_page_rejects_legacy_unscoped_cursor(db):
    db.create_session("s1", "cli")
    db.create_session("s2", "cli")
    legacy = encode_session_cursor(
        last_active=time.time(),
        started_at=time.time(),
        session_id="s2",
        order_by_last_active=True,
    )
    with pytest.raises(ValueError, match="scope"):
        db.list_sessions_page(limit=1, cursor=legacy)


# ── limit=0 contract and offset/cursor exclusion ────────────────────────────


def test_limit_zero_returns_exhausted_empty_page(db):
    db.create_session("s1", "cli")
    db.create_session("s2", "cli")

    assert db.list_sessions_page(limit=0) == {
        "sessions": [],
        "has_more": False,
        "next_cursor": None,
    }
    assert db.list_sessions_page(limit=0, offset=1) == {
        "sessions": [],
        "has_more": False,
        "next_cursor": None,
    }
    assert db._list_sessions_rich_page(limit=0) == ([], False, None)
    assert db.list_sessions_rich(limit=0) == []

    cursor = db.list_sessions_page(limit=1)["next_cursor"]
    assert cursor
    assert db.list_sessions_page(limit=0, cursor=cursor) == {
        "sessions": [],
        "has_more": False,
        "next_cursor": None,
    }
    assert db._list_sessions_rich_page(
        limit=0, cursor=cursor, order_by_last_active=True
    ) == ([], False, None)

    with pytest.raises(ValueError):
        db.list_sessions_page(limit=-1)
    with pytest.raises(ValueError):
        db._list_sessions_rich_page(limit=-1)
    for bad in (MESSAGE_MAX_AFTER_ID, MESSAGE_MAX_AFTER_ID + 1, 10**30):
        with pytest.raises(ValueError):
            db.list_sessions_page(limit=bad)
    with pytest.raises(ValueError):
        db.list_sessions_page(offset=MESSAGE_MAX_AFTER_ID + 1)
    with pytest.raises(ValueError):
        db.list_sessions_page(limit=0, cursor="bad")


def test_cursor_offset_mutual_exclusion_still_enforced(db):
    db.create_session("s1", "cli")
    db.create_session("s2", "cli")
    cursor = db.list_sessions_page(limit=1)["next_cursor"]
    assert cursor

    with pytest.raises(ValueError):
        db.list_sessions_page(cursor=cursor, offset=1)
    with pytest.raises(ValueError):
        db._list_sessions_rich_page(cursor=cursor, offset=1)
    with pytest.raises(ValueError):
        db.list_sessions_page(offset=-1)
    with pytest.raises(ValueError):
        db._list_sessions_rich_page(offset=-1)

    # offset=0 with cursor is allowed; legacy offset-only paging still works.
    assert db.list_sessions_page(cursor=cursor, offset=0)["sessions"]
    offset_page = db.list_sessions_page(limit=1, offset=1)
    assert len(offset_page["sessions"]) == 1
    assert offset_page["has_more"] is False
    assert offset_page["next_cursor"] is None


# ── keyset pagination regression under scopes ───────────────────────────────


def test_keyset_pages_match_full_listing_for_scopes(db):
    for i, source in enumerate(("a", "a", "a", "b", "b", "c")):
        db.create_session(f"k{i}", source)
    # Child session: hidden unless include_children=True.
    db.create_session("k_child", "a", parent_session_id="k0")
    db.append_message("k1", role="user", content="hello")
    db.append_message("k4", role="user", content="world")

    cases = [
        {"source": "a", "order_by_last_active": True},
        {"source": "a", "include_children": True, "order_by_last_active": True},
        {"source": None, "exclude_sources": ["b"], "order_by_last_active": True},
        {"source": None, "order_by_last_active": False},
        {"source": None, "order_by_last_active": True},
    ]
    for case in cases:
        full = db.list_sessions_rich(limit=100, **case)
        full_ids = [s["id"] for s in full]
        assert len(full_ids) == len(set(full_ids))

        walk = []
        cursor = None
        for _ in range(20):
            page = db.list_sessions_page(limit=2, cursor=cursor, **case)
            walk.extend(s["id"] for s in page["sessions"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"]
            cursor = page["next_cursor"]
        assert walk == full_ids, case
