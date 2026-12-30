"""Review fix P1-5: import refresh must ignore R-07 ``message_uid`` tagging."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))


@pytest.fixture
def routes_mod():
    import api.routes as routes

    return routes


def _old_sidecar_messages():
    """Messages persisted before R-07 added ``message_uid`` to state rows."""
    return [
        {"role": "user", "content": "hello", "timestamp": 100},
        {"role": "assistant", "content": "hi there", "timestamp": 101},
    ]


def _fresh_messages_with_uids():
    return [
        {
            "role": "user",
            "content": "hello",
            "timestamp": 100.0,
            "message_uid": "1",
        },
        {
            "role": "assistant",
            "content": "hi there",
            "timestamp": 101.0,
            "message_uid": "2",
        },
    ]


def test_normalize_message_for_import_refresh_strips_uid_and_timing(routes_mod):
    raw = {
        "role": "assistant",
        "content": "hi",
        "timestamp": 1,
        "_ts": 2,
        "message_uid": "42",
        "tool_calls": [{"id": "tc-1"}],
    }
    normalized = routes_mod._normalize_message_for_import_refresh(raw)
    assert normalized == {
        "role": "assistant",
        "content": "hi",
        "tool_calls": [{"id": "tc-1"}],
    }
    # Input dicts are never mutated.
    assert raw["message_uid"] == "42"
    assert raw["timestamp"] == 1


def test_prefix_match_accepts_old_sidecar_against_uid_tagged_fresh(routes_mod):
    existing = _old_sidecar_messages()
    fresh = _fresh_messages_with_uids()
    assert routes_mod._is_messages_refresh_prefix_match(existing, fresh) is True
    assert (
        routes_mod._is_messages_refresh_prefix_match(
            existing, fresh + [{"role": "user", "content": "new", "message_uid": "3"}]
        )
        is True
    )
    # A genuine semantic difference still fails the prefix guard.
    changed = [dict(message) for message in fresh]
    changed[0]["content"] = "different"
    assert routes_mod._is_messages_refresh_prefix_match(existing, changed) is False


def test_tool_metadata_enrichment_accepts_old_sidecar_against_uid_fresh(routes_mod):
    existing = [
        {"role": "user", "content": "run it", "timestamp": 100},
        {"role": "assistant", "content": "ran it", "timestamp": 101},
    ]
    fresh = [
        {
            "role": "user",
            "content": "run it",
            "timestamp": 100.0,
            "message_uid": "11",
        },
        {
            "role": "assistant",
            "content": "ran it",
            "timestamp": 101.0,
            "message_uid": "12",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "terminal", "arguments": "{}"},
                }
            ],
        },
    ]
    assert routes_mod._is_cli_tool_metadata_enrichment(existing, fresh) is True
    # A fresh transcript without tool metadata is not an enrichment refresh.
    assert (
        routes_mod._is_cli_tool_metadata_enrichment(
            existing, _fresh_messages_with_uids()
        )
        is False
    )


class _FakeSidecar:
    def __init__(self, sid, messages):
        self.session_id = sid
        self.messages = list(messages)
        self.source_tag = None
        self.raw_source = None
        self.session_source = None
        self.source_label = None
        self.parent_session_id = None
        self.saved_calls = []

    def save(self, touch_updated_at=False):
        self.saved_calls.append(touch_updated_at)

    def compact(self):
        return {"session_id": self.session_id, "message_count": len(self.messages)}


def _run_import_handler(routes_mod, existing, fresh_messages, *, sid="legacy-cli"):
    fake_session_cls = MagicMock()
    fake_session_cls.load.return_value = existing
    fake_db = MagicMock()
    fake_db.get_session.return_value = {"id": sid}
    calls = []
    with (
        patch.object(routes_mod, "Session", fake_session_cls),
        patch.object(
            routes_mod, "get_cli_session_messages", return_value=fresh_messages
        ),
        patch.object(routes_mod, "get_cli_sessions", return_value=[]),
        patch.object(routes_mod, "publish_session_list_changed"),
        patch.object(
            routes_mod,
            "j",
            side_effect=lambda handler, payload, **kwargs: calls.append(
                (payload, kwargs)
            )
            or True,
        ),
        patch(
            "api.session_visibility.resolve_actor_member_id_for_state_db_reads",
            return_value=None,
        ),
        patch("api.storage_bridge.get_session_db", return_value=fake_db),
    ):
        routes_mod._handle_session_import_cli(MagicMock(), {"session_id": sid})
    assert calls, "import handler did not emit a response"
    return calls[-1]


def test_import_refresh_handler_updates_old_sidecar_with_uid_fresh(routes_mod):
    sid = "legacy-cli"
    existing = _FakeSidecar(sid, _old_sidecar_messages())
    fresh = _fresh_messages_with_uids() + [
        {"role": "user", "content": "new row", "timestamp": 102.0, "message_uid": "3"}
    ]

    payload, _ = _run_import_handler(routes_mod, existing, fresh, sid=sid)

    assert payload["imported"] is False
    assert existing.messages == fresh
    assert existing.saved_calls == [False]
    assert payload["session"]["messages"] == fresh


def test_import_refresh_handler_rebuilds_old_sidecar_for_tool_enrichment(routes_mod):
    sid = "legacy-cli-tools"
    existing = _FakeSidecar(
        sid,
        [
            {"role": "user", "content": "run it", "timestamp": 100},
            {"role": "assistant", "content": "ran it", "timestamp": 101},
        ],
    )
    fresh = [
        {
            "role": "user",
            "content": "run it",
            "timestamp": 100.0,
            "message_uid": "21",
        },
        {
            "role": "assistant",
            "content": "ran it",
            "timestamp": 101.0,
            "message_uid": "22",
            "tool_calls": [
                {
                    "id": "call-9",
                    "type": "function",
                    "function": {"name": "terminal", "arguments": "{}"},
                }
            ],
        },
    ]

    payload, _ = _run_import_handler(routes_mod, existing, fresh, sid=sid)

    assert payload["imported"] is False
    assert existing.messages == fresh
    assert existing.saved_calls == [False]
