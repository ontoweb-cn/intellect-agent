"""Review fix P2-13: UID-independent merge equality and stable timestamp order."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))


@pytest.fixture
def routes_mod():
    import api.routes as routes

    return routes


def test_equal_transcripts_with_uid_tagging_do_not_reorder(routes_mod):
    sidecar = [
        {"role": "user", "content": "question", "timestamp": 100.0},
        {"role": "assistant", "content": "answer", "timestamp": 100.0},
    ]
    session = SimpleNamespace(messages=sidecar)
    cli_messages = [
        {**sidecar[0], "message_uid": "1"},
        {**sidecar[1], "message_uid": "2"},
    ]
    tagged_sidecar = [
        {**sidecar[0], "message_uid": "sidecar-0"},
        {**sidecar[1], "message_uid": "sidecar-1"},
    ]

    merged = routes_mod._merged_session_messages_for_display(
        session,
        cli_messages,
        sidecar_messages=tagged_sidecar,
    )

    assert [m["role"] for m in merged] == ["user", "assistant"]
    assert [m["content"] for m in merged] == ["question", "answer"]
    # Equal transcripts keep the historical "cli wins on equal length" choice.
    assert [m.get("message_uid") for m in merged] == ["1", "2"]
    # Sidecar input is not mutated by UID tagging or comparison.
    assert all("message_uid" not in m for m in sidecar)


def test_sidecar_longer_keeps_cli_prefix_and_sidecar_tail_order(routes_mod):
    sidecar = [
        {"role": "user", "content": "question", "timestamp": 100.0},
        {"role": "assistant", "content": "answer", "timestamp": 100.0},
        {"role": "user", "content": "extra", "timestamp": 100.0},
    ]
    session = SimpleNamespace(messages=sidecar)
    cli_messages = [
        {**sidecar[0], "message_uid": "11"},
        {**sidecar[1], "message_uid": "12"},
    ]
    tagged_sidecar = [
        {**message, "message_uid": f"sidecar-{idx}"}
        for idx, message in enumerate(sidecar)
    ]

    merged = routes_mod._merged_session_messages_for_display(
        session,
        cli_messages,
        sidecar_messages=tagged_sidecar,
    )

    assert [m["content"] for m in merged] == ["question", "answer", "extra"]
    # Shared rows come from the CLI transcript; the sidecar-only tail keeps its
    # positional sidecar UID.
    assert [m.get("message_uid") for m in merged] == ["11", "12", "sidecar-2"]


def test_equal_timestamp_rows_are_not_reordered_by_role_or_content(routes_mod):
    sidecar = [
        {"role": "user", "content": "sidecar-q", "timestamp": 100.0},
        {"role": "assistant", "content": "sidecar-a", "timestamp": 100.0},
    ]
    cli_messages = [
        {"role": "user", "content": "cli-q", "timestamp": 100.0, "message_uid": "1"},
        {
            "role": "assistant",
            "content": "cli-a",
            "timestamp": 100.0,
            "message_uid": "2",
        },
    ]
    session = SimpleNamespace(messages=sidecar)

    merged = routes_mod._merged_session_messages_for_display(session, cli_messages)

    # Stable timestamp-only ordering keeps cli order first, then sidecar order.
    # The old (role, content) fallback would have put both assistants first.
    assert [m["content"] for m in merged] == [
        "cli-q",
        "cli-a",
        "sidecar-q",
        "sidecar-a",
    ]


class _FakeMessagingSource:
    def __init__(self, sid, messages):
        self.session_id = sid
        self.messages = list(messages)
        self.title = "Messaging Source"
        self.workspace = ""
        self.model = "test-model"
        self.model_provider = None
        self.profile = "default"
        self.project_id = None
        self.personality = None
        self.enabled_toolsets = None
        self.context_length = 128000
        self.threshold_tokens = 100000
        self.context_messages = []
        self.gateway_routing = {}
        self.context_engine = None
        self.context_engine_state = {}
        self.member_id = None
        self.team_id = None
        self.session_source = "messaging"
        self.raw_source = "telegram"
        self.source_tag = "telegram"
        self.source_label = "Telegram"
        self.active_stream_id = None
        self.pending_user_message = None
        self.pending_attachments = []
        self.pending_started_at = None
        self.saved = 0

    def save(self):
        self.saved += 1


def test_fork_branch_uses_stable_merged_display_order(routes_mod):
    sid = "messaging-fork-source"
    sidecar = [
        {"role": "user", "content": "question", "timestamp": 100.0},
        {"role": "assistant", "content": "answer", "timestamp": 100.0},
        {"role": "user", "content": "extra", "timestamp": 100.0},
    ]
    cli_messages = [
        {**sidecar[0], "message_uid": "501"},
        {**sidecar[1], "message_uid": "502"},
    ]
    source = _FakeMessagingSource(sid, sidecar)

    created = []

    class _FakeBranch:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.session_id = "forked-session-id"
            created.append(self)

        def save(self):
            self.saved = True

    calls = []
    diag = SimpleNamespace(stage=lambda *a, **k: None, finish=lambda: None)
    routes_mod.SESSIONS.pop("forked-session-id", None)
    try:
        with (
            patch.object(routes_mod, "_check_csrf", return_value=True),
            patch.object(
                routes_mod,
                "read_body",
                return_value={"session_id": sid, "keep_count": 2},
            ),
            patch.object(routes_mod, "get_session", return_value=source),
            patch.object(routes_mod, "_lookup_cli_session_metadata", return_value={}),
            patch.object(
                routes_mod, "get_cli_session_messages", return_value=cli_messages
            ),
            patch.object(routes_mod, "Session", _FakeBranch),
            patch.object(routes_mod, "publish_session_list_changed"),
            patch.object(
                routes_mod.RequestDiagnostics,
                "maybe_start",
                return_value=diag,
            ),
            patch.object(
                routes_mod,
                "j",
                side_effect=lambda handler, payload, **kwargs: calls.append(
                    (payload, kwargs)
                )
                or True,
            ),
        ):
            routes_mod.handle_post(
                MagicMock(), urlparse("/api/session/branch")
            )

        assert calls, "branch handler did not emit a response"
        assert created, "branch session was not created"
        forked = created[0].kwargs["messages"]
        assert [m["content"] for m in forked] == ["question", "answer"]
        assert forked[0]["role"] == "user"
        assert forked[1]["role"] == "assistant"
    finally:
        routes_mod.SESSIONS.pop("forked-session-id", None)
