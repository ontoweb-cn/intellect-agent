"""R-07 residual: WebUI /api/session stable message UIDs and msg_before_uid cursor."""

from __future__ import annotations

import hashlib
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode, urlparse

import pytest

from intellect_state import SessionDB

_WEBUI_DIR = Path(__file__).resolve().parents[2] / "webui"
if str(_WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBUI_DIR))

from api.helpers import _might_contain_sensitive_text, _redact_text  # noqa: E402


class _FakeSession:
    def __init__(
        self,
        sid: str,
        messages=None,
        *,
        tool_calls=None,
        truncation_watermark=None,
        context_length: int = 128000,
    ):
        self.session_id = sid
        self.title = "Session Title"
        self.workspace = ""
        self.model = "test-model"
        self.model_provider = "test-provider"
        self.messages = list(messages or [])
        self.tool_calls = list(tool_calls or [])
        self.active_stream_id = None
        self.pending_user_message = None
        self.pending_attachments = []
        self.pending_started_at = None
        self.profile = "default"
        self.member_id = None
        self.context_length = context_length
        self.threshold_tokens = 100000
        self.last_prompt_tokens = 0
        self.truncation_watermark = truncation_watermark
        self.updated_at = 1000.0
        self.last_message_at = 1000.0
        self.is_cli_session = False
        self.read_only = False
        self.session_source = "webui"
        self.source_tag = "webui"
        self.raw_source = "webui"
        self.source_label = "WebUI"

    def compact(self):
        return {
            "session_id": self.session_id,
            "title": self.title,
            "workspace": self.workspace,
            "model": self.model,
            "model_provider": self.model_provider,
            "message_count": len(self.messages),
            "created_at": 1.0,
            "updated_at": self.updated_at,
            "last_message_at": self.last_message_at,
            "pinned": False,
            "archived": False,
            "project_id": None,
            "profile": self.profile,
            "member_id": self.member_id,
            "is_cli_session": self.is_cli_session,
            "read_only": self.read_only,
            "session_source": self.session_source,
            "source_tag": self.source_tag,
            "raw_source": self.raw_source,
            "source_label": self.source_label,
        }


@pytest.fixture
def routes_mod():
    import api.routes as routes

    return routes


def _run_session(
    routes_mod,
    session,
    query=None,
    *,
    raw_query=None,
    state_messages=None,
    state_db_path=None,
    cli_messages=None,
):
    params = {
        "session_id": session.session_id,
        "messages": "1",
        "resolve_model": "0",
    }
    for key, value in (query or {}).items():
        params[key] = str(value)
    parsed = urlparse(
        "/api/session?" + (raw_query if raw_query is not None else urlencode(params))
    )
    calls = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(routes_mod, "get_session", return_value=session))
        stack.enter_context(
            patch.object(routes_mod, "_lookup_cli_session_metadata", return_value={})
        )
        stack.enter_context(
            patch.object(
                routes_mod, "_resolve_context_length_for_session_model", return_value=0
            )
        )
        stack.enter_context(
            patch.object(routes_mod, "redact_session_data", side_effect=lambda raw: raw)
        )
        stack.enter_context(
            patch.object(
                routes_mod,
                "j",
                side_effect=lambda handler, payload, **kwargs: calls.append((payload, kwargs))
                or True,
            )
        )
        if state_messages is not None:
            stack.enter_context(
                patch.object(
                    routes_mod,
                    "get_state_db_session_messages",
                    side_effect=lambda *args, **kwargs: list(state_messages),
                )
            )
        elif state_db_path is not None:
            stack.enter_context(
                patch(
                    "api.storage_bridge.get_session_db",
                    side_effect=lambda profile=None: SessionDB(db_path=state_db_path),
                )
            )
        else:
            stack.enter_context(
                patch.object(
                    routes_mod, "get_state_db_session_messages", return_value=[]
                )
            )
        if cli_messages is not None:
            stack.enter_context(
                patch.object(
                    routes_mod,
                    "get_cli_session_messages",
                    side_effect=lambda *args, **kwargs: list(cli_messages),
                )
            )
        routes_mod.handle_get(MagicMock(), parsed)
    assert calls, "handle_get did not emit a response"
    return calls[-1]


def _seed_state_db(db_path: Path, sid: str, count: int) -> list[int]:
    SessionDB.reset_process_caches()
    db = SessionDB(db_path=db_path)
    try:
        db.create_session(sid, "webui", model="test-model")
        db.set_session_title(sid, "State Session")
        ids = []
        for i in range(count):
            ids.append(
                db.append_message(
                    sid,
                    role="user" if i % 2 == 0 else "assistant",
                    content=f"state-{i}",
                )
            )
        return ids
    finally:
        db.close()


def _append_state_messages(db_path: Path, sid: str, contents: list[str]) -> list[int]:
    db = SessionDB(db_path=db_path)
    try:
        return [
            db.append_message(
                sid,
                role="user" if i % 2 == 0 else "assistant",
                content=content,
            )
            for i, content in enumerate(contents)
        ]
    finally:
        db.close()


def _sidecar_messages(count: int, *, start: int = 0) -> list[dict]:
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"sidecar-{start + i}",
            "timestamp": 1000.0 + start + i,
        }
        for i in range(count)
    ]


def _uids(payload) -> list[str]:
    return [msg["message_uid"] for msg in payload["session"]["messages"]]


def _positional_uid(session_id: str, index: int, *, origin: str = "sidecar") -> str:
    token = hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:12]
    prefix = "local-sidecar" if origin == "sidecar" else "local-pos"
    return f"{prefix}-{token}-{index}"


def test_state_db_message_uids_are_stable_and_preserved(routes_mod, tmp_path):
    db_path = tmp_path / "state.db"
    sid = "state-session"
    row_ids = _seed_state_db(db_path, sid, 5)
    session = _FakeSession(sid, [])

    first, _ = _run_session(routes_mod, session, state_db_path=db_path)
    first_session = first["session"]
    assert _uids(first) == [str(row_id) for row_id in row_ids]
    assert first_session["_oldest_message_uid"] == str(row_ids[0])
    assert first_session["_newest_message_uid"] == str(row_ids[-1])
    assert first_session["_messages_offset"] == 0
    assert first_session["_messages_truncated"] is False

    # Repeating the request returns the exact same UIDs.
    repeated, _ = _run_session(routes_mod, session, state_db_path=db_path)
    assert _uids(repeated) == _uids(first)

    # Appending rows keeps earlier UIDs stable and appends new row-id UIDs.
    new_ids = _append_state_messages(db_path, sid, ["appended-0", "appended-1"])
    after_append, _ = _run_session(routes_mod, session, state_db_path=db_path)
    assert _uids(after_append) == [
        str(row_id) for row_id in row_ids + new_ids
    ]
    assert after_append["session"]["_oldest_message_uid"] == str(row_ids[0])
    assert after_append["session"]["_newest_message_uid"] == str(new_ids[-1])

    # Numeric state.db UIDs work as msg_before_uid cursors too.
    after_uids = _uids(after_append)
    tail, _ = _run_session(
        routes_mod, session, {"msg_limit": 3}, state_db_path=db_path
    )
    assert _uids(tail) == after_uids[4:7]
    assert tail["session"]["_messages_offset"] == 4
    assert tail["session"]["_messages_truncated"] is True
    older, _ = _run_session(
        routes_mod,
        session,
        {"msg_before_uid": after_uids[4], "msg_limit": 3},
        state_db_path=db_path,
    )
    assert _uids(older) == after_uids[1:4]
    assert older["session"]["_messages_offset"] == 1
    assert older["session"]["_messages_truncated"] is True


def test_sidecar_message_uids_are_deterministic_and_immutable(routes_mod):
    sidecar = [
        {"role": "user", "content": "hello", "timestamp": 100.0},
        {"role": "assistant", "content": "same", "timestamp": 101.0},
        {"role": "assistant", "content": "same", "timestamp": 101.0},
        {
            "role": "user",
            "content": "with explicit id",
            "timestamp": 102.0,
            "id": "msg-42",
        },
        {
            "role": "assistant",
            "content": "with message_id",
            "timestamp": 103.0,
            "message_id": "m-7",
        },
        {
            "role": "assistant",
            "content": "risky id",
            "timestamp": 104.0,
            "id": "task-1",
        },
        {
            "role": "user",
            "content": "unsafe chars",
            "timestamp": 105.0,
            "id": "m #1/2?x=1",
        },
    ]
    session = _FakeSession("sidecar-session", sidecar)

    first, _ = _run_session(routes_mod, session)
    first_uids = _uids(first)
    assert len(first_uids) == len(sidecar)
    assert all(uid for uid in first_uids)
    assert len(set(first_uids)) == len(first_uids)
    # No-identity rows use positional sidecar UIDs (not content hashes), so
    # even identical-content rows get distinct, index-stable identities.
    assert first_uids[0] == _positional_uid("sidecar-session", 0)
    assert first_uids[1] == _positional_uid("sidecar-session", 1)
    assert first_uids[2] == _positional_uid("sidecar-session", 2)
    assert first_uids[1] != first_uids[2]
    assert first_uids[3] == "local-id-msg-42"
    assert first_uids[4] == "local-id-m-7"
    # Sensitive-looking or non-URL-safe ids are hashed so response redaction
    # can never rewrite the returned UID.
    assert first_uids[5] != "local-id-task-1"
    assert first_uids[5].startswith("local-id-")
    assert first_uids[6].startswith("local-id-")
    assert " " not in first_uids[6] and "?" not in first_uids[6]
    assert first["session"]["_oldest_message_uid"] == first_uids[0]
    assert first["session"]["_newest_message_uid"] == first_uids[-1]

    # Repeated requests are identical and never mutate the stored sidecar rows.
    repeated, _ = _run_session(routes_mod, session)
    assert _uids(repeated) == first_uids
    assert all("message_uid" not in msg for msg in session.messages)

    # Editing content/tool fields in place (positional and explicit-id rows)
    # keeps every UID stable.
    session.messages[0]["content"] = "hello edited"
    session.messages[1]["content"] = "same edited"
    session.messages[3]["content"] = "explicit id edited"
    session.messages[3]["tool_call_id"] = "call-edited"
    session.messages[5]["content"] = "risky id edited"
    after_edit, _ = _run_session(routes_mod, session)
    assert _uids(after_edit) == first_uids
    assert after_edit["session"]["messages"][0]["content"] == "hello edited"
    assert after_edit["session"]["messages"][3]["content"] == "explicit id edited"

    # Appending a new sidecar message does not perturb earlier UIDs; the new
    # row gets the next positional UID.
    session.messages.append(
        {"role": "user", "content": "appended", "timestamp": 106.0}
    )
    after_append, _ = _run_session(routes_mod, session)
    after_uids = _uids(after_append)
    assert after_uids[: len(first_uids)] == first_uids
    assert len(after_uids) == len(first_uids) + 1
    assert after_uids[-1] == _positional_uid("sidecar-session", 7)


def test_mixed_sidecar_and_state_db_uids_are_stable(routes_mod, tmp_path):
    db_path = tmp_path / "mixed.db"
    sid = "mixed-session"
    row_ids = _seed_state_db(db_path, sid, 3)
    sidecar = [
        {"role": "user", "content": "sidecar question", "timestamp": 100.0},
        {"role": "assistant", "content": "sidecar answer", "timestamp": 101.0},
    ]
    session = _FakeSession(sid, sidecar)

    payload, _ = _run_session(routes_mod, session, state_db_path=db_path)
    session_payload = payload["session"]
    uids = _uids(payload)
    assert len(uids) == 5
    assert len(set(uids)) == 5
    assert uids[:2] == [
        _positional_uid(sid, 0),
        _positional_uid(sid, 1),
    ]
    assert uids[2:] == [str(row_id) for row_id in row_ids]
    assert session_payload["_oldest_message_uid"] == uids[0]
    assert session_payload["_newest_message_uid"] == uids[-1]
    assert session_payload["_messages_truncated"] is False

    repeated, _ = _run_session(routes_mod, session, state_db_path=db_path)
    assert _uids(repeated) == uids

    # In-place sidecar edits keep both positional sidecar UIDs and state.db
    # row-id UIDs stable across the merged transcript.
    session.messages[0]["content"] = "sidecar question edited"
    session.messages[0]["timestamp"] = 150.0
    after_edit, _ = _run_session(routes_mod, session, state_db_path=db_path)
    assert _uids(after_edit) == uids
    assert after_edit["session"]["messages"][0]["content"] == "sidecar question edited"


def test_tail_window_and_legacy_numeric_msg_before_compatibility(routes_mod):
    messages = _sidecar_messages(12)
    session = _FakeSession("window-session", messages)

    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)
    assert len(full_uids) == 12
    assert full["session"]["_messages_offset"] == 0
    assert full["session"]["_messages_truncated"] is False
    assert full["session"]["_oldest_message_uid"] == full_uids[0]
    assert full["session"]["_newest_message_uid"] == full_uids[-1]

    tail, _ = _run_session(routes_mod, session, {"msg_limit": 5})
    assert [m["content"] for m in tail["session"]["messages"]] == [
        f"sidecar-{i}" for i in range(7, 12)
    ]
    assert _uids(tail) == full_uids[7:12]
    assert tail["session"]["_messages_offset"] == 7
    assert tail["session"]["_messages_truncated"] is True
    assert tail["session"]["_oldest_message_uid"] == full_uids[7]
    assert tail["session"]["_newest_message_uid"] == full_uids[-1]

    # Legacy numeric msg_before keeps exact index-based semantics and now also
    # carries stable UIDs plus boundary metadata.
    legacy, _ = _run_session(
        routes_mod, session, {"msg_before": 7, "msg_limit": 3}
    )
    assert [m["content"] for m in legacy["session"]["messages"]] == [
        f"sidecar-{i}" for i in range(4, 7)
    ]
    assert _uids(legacy) == full_uids[4:7]
    assert legacy["session"]["_messages_offset"] == 4
    assert legacy["session"]["_messages_truncated"] is True
    assert legacy["session"]["_oldest_message_uid"] == full_uids[4]
    assert legacy["session"]["_newest_message_uid"] == full_uids[6]

    legacy_zero, _ = _run_session(
        routes_mod, session, {"msg_before": 0, "msg_limit": 3}
    )
    assert legacy_zero["session"]["messages"] == []
    assert legacy_zero["session"]["_messages_offset"] == 0
    assert legacy_zero["session"]["_messages_truncated"] is False
    assert legacy_zero["session"]["_oldest_message_uid"] is None
    assert legacy_zero["session"]["_newest_message_uid"] is None

    legacy_beyond, _ = _run_session(
        routes_mod, session, {"msg_before": 20, "msg_limit": 5}
    )
    assert _uids(legacy_beyond) == full_uids[7:12]
    assert legacy_beyond["session"]["_messages_offset"] == 7
    assert legacy_beyond["session"]["_messages_truncated"] is True

    # Invalid legacy numeric values have always been treated as absent.
    legacy_invalid, _ = _run_session(
        routes_mod, session, {"msg_before": "not-a-number", "msg_limit": 5}
    )
    assert _uids(legacy_invalid) == full_uids[7:12]
    assert legacy_invalid["session"]["_messages_offset"] == 7
    assert legacy_invalid["session"]["_messages_truncated"] is True


def _mixed_role_messages(count: int) -> list[dict]:
    messages = []
    for i in range(count):
        timestamp = 1000.0 + i
        mod = i % 5
        if mod == 0:
            messages.append(
                {"role": "user", "content": f"user-{i}", "timestamp": timestamp}
            )
        elif mod == 1:
            messages.append(
                {"role": "assistant", "content": f"assistant-{i}", "timestamp": timestamp}
            )
        elif mod == 2:
            messages.append(
                {
                    "role": "tool",
                    "content": f"tool-output-{i}",
                    "tool_call_id": f"call-{i}",
                    "name": "read_file",
                    "timestamp": timestamp,
                }
            )
        elif mod == 3:
            messages.append(
                {
                    "role": "assistant",
                    "content": f"assistant-with-tool-{i}",
                    "timestamp": timestamp,
                }
            )
        else:
            messages.append(
                {"role": "user", "content": f"user-followup-{i}", "timestamp": timestamp}
            )
    return messages


def test_msg_before_uid_pages_up_without_gaps_and_survives_appends(routes_mod):
    messages = _mixed_role_messages(75)
    session = _FakeSession("paged-session", messages)

    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)
    assert len(full_uids) == 75
    assert len(set(full_uids)) == 75
    assert full_uids[0] == _positional_uid("paged-session", 0)
    assert full_uids[-1] == _positional_uid("paged-session", 74)

    # Initial tail window (what the frontend opens with: msg_limit=30).
    tail, _ = _run_session(routes_mod, session, {"msg_limit": 30})
    assert len(_uids(tail)) == 30
    assert _uids(tail) == full_uids[45:75]
    assert tail["session"]["_messages_offset"] == 45
    assert tail["session"]["_messages_truncated"] is True
    assert tail["session"]["_oldest_message_uid"] == full_uids[45]
    assert tail["session"]["_newest_message_uid"] == full_uids[74]

    page2, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[45], "msg_limit": 30}
    )
    assert _uids(page2) == full_uids[15:45]
    assert page2["session"]["_messages_offset"] == 15
    assert page2["session"]["_messages_truncated"] is True
    assert page2["session"]["_oldest_message_uid"] == full_uids[15]
    assert page2["session"]["_newest_message_uid"] == full_uids[44]

    page3, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[15], "msg_limit": 30}
    )
    assert _uids(page3) == full_uids[0:15]
    assert page3["session"]["_messages_offset"] == 0
    assert page3["session"]["_messages_truncated"] is False
    assert page3["session"]["_oldest_message_uid"] == full_uids[0]
    assert page3["session"]["_newest_message_uid"] == full_uids[14]

    # Bottom-up stitch: no repeats, no omissions, original order preserved.
    stitched = _uids(page3) + _uids(page2) + _uids(tail)
    assert stitched == full_uids

    # New messages appended after the tail keep old UID cursors pinned to the
    # same older page (numeric msg_before would have drifted).
    appended = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"appended-{i}",
            "timestamp": 2000.0 + i,
        }
        for i in range(5)
    ]
    session.messages.extend(appended)
    after_append_full, _ = _run_session(routes_mod, session)
    assert len(_uids(after_append_full)) == 80
    assert _uids(after_append_full)[:75] == full_uids

    stable_page2, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[45], "msg_limit": 30}
    )
    assert _uids(stable_page2) == full_uids[15:45]
    assert stable_page2["session"]["_messages_offset"] == 15
    assert stable_page2["session"]["_messages_truncated"] is True

    stable_page3, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[15], "msg_limit": 30}
    )
    assert _uids(stable_page3) == full_uids[0:15]
    assert stable_page3["session"]["_messages_offset"] == 0
    assert stable_page3["session"]["_messages_truncated"] is False

    # Cursor on the very first message is valid and returns an empty page.
    oldest_page, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[0], "msg_limit": 30}
    )
    assert oldest_page["session"]["messages"] == []
    assert oldest_page["session"]["_messages_offset"] == 0
    assert oldest_page["session"]["_messages_truncated"] is False
    assert oldest_page["session"]["_oldest_message_uid"] is None
    assert oldest_page["session"]["_newest_message_uid"] is None

    # Cursor without msg_limit returns every message older than the cursor.
    all_older, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[45]}
    )
    assert len(all_older["session"]["messages"]) == 45
    assert _uids(all_older) == full_uids[:45]
    assert all_older["session"]["_messages_offset"] == 0
    assert all_older["session"]["_messages_truncated"] is False


def test_editing_sidecar_messages_keeps_uids_and_old_cursor_pages(routes_mod):
    sid = "edit-session"
    session = _FakeSession(sid, _mixed_role_messages(75))

    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)
    assert full_uids[0] == _positional_uid(sid, 0)
    assert full_uids[20] == _positional_uid(sid, 20)
    assert full_uids[45] == _positional_uid(sid, 45)

    # Edit a mid-transcript message, the cursor anchor itself, and a tool row
    # in place. Position-based UIDs must not depend on these mutable fields.
    session.messages[20]["content"] = "edited-20"
    session.messages[20]["timestamp"] = 9000.0
    session.messages[45]["content"] = "edited-45"
    session.messages[45]["timestamp"] = 9001.0
    session.messages[62]["content"] = "edited-tool-62"
    session.messages[62]["tool_call_id"] = "edited-call-62"
    session.messages[62]["name"] = "edited-tool-name"

    after_edit, _ = _run_session(routes_mod, session)
    assert _uids(after_edit) == full_uids
    assert len(set(_uids(after_edit))) == 75
    assert after_edit["session"]["messages"][20]["content"] == "edited-20"
    assert after_edit["session"]["messages"][45]["content"] == "edited-45"
    assert after_edit["session"]["messages"][62]["name"] == "edited-tool-name"

    # Old UID cursors (including one pointing at the edited anchor message)
    # still resolve to the same transcript positions.
    page2, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[45], "msg_limit": 30}
    )
    assert _uids(page2) == full_uids[15:45]
    assert page2["session"]["_messages_offset"] == 15
    assert page2["session"]["_messages_truncated"] is True
    assert page2["session"]["messages"][5]["content"] == "edited-20"

    page3, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[15], "msg_limit": 30}
    )
    assert _uids(page3) == full_uids[0:15]
    assert page3["session"]["_messages_offset"] == 0
    assert page3["session"]["_messages_truncated"] is False

    older, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[20], "msg_limit": 10}
    )
    assert _uids(older) == full_uids[10:20]
    assert older["session"]["_messages_offset"] == 10
    assert older["session"]["_messages_truncated"] is True

    tail_after_edit, _ = _run_session(routes_mod, session, {"msg_limit": 30})
    assert _uids(tail_after_edit) == full_uids[45:75]
    assert tail_after_edit["session"]["messages"][0]["content"] == "edited-45"
    assert tail_after_edit["session"]["messages"][17]["content"] == "edited-tool-62"

    stitched = _uids(page3) + _uids(page2) + _uids(tail_after_edit)
    assert stitched == full_uids
    assert len(set(stitched)) == 75


def test_duplicate_sidecar_content_uses_positional_uids_not_occurrence_hash(routes_mod):
    sid = "duplicate-session"
    duplicate = {"role": "assistant", "content": "same", "timestamp": 500.0}
    session = _FakeSession(
        sid,
        [
            dict(duplicate),
            dict(duplicate),
            dict(duplicate),
            {"role": "user", "content": "tail", "timestamp": 501.0},
        ],
    )

    full, _ = _run_session(routes_mod, session)
    uids = _uids(full)
    assert uids == [_positional_uid(sid, i) for i in range(4)]
    assert len(set(uids)) == 4

    # Editing one duplicate in place changes only its content, not any UID.
    session.messages[1]["content"] = "middle edited"
    session.messages[1]["timestamp"] = 600.0
    session.messages[2]["content"] = "third edited"
    after_edit, _ = _run_session(routes_mod, session)
    assert _uids(after_edit) == uids
    assert [m["content"] for m in after_edit["session"]["messages"]] == [
        "same",
        "middle edited",
        "third edited",
        "tail",
    ]

    page, _ = _run_session(
        routes_mod, session, {"msg_before_uid": uids[2], "msg_limit": 2}
    )
    assert _uids(page) == uids[:2]
    assert [m["content"] for m in page["session"]["messages"]] == [
        "same",
        "middle edited",
    ]
    assert page["session"]["_messages_offset"] == 0
    assert page["session"]["_messages_truncated"] is False

    all_before_tail, _ = _run_session(
        routes_mod, session, {"msg_before_uid": uids[3], "msg_limit": 10}
    )
    assert _uids(all_before_tail) == uids[:3]
    assert all_before_tail["session"]["_messages_truncated"] is False


def test_messaging_cli_plus_sidecar_merge_uids_stable_under_edits(routes_mod):
    sid = "messaging-merge-session"
    cli_messages = [
        {
            "role": "assistant",
            "content": "cli-only",
            "timestamp": 60.0,
            "message_uid": "902",
        },
        {
            "role": "user",
            "content": "shared",
            "timestamp": 100.0,
            "message_uid": "901",
        },
    ]
    sidecar = [
        # Duplicates the cli "shared" row (same content/timestamp) and is
        # deduped from the merged display transcript until it is edited.
        {"role": "user", "content": "shared", "timestamp": 100.0},
        {"role": "assistant", "content": "sidecar-1", "timestamp": 101.0},
        {"role": "user", "content": "sidecar-2", "timestamp": 102.0},
        {"role": "assistant", "content": "sidecar-3", "timestamp": 103.0},
    ]
    session = _FakeSession(sid, sidecar)
    session.session_source = "messaging"
    session.source_tag = "telegram"
    session.raw_source = "telegram"
    session.source_label = "Telegram"

    full, _ = _run_session(routes_mod, session, cli_messages=cli_messages)
    uids = _uids(full)
    # cli rows keep their persisted UIDs; surviving sidecar rows keep their raw
    # sidecar indices (index 0 was deduped).
    assert uids == [
        "902",
        "901",
        _positional_uid(sid, 1),
        _positional_uid(sid, 2),
        _positional_uid(sid, 3),
    ]
    assert len(set(uids)) == 5

    # Editing sidecar content/timestamp in place keeps all UIDs; the duplicate
    # that was dropped by dedupe stays dropped (only its content changed).
    session.messages[1]["content"] = "sidecar-1 edited"
    session.messages[1]["timestamp"] = 101.5
    after_edit, _ = _run_session(routes_mod, session, cli_messages=cli_messages)
    assert _uids(after_edit) == uids
    assert after_edit["session"]["messages"][2]["content"] == "sidecar-1 edited"

    cursor_page, _ = _run_session(
        routes_mod,
        session,
        {"msg_before_uid": uids[-1], "msg_limit": 10},
        cli_messages=cli_messages,
    )
    assert _uids(cursor_page) == uids[:4]
    assert cursor_page["session"]["_messages_offset"] == 0
    assert cursor_page["session"]["_messages_truncated"] is False

    # Editing the formerly-deduped sidecar row makes it distinct: it appears
    # with its positional UID (-0), without changing or colliding with other
    # cli/sidecar UIDs.
    session.messages[0]["content"] = "shared edited"
    after_undedupe, _ = _run_session(
        routes_mod, session, cli_messages=cli_messages
    )
    new_uids = _uids(after_undedupe)
    assert new_uids == [
        "902",
        "901",
        _positional_uid(sid, 0),
        _positional_uid(sid, 1),
        _positional_uid(sid, 2),
        _positional_uid(sid, 3),
    ]
    assert len(set(new_uids)) == 6
    assert [uid for uid in new_uids if uid in set(uids)] == uids

    all_before_last, _ = _run_session(
        routes_mod,
        session,
        {"msg_before_uid": new_uids[-1], "msg_limit": 10},
        cli_messages=cli_messages,
    )
    assert _uids(all_before_last) == new_uids[:5]
    assert all_before_last["session"]["messages"][2]["content"] == "shared edited"


def test_truncate_and_append_keep_sidecar_prefix_uids_stable(routes_mod):
    sid = "truncate-session"
    session = _FakeSession(sid, _sidecar_messages(6))

    full, _ = _run_session(routes_mod, session)
    uids = _uids(full)
    assert uids == [_positional_uid(sid, i) for i in range(6)]

    # Mirrors /api/session/truncate: keeping a prefix drops tail rows only, so
    # surviving sidecar positions (and UIDs) are unchanged.
    session.messages = session.messages[:4]
    truncated, _ = _run_session(routes_mod, session)
    assert _uids(truncated) == uids[:4]

    page, _ = _run_session(
        routes_mod, session, {"msg_before_uid": uids[2], "msg_limit": 2}
    )
    assert _uids(page) == uids[:2]
    assert page["session"]["_messages_offset"] == 0
    assert page["session"]["_messages_truncated"] is False

    # Appending after truncation uses the next positions; kept prefix UIDs stay
    # stable and the current transcript never has duplicate UIDs. (Positional
    # reuse of removed-trailing positions is the documented boundary.)
    session.messages.extend(
        [
            {"role": "user", "content": "new-0", "timestamp": 2000.0},
            {"role": "assistant", "content": "new-1", "timestamp": 2001.0},
        ]
    )
    after_append, _ = _run_session(routes_mod, session)
    after_uids = _uids(after_append)
    assert after_uids[:4] == uids[:4]
    assert after_uids[4:] == [_positional_uid(sid, 4), _positional_uid(sid, 5)]
    assert len(set(after_uids)) == 6

    all_before_last, _ = _run_session(
        routes_mod, session, {"msg_before_uid": after_uids[-1], "msg_limit": 10}
    )
    assert _uids(all_before_last) == after_uids[:5]
    assert all_before_last["session"]["_messages_truncated"] is False


def test_insert_delete_and_reorder_boundary_matches_documented_semantics(routes_mod):
    sid = "boundary-session"
    session = _FakeSession(
        sid,
        [
            {"role": "user", "content": "A", "timestamp": 1.0},
            {"role": "assistant", "content": "B", "timestamp": 2.0},
            {
                "role": "user",
                "content": "X",
                "timestamp": 3.0,
                "id": "stable-id",
            },
            {"role": "assistant", "content": "C", "timestamp": 4.0},
        ],
    )
    original, _ = _run_session(routes_mod, session)
    assert _uids(original) == [
        _positional_uid(sid, 0),
        _positional_uid(sid, 1),
        "local-id-stable-id",
        _positional_uid(sid, 3),
    ]

    # Inserting in the middle shifts later positional UIDs, while explicit-id
    # messages keep their identity UID regardless of position.
    session.messages.insert(
        1, {"role": "user", "content": "inserted", "timestamp": 1.5}
    )
    after_insert, _ = _run_session(routes_mod, session)
    inserted_uids = _uids(after_insert)
    assert inserted_uids == [
        _positional_uid(sid, 0),
        _positional_uid(sid, 1),
        _positional_uid(sid, 2),
        "local-id-stable-id",
        _positional_uid(sid, 4),
    ]
    assert inserted_uids[3] == "local-id-stable-id"
    # The old position-1 UID now resolves to the inserted row (boundary: a
    # positional cursor is only meaningful while positions are unchanged).
    old_cursor, _ = _run_session(
        routes_mod, session, {"msg_before_uid": _positional_uid(sid, 1), "msg_limit": 1}
    )
    assert _uids(old_cursor) == [_positional_uid(sid, 0)]
    assert [m["content"] for m in old_cursor["session"]["messages"]] == ["A"]

    # Removing the inserted row restores the original positional mapping.
    del session.messages[1]
    after_delete, _ = _run_session(routes_mod, session)
    assert _uids(after_delete) == _uids(original)

    # Deleting a no-identity row shifts later positions; explicit ids stay put.
    del session.messages[1]
    after_middle_delete, _ = _run_session(routes_mod, session)
    assert _uids(after_middle_delete) == [
        _positional_uid(sid, 0),
        "local-id-stable-id",
        _positional_uid(sid, 2),
    ]

    # Reordering positional rows moves their UIDs with positions; explicit id
    # remains stable.
    session.messages[0], session.messages[2] = session.messages[2], session.messages[0]
    after_reorder, _ = _run_session(routes_mod, session)
    assert _uids(after_reorder) == [
        _positional_uid(sid, 0),
        "local-id-stable-id",
        _positional_uid(sid, 2),
    ]
    assert after_reorder["session"]["messages"][0]["content"] == "C"
    assert after_reorder["session"]["messages"][1]["content"] == "X"


def test_msg_before_uid_tool_tail_window_metadata_consistency(routes_mod):
    messages = []
    for i in range(5):
        messages.append(
            {
                "role": "user" if i % 2 == 0 else "assistant",
                "content": f"visible-{i}",
                "timestamp": 100.0 + i,
            }
        )
    for i in range(4):
        messages.append(
            {
                "role": "tool",
                "content": f"tool-tail-{i}",
                "tool_call_id": f"call-tail-{i}",
                "name": "terminal",
                "timestamp": 200.0 + i,
            }
        )
    session = _FakeSession("tool-tail-session", messages)
    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)

    # A raw tail window made only of hidden tool rows shifts back to the newest
    # renderable row; offset/truncation must describe the returned window.
    tail, _ = _run_session(routes_mod, session, {"msg_limit": 3})
    assert _uids(tail) == full_uids[2:5]
    assert tail["session"]["_messages_offset"] == 2
    assert tail["session"]["_messages_truncated"] is True

    older, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[2], "msg_limit": 5}
    )
    assert _uids(older) == full_uids[0:2]
    assert older["session"]["_messages_offset"] == 0
    assert older["session"]["_messages_truncated"] is False
    assert older["session"]["_oldest_message_uid"] == full_uids[0]
    assert older["session"]["_newest_message_uid"] == full_uids[1]

    # Cursor at the end of the transcript hits the same renderable-row shift.
    cursor_tail, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[-1], "msg_limit": 3}
    )
    # messages before the last tool row: raw window 6..7 are tool rows, shift
    # back to the newest non-tool row at index 4 -> window [2..4].
    assert _uids(cursor_tail) == full_uids[2:5]
    assert cursor_tail["session"]["_messages_offset"] == 2
    assert cursor_tail["session"]["_messages_truncated"] is True
    assert cursor_tail["session"]["_oldest_message_uid"] == full_uids[2]
    assert cursor_tail["session"]["_newest_message_uid"] == full_uids[4]


def test_session_tool_calls_window_follows_msg_before_uid(routes_mod):
    messages = _sidecar_messages(10)
    tool_calls = [
        {"id": f"tc-{idx}", "assistant_msg_idx": idx, "name": "terminal"}
        for idx in (2, 4, 6, 8)
    ]
    session = _FakeSession("tool-calls-session", messages, tool_calls=tool_calls)
    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)

    # Tail window: messages 6..9 -> only tool calls anchored at 6 and 8.
    tail, _ = _run_session(routes_mod, session, {"msg_limit": 4})
    assert _uids(tail) == full_uids[6:10]
    assert [tc["id"] for tc in tail["session"]["tool_calls"]] == ["tc-6", "tc-8"]

    # UID page: messages 4..7 -> only tool calls anchored at 4 and 6.
    page, _ = _run_session(
        routes_mod, session, {"msg_before_uid": full_uids[8], "msg_limit": 4}
    )
    assert _uids(page) == full_uids[4:8]
    assert page["session"]["_messages_offset"] == 4
    assert page["session"]["_messages_truncated"] is True
    assert [tc["id"] for tc in page["session"]["tool_calls"]] == ["tc-4", "tc-6"]


def test_msg_before_uid_validation_errors(routes_mod):
    messages = _sidecar_messages(10)
    session = _FakeSession("validation-session", messages)
    full, _ = _run_session(routes_mod, session)
    uid = _uids(full)[4]

    combined, meta = _run_session(
        routes_mod,
        session,
        {"msg_before": 4, "msg_before_uid": uid, "msg_limit": 3},
    )
    assert meta.get("status") == 400
    assert "cannot be combined" in combined["error"].lower()

    combined_empty_numeric, meta = _run_session(
        routes_mod,
        session,
        {"msg_before": "", "msg_before_uid": uid, "msg_limit": 3},
    )
    # An empty legacy value is treated as absent; the valid UID cursor works.
    assert meta.get("status") is None
    assert _uids(combined_empty_numeric) == _uids(full)[1:4]

    unknown, meta = _run_session(
        routes_mod, session, {"msg_before_uid": "does-not-exist", "msg_limit": 3}
    )
    assert meta.get("status") == 400
    assert "Unknown msg_before_uid" in unknown["error"]

    empty_uid, meta = _run_session(
        routes_mod, session, {"msg_before_uid": "", "msg_limit": 3}
    )
    assert meta.get("status") == 400
    assert "non-empty" in empty_uid["error"].lower()

    bad_numeric_and_uid, meta = _run_session(
        routes_mod,
        session,
        {"msg_before": "bogus", "msg_before_uid": uid, "msg_limit": 3},
    )
    assert meta.get("status") == 400
    assert "cannot be combined" in bad_numeric_and_uid["error"].lower()


def test_msg_before_uid_sanitizes_unsafe_existing_uids_and_accepts_url_encoding(
    routes_mod,
):
    messages = [
        {
            "role": "user",
            "content": "first",
            "timestamp": 1.0,
            "message_uid": "uid #1/2?a=b&c",
        },
        {
            "role": "assistant",
            "content": "second",
            "timestamp": 2.0,
            "message_uid": "safe-uid.1_2",
        },
        {"role": "user", "content": "third", "timestamp": 3.0},
    ]
    session = _FakeSession("encoded-uid-session", messages)
    full, _ = _run_session(routes_mod, session)
    full_uids = _uids(full)
    # Unsafe existing UIDs are hashed into redaction-safe tokens; safe existing
    # UIDs are preserved.
    assert full_uids[0].startswith("local-uid-")
    assert " " not in full_uids[0] and "?" not in full_uids[0]
    assert full_uids[1] == "safe-uid.1_2"

    page, meta = _run_session(
        routes_mod,
        session,
        {"msg_before_uid": full_uids[2], "msg_limit": 1},
    )
    assert meta.get("status") is None
    assert _uids(page) == [full_uids[1]]
    assert page["session"]["_messages_offset"] == 1
    assert page["session"]["_messages_truncated"] is True

    # Percent-encoded cursor values are decoded before lookup.
    encoded_params = urlencode(
        {
            "session_id": session.session_id,
            "messages": "1",
            "resolve_model": "0",
            "msg_before_uid": "safe-uid.1_2",
            "msg_limit": "1",
        }
    )
    raw_query = encoded_params.replace(
        "msg_before_uid=safe-uid.1_2",
        "msg_before_uid=safe%2Duid%2E1%5F2",
    )
    encoded_page, encoded_meta = _run_session(
        routes_mod, session, raw_query=raw_query
    )
    assert encoded_meta.get("status") is None
    assert _uids(encoded_page) == [full_uids[0]]

    # Explicit/persisted message_uid stays stable when mutable fields change.
    session.messages[0]["content"] = "first edited"
    session.messages[0]["timestamp"] = 5.0
    after_edit, _ = _run_session(routes_mod, session)
    assert _uids(after_edit) == full_uids
    assert after_edit["session"]["messages"][0]["content"] == "first edited"
    page_after_edit, meta = _run_session(
        routes_mod,
        session,
        {"msg_before_uid": full_uids[2], "msg_limit": 1},
    )
    assert meta.get("status") is None
    assert _uids(page_after_edit) == [full_uids[1]]


def test_existing_message_uid_sanitization_unique_suffixes_and_cursor_lookup(
    routes_mod,
):
    sid = "sanitize-uid-session"
    long_uid = "a" * 200
    session = _FakeSession(
        sid,
        [
            {
                "role": "user",
                "content": "safe",
                "timestamp": 1.0,
                "message_uid": "safe-1",
            },
            {
                "role": "assistant",
                "content": "sensitive",
                "timestamp": 2.0,
                "message_uid": "sk-live-secret-value",
            },
            {
                "role": "user",
                "content": "long",
                "timestamp": 3.0,
                "message_uid": long_uid,
            },
            {
                "role": "assistant",
                "content": "dup-1",
                "timestamp": 4.0,
                "message_uid": "dup",
            },
            {
                "role": "user",
                "content": "dup-2",
                "timestamp": 5.0,
                "message_uid": "dup",
            },
            {
                "role": "assistant",
                "content": "dup-explicit-2",
                "timestamp": 6.0,
                "message_uid": "dup-2",
            },
            {
                "role": "user",
                "content": "task-dup-1",
                "timestamp": 7.0,
                "message_uid": "task",
            },
            {
                "role": "assistant",
                "content": "task-dup-2",
                "timestamp": 8.0,
                "message_uid": "task",
            },
        ],
    )

    first, _ = _run_session(routes_mod, session)
    uids = _uids(first)
    assert len(uids) == 8
    assert len(set(uids)) == 8
    assert uids[0] == "safe-1"
    # Unsafe/sensitive/overlong existing UIDs are replaced by safe hashes.
    for index in (1, 2):
        assert uids[index].startswith("local-uid-")
        assert uids[index] != long_uid
        assert not _might_contain_sensitive_text(uids[index])
        assert _redact_text(uids[index], _enabled=True) == uids[index]
    # Duplicate existing UIDs keep the first occurrence and get deterministic
    # unique suffixes; an explicit later "dup-2" keeps its own value.
    assert uids[3] == "dup"
    assert uids[4] == "dup-3"
    assert uids[5] == "dup-2"
    assert len(set(uids[3:6])) == 3
    # A duplicate suffix that would create a redaction-sensitive token (e.g.
    # "task-2" containing "sk-") is hashed as well.
    assert uids[6] == "task"
    assert uids[7].startswith("local-uid-")
    assert not _might_contain_sensitive_text(uids[7])
    assert _redact_text(uids[7], _enabled=True) == uids[7]

    repeated, _ = _run_session(routes_mod, session)
    assert _uids(repeated) == uids

    # Both duplicate occurrences are independently addressable as cursors and
    # desensitized hashed UIDs still resolve.
    page_second_dup, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[4], "msg_limit": 10}
    )
    assert meta.get("status") is None
    assert _uids(page_second_dup) == uids[:4]
    page_first_dup, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[3], "msg_limit": 10}
    )
    assert meta.get("status") is None
    assert _uids(page_first_dup) == uids[:3]
    page_hashed, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[2], "msg_limit": 1}
    )
    assert meta.get("status") is None
    assert _uids(page_hashed) == [uids[1]]


def test_unknown_uid_error_echo_is_bounded_and_long_param_is_rejected(routes_mod):
    session = _FakeSession("echo-session", _sidecar_messages(4))

    huge = "x" * 5000
    rejected, meta = _run_session(
        routes_mod, session, {"msg_before_uid": huge, "msg_limit": 2}
    )
    assert meta.get("status") == 400
    assert "Unknown msg_before_uid" in rejected["error"]
    assert "too long" in rejected["error"].lower()
    assert "...(truncated)" in rejected["error"]
    assert huge not in rejected["error"]
    assert len(rejected["error"]) < 200

    long_unknown = "unknown-" + "y" * 100
    unknown, meta = _run_session(
        routes_mod, session, {"msg_before_uid": long_unknown, "msg_limit": 2}
    )
    assert meta.get("status") == 400
    assert "Unknown msg_before_uid" in unknown["error"]
    assert "...(truncated)" in unknown["error"]
    assert long_unknown not in unknown["error"]
    assert len(unknown["error"]) < 200

    direct = routes_mod._resolve_message_page(
        _sidecar_messages(2), msg_before_uid="z" * 5000, msg_limit=1
    )
    assert direct["error"].startswith("Unknown msg_before_uid:")
    assert "...(truncated)" in direct["error"]
    assert len(direct["error"]) < 200


def test_generated_and_existing_message_uids_fit_query_limit(routes_mod):
    safe_128 = "u" + "a" * 127
    session = _FakeSession(
        "uid-limit-session",
        [
            {
                "role": "user",
                "content": "existing-128",
                "timestamp": 1.0,
                "message_uid": safe_128,
            },
            {
                "role": "assistant",
                "content": "long-explicit-id",
                "timestamp": 2.0,
                "id": "x" * 120,
            },
            {
                "role": "user",
                "content": "duplicate-128",
                "timestamp": 3.0,
                "message_uid": safe_128,
            },
        ],
    )
    full, _ = _run_session(routes_mod, session)
    uids = _uids(full)
    assert len(uids) == 3
    assert uids[0] == safe_128
    assert len(uids[0]) == 128
    # "local-id-" + 120-char id would exceed the 128-char query limit, so the
    # identity is hashed to a bounded token instead.
    assert uids[1].startswith("local-id-")
    assert len(uids[1]) <= 128
    # A duplicated 128-char UID must also stay bounded after suffixing.
    assert len(set(uids)) == 3
    assert len(uids[2]) <= 128
    assert uids[2].startswith("local-uid-")

    page, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[1], "msg_limit": 1}
    )
    assert meta.get("status") is None
    assert _uids(page) == [uids[0]]
    all_older, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[2], "msg_limit": 10}
    )
    assert meta.get("status") is None
    assert _uids(all_older) == uids[:2]
    empty_page, meta = _run_session(
        routes_mod, session, {"msg_before_uid": uids[0], "msg_limit": 1}
    )
    assert meta.get("status") is None
    assert empty_page["session"]["messages"] == []


def test_explicit_identity_uid_policy_is_preserved(routes_mod):
    sid = "explicit-id-session"
    session = _FakeSession(
        sid,
        [
            {"role": "user", "content": "a", "timestamp": 1.0, "id": "dup-id"},
            {"role": "assistant", "content": "b", "timestamp": 2.0, "id": "dup-id"},
            {
                "role": "user",
                "content": "c",
                "timestamp": 3.0,
                "message_id": "m-1",
            },
            {"role": "assistant", "content": "d", "timestamp": 4.0},
        ],
    )
    full, _ = _run_session(routes_mod, session)
    uids = _uids(full)
    # Duplicate explicit ids keep the prior occurrence-suffix policy; the
    # identity-less row uses positional identity.
    assert uids == [
        "local-id-dup-id",
        "local-id-dup-id-2",
        "local-id-m-1",
        _positional_uid(sid, 3),
    ]

    session.messages[0]["content"] = "a edited"
    session.messages[1]["content"] = "b edited"
    session.messages[2]["content"] = "c edited"
    session.messages[3]["content"] = "d edited"
    after_edit, _ = _run_session(routes_mod, session)
    assert _uids(after_edit) == uids


def test_cli_fallback_path_attaches_uids_and_window_metadata(routes_mod):
    messages = _sidecar_messages(6)
    for index, message in enumerate(messages):
        message["message_uid"] = str(200 + index)
    cli_meta = {
        "title": "CLI Session",
        "created_at": 1.0,
        "updated_at": 2.0,
        "last_message_at": 3.0,
        "source_tag": "cli",
        "raw_source": "cli",
        "session_source": "cli",
        "source_label": "CLI",
        "message_count": 6,
    }

    def _call(query):
        calls = []
        params = {
            "session_id": "cli-only",
            "messages": "1",
            "resolve_model": "0",
            **query,
        }
        parsed = urlparse("/api/session?" + urlencode(params))
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(routes_mod, "get_session", side_effect=KeyError("cli-only"))
            )
            stack.enter_context(
                patch.object(
                    routes_mod, "_lookup_cli_session_metadata", return_value=cli_meta
                )
            )
            stack.enter_context(
                patch.object(
                    routes_mod, "get_cli_session_messages", return_value=messages
                )
            )
            stack.enter_context(
                patch.object(
                    routes_mod, "redact_session_data", side_effect=lambda raw: raw
                )
            )
            stack.enter_context(
                patch.object(
                    routes_mod,
                    "j",
                    side_effect=lambda handler, payload, **kwargs: calls.append(
                        (payload, kwargs)
                    )
                    or True,
                )
            )
            routes_mod.handle_get(MagicMock(), parsed)
        assert calls, "handle_get did not emit a response"
        return calls[-1]

    tail, meta = _call({"msg_limit": "2"})
    assert meta.get("status") is None
    session = tail["session"]
    assert _uids(tail) == ["204", "205"]
    assert session["message_count"] == 6
    assert session["_messages_offset"] == 4
    assert session["_messages_truncated"] is True
    assert session["_oldest_message_uid"] == "204"
    assert session["_newest_message_uid"] == "205"

    older, meta = _call({"msg_before_uid": "204", "msg_limit": "2"})
    assert meta.get("status") is None
    assert _uids(older) == ["202", "203"]
    assert older["session"]["_messages_offset"] == 2
    assert older["session"]["_messages_truncated"] is True

    unknown, meta = _call({"msg_before_uid": "missing", "msg_limit": "2"})
    assert meta.get("status") == 400
    assert "Unknown msg_before_uid" in unknown["error"]
