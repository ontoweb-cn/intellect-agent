"""R-07 residual: frontend message paging consumes message_uid / msg_before_uid.

The WebUI has no jsdom harness, so these checks lock the frontend contract in
``webui/static/sessions.js`` for ``_loadOlderMessages``: UID-cursor primary
path, UID-based dedupe, generation/session/suffix guards, and the retained
legacy cumulative ``msg_limit`` / numeric ``msg_before`` fallback.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SESSIONS = (_ROOT / "webui" / "static" / "sessions.js").read_text(encoding="utf-8")


def _function_body(source: str, name: str) -> str:
    for marker in (f"function {name}(", f"async function {name}("):
        start = source.find(marker)
        if start >= 0:
            break
    else:
        raise AssertionError(f"{name} not found")
    paren_depth = 0
    params_open = source.index("(", start)
    for index in range(params_open, len(source)):
        char = source[index]
        if char == "(":
            paren_depth += 1
        elif char == ")":
            paren_depth -= 1
            if paren_depth == 0:
                brace = source.find("{", index + 1)
                break
    else:
        raise AssertionError(f"{name} has unterminated parameters")
    depth = 0
    for index in range(brace, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[brace : index + 1]
    raise AssertionError(f"{name} is unterminated")


def test_uid_helpers_derive_and_dedupe_by_message_uid():
    oldest_body = _function_body(_SESSIONS, "_oldestMessageUid")
    assert "_messageUidOf" in oldest_body
    assert "if(uid) return uid;" in oldest_body

    uid_of_body = _function_body(_SESSIONS, "_messageUidOf")
    assert "m.message_uid" in uid_of_body
    assert "String(raw).trim()" in uid_of_body

    dedupe_body = _function_body(_SESSIONS, "_newOlderMessagesByUid")
    assert "seen.has(uid)" in dedupe_body
    assert "seen.add(uid)" in dedupe_body
    assert "out.push(m)" in dedupe_body


def test_load_older_primary_path_uses_msg_before_uid_cursor():
    body = _function_body(_SESSIONS, "_loadOlderMessages")
    assert "_oldestMessageUid(initialMsgs)" in body
    assert "msg_before_uid=${encodeURIComponent(oldestUid)}" in body
    assert "msg_limit=${_INITIAL_MSG_LIMIT}" in body
    # Primary UID request happens before the legacy cumulative request.
    uid_request = body.index("msg_before_uid=${encodeURIComponent(oldestUid)}")
    cumulative_request = body.index("msg_limit=${requestedLimit}")
    assert uid_request < cumulative_request
    # Old servers are detected by the absence of the new UID boundary fields,
    # which makes the UID branch fall through to the legacy path.
    assert "('_oldest_message_uid' in uidSession)" in body
    assert "('_newest_message_uid' in uidSession)" in body
    assert "usedUidCursor = true;" in body
    assert "if (!usedUidCursor)" in body
    # Prepended rows are UID-deduped and merged ahead of the current window.
    assert "_newOlderMessagesByUid(pageMsgs, S.messages)" in body
    assert "nextMessages = olderMsgs.length ? [...olderMsgs, ...(S.messages || []).filter(m => m && m.role)] : null;" in body


def test_load_older_preserves_generation_session_and_anchor_guards():
    body = _function_body(_SESSIONS, "_loadOlderMessages")
    assert "const startGeneration = _messagesGeneration;" in body
    assert "if (_messagesGeneration !== startGeneration) return;" in body
    assert "if (!S.session || S.session.session_id !== sid) return;" in body
    assert "if (_loadingSessionId !== null && _loadingSessionId !== sid) return;" in body
    assert "const anchorStillPresent = (S.messages || []).some(m => _messageUidOf(m) === oldestUid);" in body
    assert "if (!anchorStillPresent) return;" in body
    assert "if (_loadingOlder || !_messagesTruncated) return;" in body
    assert "if (_oldestIdx <= 0) { _messagesTruncated = false; return; }" in body


def test_load_older_retains_legacy_cumulative_and_numeric_msg_before_fallback():
    body = _function_body(_SESSIONS, "_loadOlderMessages")
    # Cumulative tail window fallback.
    assert "const requestedLimit = Math.max(_INITIAL_MSG_LIMIT, (S.messages || []).length + _INITIAL_MSG_LIMIT);" in body
    assert "msg_limit=${requestedLimit}" in body
    # Suffix continuity check retained for the cumulative path.
    assert "let tailMatches = expandedMsgs.length >= currentLen;" in body
    assert "_sameTranscriptMessage(expandedMsgs[start + i], currentMsgs[i])" in body
    assert "if (!tailMatches)" in body
    # Race fallback prefers a UID page when available, then degrades to numeric.
    assert "const fallbackOldestUid = _oldestMessageUid(currentMsgs);" in body
    assert "msg_before_uid=${encodeURIComponent(fallbackOldestUid)}" in body
    assert "msg_before=${_oldestIdx}" in body
    fallback_uid_pos = body.index("msg_before_uid=${encodeURIComponent(fallbackOldestUid)}")
    numeric_pos = body.index("msg_before=${_oldestIdx}")
    assert fallback_uid_pos < numeric_pos
    assert "_newOlderMessagesByUid(" in body


def test_load_older_updates_basis_render_window_and_scroll_after_prepend():
    body = _function_body(_SESSIONS, "_loadOlderMessages")
    assert "if (!olderMsgs || !olderMsgs.length)" in body
    assert "_messagesTruncated = !!responseSession._messages_truncated;" in body
    assert "_oldestIdx = responseSession._messages_offset || 0;" in body
    assert "S.messages = nextMessages;" in body
    assert "if (typeof _clearMessageHeightCache === 'function') _clearMessageHeightCache();" in body
    assert "_messageVirtForceStart=0;" in body
    assert "_messageRenderWindowSize=_currentMessageRenderWindowSize()+Math.max(addedRenderable, MESSAGE_RENDER_WINDOW_DEFAULT);" in body
    assert "renderMessages({ preserveScroll: true });" in body
    assert "container.scrollTop = oldTop + addedHeight;" in body
    assert "_scrollPinned = false;" in body
    assert "_loadingOlder = false;" in body


def test_load_older_handles_unknown_uid_400_without_infinite_retry():
    body = _function_body(_SESSIONS, "_loadOlderMessages")
    assert "let uidCursorError = null;" in body
    assert "uidErr.status === 400" in body
    assert "uidCursorError = uidErr;" in body
    assert "if (!uidData && !uidCursorError) { _loadingOlder = false; return; }" in body
    # After a rejected UID cursor, the race fallback must not retry the same
    # dead UID again; it degrades to the numeric msg_before page.
    assert "if (!uidCursorError && fallbackOldestUid) {" in body
    # Empty cumulative fallback + 400 recovery disable truncation rather than
    # leaving _messagesTruncated=true for the next scroll to retry.
    assert "if (uidCursorError) {" in body
    assert "_messagesTruncated = false;" in body
    assert "session_load_older_failed" in body
    assert "if (e && e.status === 400) {" in body
    assert "showToast(t('session_load_older_failed'" in body
    # Existing numeric msg_before fallback remains available for recovery.
    assert "msg_before=${_oldestIdx}" in body


def test_initial_load_and_full_history_basis_reset_unchanged():
    ensure_body = _function_body(_SESSIONS, "_ensureMessagesLoaded")
    assert "msg_limit=${_INITIAL_MSG_LIMIT}" in ensure_body
    assert "_messagesTruncated = !!data.session._messages_truncated;" in ensure_body
    assert "_oldestIdx = data.session._messages_offset || 0;" in ensure_body

    reset_body = _function_body(_SESSIONS, "_resetTranscriptBasis")
    assert "_messagesTruncated = false;" in reset_body
    assert "_oldestIdx = 0;" in reset_body

    full_body = _function_body(_SESSIONS, "_ensureAllMessagesLoaded")
    assert "_bumpMessagesGeneration();" in full_body
    assert "S.messages = msgs;" in full_body
    assert "_resetTranscriptBasis();" in full_body
    assert "msg_limit=" not in full_body
