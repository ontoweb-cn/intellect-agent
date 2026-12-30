"""R-07: WebUI /api/sessions optional cursor pagination."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode, urlparse

import pytest

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))


def _sessions():
    return [
        {"session_id": "s1", "updated_at": 100.0, "title": "one"},
        {"session_id": "s2", "updated_at": 200.0, "title": "two"},
        {"session_id": "s3", "updated_at": 300.0, "title": "three"},
        {"session_id": "s4", "updated_at": 400.0, "title": "four"},
        {"session_id": "s5", "updated_at": 500.0, "title": "five"},
    ]


def _run(routes_mod, path: str, sessions=None, settings=None, dedupe=None):
    calls = []
    diag = SimpleNamespace(stage=lambda *a, **k: None, finish=lambda: None)
    dedupe_fn = dedupe if dedupe is not None else (lambda rows: rows)
    with (
        patch.object(routes_mod, "all_sessions", return_value=sessions if sessions is not None else _sessions()),
        patch.object(routes_mod, "_reconcile_stale_stream_state_for_session_rows", return_value=False),
        patch.object(routes_mod, "load_settings", return_value=settings or {"show_cli_sessions": False}),
        patch("api.profiles.is_profile_management_enabled", return_value=False),
        patch("api.profiles.get_active_profile_name", return_value="default"),
        patch.object(routes_mod, "_profiles_match", return_value=True),
        patch.object(routes_mod, "get_cli_sessions", return_value=[]),
        patch.object(routes_mod, "is_cli_session_row_visible", return_value=True),
        patch.object(
            routes_mod,
            "_keep_latest_messaging_session_per_source",
            side_effect=dedupe_fn,
        ),
        patch.object(routes_mod, "_redact_text", side_effect=lambda s: s),
        patch.object(routes_mod, "_session_attention_summary", return_value=None),
        patch.object(routes_mod, "j", side_effect=lambda h, p, **k: calls.append((p, k)) or True),
        patch.object(routes_mod.RequestDiagnostics, "maybe_start", return_value=diag),
        patch("api.session_visibility.apply_member_scope_to_session_rows", side_effect=lambda rows: rows),
    ):
        routes_mod.handle_get(MagicMock(), urlparse(path))
    return calls[-1]


@pytest.fixture
def routes_mod():
    import api.routes as routes

    return routes


def test_default_response_is_full_and_has_paging_fields(routes_mod):
    payload, _ = _run(routes_mod, "/api/sessions")
    assert [s["session_id"] for s in payload["sessions"]] == ["s5", "s4", "s3", "s2", "s1"]
    assert payload["limit"] is None
    assert payload["has_more"] is False
    assert payload["next_cursor"] is None


def test_cursor_pages_do_not_repeat(routes_mod):
    seen = []
    cursor = None
    for _ in range(4):
        query = {"limit": "2"}
        if cursor:
            query["cursor"] = cursor
        payload, meta = _run(routes_mod, "/api/sessions?" + urlencode(query))
        ids = [s["session_id"] for s in payload["sessions"]]
        assert not (set(seen) & set(ids))
        seen.extend(ids)
        assert payload["limit"] == 2
        cursor = payload["next_cursor"]
        if not cursor:
            assert payload["has_more"] is False
            break
        assert payload["has_more"] is True
    assert seen == ["s5", "s4", "s3", "s2", "s1"]


def test_cursor_without_limit_uses_default_page(routes_mod):
    first, _ = _run(routes_mod, "/api/sessions?limit=2")
    payload, _ = _run(routes_mod, "/api/sessions?" + urlencode({"cursor": first["next_cursor"]}))
    assert payload["limit"] == 50
    assert len(payload["sessions"]) == 3
    assert payload["has_more"] is False


def test_invalid_limit_and_cursor_return_400(routes_mod):
    for path in ("/api/sessions?limit=0", "/api/sessions?limit=501",
                 "/api/sessions?cursor=not-a-cursor"):
        payload, meta = _run(routes_mod, path)
        assert meta.get("status") == 400
        assert "error" in payload


def _rich_sessions():
    return [
        {"session_id": "a", "updated_at": 500.0, "title": "Alpha", "project_id": "p1"},
        {"session_id": "b", "updated_at": 400.0, "title": "Beta", "project_id": "p2", "archived": True},
        {"session_id": "c", "updated_at": 300.0, "title": "Gamma"},
        {"session_id": "d", "updated_at": 200.0, "title": "Delta", "project_id": "p1"},
    ]


def test_title_search_project_archive_filters_and_counts(routes_mod):
    payload, _ = _run(routes_mod, "/api/sessions?include_archived=0&limit=2",
                       sessions=_rich_sessions())
    assert [s["session_id"] for s in payload["sessions"]] == ["a", "c"]
    assert payload["total"] == 3
    assert payload["has_more"] is True
    assert payload["counts"] == {"webui": 4, "cli": 0, "archived": 1, "unassigned": 1}

    payload, _ = _run(routes_mod, "/api/sessions?include_archived=1&project_id=p1",
                      sessions=_rich_sessions())
    assert [s["session_id"] for s in payload["sessions"]] == ["a", "d"]
    assert payload["total"] == 2
    assert payload["counts"]["archived"] == 0

    payload, _ = _run(routes_mod, "/api/sessions?include_archived=1&project_id=__none__",
                      sessions=_rich_sessions())
    assert [s["session_id"] for s in payload["sessions"]] == ["c"]

    payload, _ = _run(routes_mod, "/api/sessions?q=ALP", sessions=_rich_sessions())
    assert [s["session_id"] for s in payload["sessions"]] == ["a"]
    assert payload["total"] == 1


def test_source_filter_and_focus_session(routes_mod):
    sessions = _rich_sessions() + [
        {"session_id": "e", "updated_at": 600.0, "title": "CLI", "session_source": "cli",
         "message_count": 1},
    ]
    payload, _ = _run(
        routes_mod,
        "/api/sessions?source_kind=webui&include_archived=1",
        sessions=sessions,
        settings={"show_cli_sessions": True},
    )
    assert {s["session_id"] for s in payload["sessions"]} == {"a", "b", "c", "d"}
    assert payload["counts"]["cli"] == 1

    payload, _ = _run(
        routes_mod,
        "/api/sessions?source_kind=cli&include_archived=1",
        sessions=sessions,
        settings={"show_cli_sessions": True},
    )
    assert [s["session_id"] for s in payload["sessions"]] == ["e"]

    focused, _ = _run(routes_mod, "/api/sessions?limit=1&focus_session_id=a",
                      sessions=_rich_sessions())
    assert [s["session_id"] for s in focused["sessions"]] == ["a"]
    focused, _ = _run(routes_mod, "/api/sessions?limit=1&focus_session_id=d",
                      sessions=_rich_sessions())
    assert [s["session_id"] for s in focused["sessions"]] == ["a"]
    assert focused["focus_session"]["session_id"] == "d"


def test_cursor_scope_mismatch_rejected(routes_mod):
    first, _ = _run(routes_mod, "/api/sessions?limit=2&include_archived=0",
                    sessions=_rich_sessions())
    cursor = first["next_cursor"]
    assert cursor
    payload, meta = _run(routes_mod, "/api/sessions?limit=2&include_archived=1&cursor=" + cursor,
                         sessions=_rich_sessions())
    assert meta.get("status") == 400
    assert "scope" in payload["error"].lower()


def test_old_cursor_without_pinned_defaults_to_unpinned(routes_mod):
    from intellect_state import encode_state_cursor

    scope = routes_mod._webui_session_scope_key(
        all_profiles=False,
        active_profile="default",
        show_cli_sessions=False,
        q="",
        source_kind=None,
        project_id=None,
        include_archived=True,
    )
    old_cursor = encode_state_cursor(
        "webui_sessions", {"sort": 300.0, "id": "s3", "scope": scope}
    )
    payload, meta = _run(
        routes_mod, "/api/sessions?" + urlencode({"limit": "2", "cursor": old_cursor})
    )
    assert meta.get("status") is None
    assert [s["session_id"] for s in payload["sessions"]] == ["s2", "s1"]
    assert payload["has_more"] is False

    # The decoder also defaults a missing pinned field to False and rejects
    # malformed pinned values.
    assert routes_mod._decode_webui_session_cursor(old_cursor, scope) == (
        False,
        300.0,
        "s3",
    )
    bad_pinned = encode_state_cursor(
        "webui_sessions",
        {"pinned": "yes", "sort": 300.0, "id": "s3", "scope": scope},
    )
    with pytest.raises(ValueError, match="pinned"):
        routes_mod._decode_webui_session_cursor(bad_pinned, scope)


def test_cursor_with_huge_sort_value_returns_400_not_500(routes_mod):
    from intellect_state import encode_state_cursor

    scope = routes_mod._webui_session_scope_key(
        all_profiles=False,
        active_profile="default",
        show_cli_sessions=False,
        q="",
        source_kind=None,
        project_id=None,
        include_archived=True,
    )
    huge_cursor = encode_state_cursor(
        "webui_sessions",
        {"pinned": False, "sort": 10**400, "id": "s3", "scope": scope},
    )
    payload, meta = _run(
        routes_mod, "/api/sessions?" + urlencode({"limit": "2", "cursor": huge_cursor})
    )
    assert meta.get("status") == 400
    assert "invalid cursor" in payload["error"].lower()

    with pytest.raises(ValueError, match="invalid sort timestamp"):
        routes_mod._decode_webui_session_cursor(huge_cursor, scope)

    # Non-finite timestamps are rejected as well. Build raw JSON because
    # encode_state_cursor refuses non-finite values on purpose.
    import base64
    import json

    inf_cursor = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "v": 1,
                    "k": "webui_sessions",
                    "pinned": False,
                    "sort": float("inf"),
                    "id": "s3",
                    "scope": scope,
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )
    with pytest.raises(ValueError, match="finite"):
        routes_mod._decode_webui_session_cursor(inf_cursor, scope)


def test_pinned_old_session_is_visible_on_first_page_and_cursor_roundtrip(
    routes_mod,
):
    sessions = [
        {
            "session_id": f"s{index:02d}",
            "updated_at": 1000.0 + index,
            "title": f"Session {index}",
            "pinned": index == 0,
        }
        for index in range(60)
    ]
    first, meta = _run(routes_mod, "/api/sessions?limit=50", sessions=sessions)
    assert meta.get("status") is None
    ids = [s["session_id"] for s in first["sessions"]]
    assert len(ids) == 50
    assert ids[0] == "s00"
    assert first["sessions"][0]["pinned"] is True
    # Remaining rows are unpinned, newest-first after the pinned group.
    assert ids[1:5] == ["s59", "s58", "s57", "s56"]
    assert first["has_more"] is True
    cursor = first["next_cursor"]
    assert cursor

    second, meta = _run(
        routes_mod,
        "/api/sessions?" + urlencode({"limit": "50", "cursor": cursor}),
        sessions=sessions,
    )
    assert meta.get("status") is None
    second_ids = [s["session_id"] for s in second["sessions"]]
    assert second_ids == [f"s{index:02d}" for index in range(10, 0, -1)]
    assert second["has_more"] is False
    assert sorted(ids + second_ids) == sorted(s["session_id"] for s in sessions)
    assert len(set(ids + second_ids)) == 60


def test_cursor_key_orders_pinned_then_timestamp_then_sid(routes_mod):
    pinned_old = {"session_id": "old-pinned", "updated_at": 1.0, "pinned": True}
    new_unpinned = {"session_id": "new", "updated_at": 999.0}
    tie_a = {"session_id": "a", "updated_at": 500.0}
    tie_b = {"session_id": "b", "updated_at": 500.0}
    ordered = sorted(
        [tie_a, new_unpinned, pinned_old, tie_b],
        key=routes_mod._webui_session_cursor_key,
        reverse=True,
    )
    assert [row["session_id"] for row in ordered] == [
        "old-pinned",
        "new",
        "b",
        "a",
    ]


def test_pinned_cursor_boundary_roundtrip(routes_mod):
    sessions = [
        {"session_id": "pin-old", "updated_at": 100.0, "pinned": True},
        {"session_id": "new-1", "updated_at": 300.0},
        {"session_id": "new-2", "updated_at": 200.0},
    ]
    first, meta = _run(routes_mod, "/api/sessions?limit=1", sessions=sessions)
    assert meta.get("status") is None
    assert [s["session_id"] for s in first["sessions"]] == ["pin-old"]
    assert first["has_more"] is True
    cursor = first["next_cursor"]
    assert cursor
    scope = routes_mod._webui_session_scope_key(
        all_profiles=False,
        active_profile="default",
        show_cli_sessions=False,
        q="",
        source_kind=None,
        project_id=None,
        include_archived=True,
    )
    decoded = routes_mod._decode_webui_session_cursor(cursor, scope)
    assert decoded[0] is True
    assert decoded[2] == "pin-old"
    encoded_again = routes_mod._encode_webui_session_cursor(
        first["sessions"][0], scope
    )
    assert routes_mod._decode_webui_session_cursor(encoded_again, scope) == decoded

    second, meta = _run(
        routes_mod,
        "/api/sessions?" + urlencode({"limit": "10", "cursor": cursor}),
        sessions=sessions,
    )
    assert meta.get("status") is None
    assert [s["session_id"] for s in second["sessions"]] == ["new-1", "new-2"]
    assert second["has_more"] is False


def test_messaging_dedupe_orders_by_cursor_key_and_routes_resort_after_dedupe(
    routes_mod,
):
    # Same timestamp: messaging row "tg-z" sorts before non-messaging "aa-w"
    # by sid. The old timestamp-only dedupe sort moved the messaging row after
    # "aa-w", and cursor paging then silently dropped it on the page boundary.
    sessions = [
        {
            "session_id": "tg-z",
            "updated_at": 500.0,
            "raw_source": "telegram",
            "chat_id": "c1",
        },
        {
            "session_id": "aa-w",
            "updated_at": 500.0,
            "raw_source": "webui",
            "source": "webui",
        },
    ]
    real_dedupe = routes_mod._keep_latest_messaging_session_per_source
    with patch.object(
        routes_mod, "_load_gateway_session_identity_map", return_value={}
    ):
        first, _ = _run(
            routes_mod,
            "/api/sessions?limit=1",
            sessions=sessions,
            dedupe=real_dedupe,
        )
        assert [s["session_id"] for s in first["sessions"]] == ["tg-z"]
        second, _ = _run(
            routes_mod,
            "/api/sessions?"
            + urlencode({"limit": "1", "cursor": first["next_cursor"]}),
            sessions=sessions,
            dedupe=real_dedupe,
        )
        assert [s["session_id"] for s in second["sessions"]] == ["aa-w"]
        assert first["has_more"] is True
        assert second["has_more"] is False

        # Route still re-sorts if a dedupe/cap hook returns rows in an order
        # that disagrees with the cursor key.
        def _reversed_dedupe(rows):
            return list(reversed(rows))

        page1, _ = _run(
            routes_mod,
            "/api/sessions?limit=1",
            sessions=sessions,
            dedupe=_reversed_dedupe,
        )
        page2, _ = _run(
            routes_mod,
            "/api/sessions?"
            + urlencode({"limit": "1", "cursor": page1["next_cursor"]}),
            sessions=sessions,
            dedupe=_reversed_dedupe,
        )
        assert [s["session_id"] for s in page1["sessions"]] == ["tg-z"]
        assert [s["session_id"] for s in page2["sessions"]] == ["aa-w"]


def test_keep_latest_messaging_session_helper_pinned_and_tie_order(
    routes_mod, monkeypatch
):
    monkeypatch.setattr(routes_mod, "_load_gateway_session_identity_map", lambda: {})
    rows = [
        {
            "session_id": "tg-old",
            "raw_source": "telegram",
            "chat_id": "c1",
            "updated_at": 100.0,
            "pinned": True,
        },
        {
            "session_id": "tg-new",
            "raw_source": "telegram",
            "chat_id": "c1",
            "updated_at": 200.0,
        },
        {
            "session_id": "webui-old",
            "raw_source": "webui",
            "source": "webui",
            "updated_at": 100.0,
        },
        {
            "session_id": "webui-b",
            "raw_source": "webui",
            "source": "webui",
            "updated_at": 100.0,
        },
        {
            "session_id": "webui-pinned",
            "raw_source": "webui",
            "source": "webui",
            "updated_at": 50.0,
            "pinned": True,
        },
    ]
    kept = routes_mod._keep_latest_messaging_session_per_source(rows)
    ids = [row["session_id"] for row in kept]
    assert "tg-old" not in ids
    assert ids == ["webui-pinned", "tg-new", "webui-old", "webui-b"]
    keys = [routes_mod._webui_session_cursor_key(row) for row in kept]
    assert keys == sorted(keys, reverse=True)

    previous = routes_mod._keep_latest_messaging_session_per_source(
        rows, show_previous_messaging_sessions=True
    )
    prev_keys = [routes_mod._webui_session_cursor_key(row) for row in previous]
    assert prev_keys == sorted(prev_keys, reverse=True)
    assert [row["session_id"] for row in previous] == [
        "tg-old",
        "webui-pinned",
        "tg-new",
        "webui-old",
        "webui-b",
    ]
