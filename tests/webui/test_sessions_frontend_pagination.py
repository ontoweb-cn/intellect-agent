"""Source contracts for WebUI session-list cursor pagination consumption (R-07 Phase B).

The WebUI has no jsdom harness. These checks lock the frontend contract in
``webui/static/sessions.js``: default paged requests (limit=50) without a
search query, full scoped requests while searching, scope-bound pagination
reset, Load more consuming ``next_cursor``, refresh-by-loaded-range, server
counts, focus_session merging, and append-mode side-effect isolation.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SESSIONS = (_ROOT / "webui" / "static" / "sessions.js").read_text(encoding="utf-8")
_STYLE = (_ROOT / "webui" / "static" / "style.css").read_text(encoding="utf-8")
_I18N = (_ROOT / "webui" / "static" / "i18n.js").read_text(encoding="utf-8")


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


def test_pagination_state_and_page_size_exist():
    assert "const SESSION_LIST_PAGE_SIZE = 50;" in _SESSIONS
    assert "const SESSION_LIST_MAX_LIMIT = 500;" in _SESSIONS
    for state in (
        "_sessionListNextCursor",
        "_sessionListHasMore",
        "_sessionListLoadedLimit",
        "_sessionListLoadingMore",
        "_sessionListCounts",
    ):
        assert f"let {state}" in _SESSIONS, state


def test_query_builder_carries_scope_focus_and_conditional_limit():
    body = _function_body(_SESSIONS, "_buildSessionListQuery")
    assert "params.set('all_profiles','1')" in body
    assert "params.set('source_kind',_sessionListEffectiveSourceFilter())" in body
    assert "params.set('project_id',_activeProject)" in body
    assert "params.set('include_archived',_showArchived?'1':'0')" in body
    assert "if(q) params.set('q',q)" in body
    assert "params.set('focus_session_id',focusSid)" in body
    # limit/cursor are only sent for cursor-paged requests; search requests
    # call this with no limit so they stay full (no limit/cursor).
    assert "if(Number.isFinite(limit)&&limit>0)" in body
    assert "params.set('limit',String(Math.min(Math.max(1,Math.round(limit)),SESSION_LIST_MAX_LIMIT)))" in body
    assert "if(cursor) params.set('cursor',String(cursor))" in body


def test_no_search_uses_paged_refresh_and_search_falls_back_to_full():
    body = _function_body(_SESSIONS, "renderSessionList")
    assert "const searchQuery=_sessionListSearchQuery();" in body
    assert "searchQuery\n      ? api('/api/sessions?'+_buildSessionListQuery({}).toString())\n      : _fetchSessionListForRefresh(_sessionListLoadedLimit)" in body
    assert "scopeKey!==_sessionListRequestedScopeKey" in body
    assert "_resetSessionListPagination();" in body
    assert "if (scopeKey !== _sessionListScopeKey()) return;" in body
    assert "_applySessionListPayload(sessData,projData,{scopeKey});" in body
    # Old unconditional full-list fetch must be gone.
    assert "api('/api/sessions' + allProfilesQS)" not in body


def test_refresh_fetches_loaded_range_without_cursor_in_normal_path():
    body = _function_body(_SESSIONS, "_fetchSessionListForRefresh")
    assert "const totalLimit=Math.max(SESSION_LIST_PAGE_SIZE, Number(requestedLimit)||SESSION_LIST_PAGE_SIZE);" in body
    assert "let cursor=null;" in body
    assert "params=_buildSessionListQuery({limit:pageLimit,cursor})" in body
    assert "limit:totalLimit" in body
    # Extra cursor pages are only a fallback for ranges above the server cap.
    assert "pageLimit=Math.min(totalLimit,SESSION_LIST_MAX_LIMIT);" in body
    assert "pageLimit=Math.min(SESSION_LIST_PAGE_SIZE,remaining);" in body
    assert "if(!hasMore||remaining<=0||!rows.length)" in body


def test_apply_payload_supports_append_and_keeps_replace_side_effects():
    assert "function _applySessionListPayload(sessData, projData, opts={})" in _SESSIONS
    body = _function_body(_SESSIONS, "_applySessionListPayload")
    assert "const append=Boolean(opts&&opts.append);" in body
    assert "_sessionListAppendRows(_allSessions, incomingRows)" in body
    assert "_sessionListPayloadRows(payload)" in body
    assert "_sessionListLoadingMore=false;" in body
    assert "_sessionListNextCursor=nextCursor;" in body
    assert "_sessionListHasMore=hasMore;" in body
    assert "_sessionListLoadedLimit+=payloadLimit" in body
    assert "_sessionListCounts=serverCounts;" in body

    # Replace path must retain existing side effects.
    append_start = body.index("if(append){")
    append_end = body.index("return;", append_start)
    append_branch = body[append_start:append_end]
    assert "_allProjects" not in append_branch
    assert "_serverTimeDelta" not in append_branch
    assert "_serverTz" not in append_branch
    assert "_clearLineageReportCache" not in append_branch
    replace_branch = body[append_end:]
    for marker in (
        "_otherProfileCount = payload.other_profile_count || 0;",
        "_serverTimeDelta = Date.now()",
        "_serverTz = payload.server_tz;",
        "_allProjects = (projData && projData.projects) || [];",
        "_clearLineageReportCache();",
        "_mergeOptimisticFirstTurnSessions(serverSessions)",
        "ensureSessionEventsSSE();",
        "renderSessionListFromCache();",
    ):
        assert marker in replace_branch, marker
    # Full (q) responses reset the paged range so the next paged load starts fresh.
    assert "_sessionListLoadedLimit=SESSION_LIST_PAGE_SIZE;" in replace_branch


def test_focus_session_is_merged_and_deduped():
    body = _function_body(_SESSIONS, "_sessionListPayloadRows")
    assert "sessData.focus_session" in body
    assert "focusRow.session_id" in body
    assert "rows.push(focusRow)" in body
    append_body = _function_body(_SESSIONS, "_sessionListAppendRows")
    assert "indexBySid" in append_body
    assert "merged[idx]=_mergeAppendedSessionRow(merged[idx], row)" in append_body


def test_load_more_consumes_cursor_with_generation_and_retry_guards():
    body = _function_body(_SESSIONS, "loadMoreSessions")
    assert "if(_sessionListLoadingMore) return;" in body
    assert "const cursor=_sessionListNextCursor;" in body
    assert "if(!_sessionListHasMore||!cursor) return;" in body
    assert "const gen=_renderSessionListGen;" in body
    assert "const scopeKey=_sessionListScopeKey();" in body
    assert "_buildSessionListQuery({limit:SESSION_LIST_PAGE_SIZE,cursor})" in body
    assert "if(gen!==_renderSessionListGen) return;" in body
    assert "if(scopeKey!==_sessionListScopeKey()) return;" in body
    assert "_applySessionListPayload(sessData,null,{append:true});" in body
    assert "session_load_more_failed" in body
    # Cursor is retained on failure (no cursor mutation in the catch/finally).
    assert "_sessionListNextCursor=null" not in body


def test_load_more_button_rendered_at_bottom_with_loading_disabled():
    body = _function_body(_SESSIONS, "renderSessionListFromCache")
    assert "if(_sessionListHasMore&&_sessionListNextCursor){" in body
    assert "moreBtn.id='sessionLoadMoreBtn';" in body
    assert "moreBtn.disabled=Boolean(_sessionListLoadingMore);" in body
    assert "void loadMoreSessions();" in body
    assert "moreBtn.dataset.nextCursor=_sessionListNextCursor;" in body
    assert "t('session_load_more_loading'):t('session_load_more')" in body
    assert "t('session_load_more_failed'" in _function_body(_SESSIONS, "loadMoreSessions")
    assert ".session-load-more{" in _STYLE
    assert ".session-load-more:disabled{" in _STYLE


def test_load_more_i18n_keys_exist_in_all_locales():
    assert _I18N.count("session_load_more:") == 12
    assert _I18N.count("session_load_more_loading:") == 12
    assert _I18N.count("session_load_more_failed:") == 12
    assert _I18N.count("session_load_older_failed:") == 12


def test_refresh_loop_guards_generation_scope_and_duplicate_cursors():
    body = _function_body(_SESSIONS, "_fetchSessionListForRefresh")
    assert "const gen=_renderSessionListGen;" in body
    assert "const scopeKey=_sessionListScopeKey();" in body
    assert "const seenCursors=new Set();" in body
    assert (
        body.count(
            "if(gen!==_renderSessionListGen||scopeKey!==_sessionListScopeKey()) return null;"
        )
        == 2
    )
    assert "if(seenCursors.has(cursor)){" in body
    assert "seenCursors.add(cursor);" in body
    assert "hasMore=false;" in body
    assert "cursor=null;" in body
    assert "break;" in body
    # The 128-pass ceiling remains as the final safety bound.
    assert "for(let pass=0;pass<128;pass+=1){" in body
    # Stale loops return null; renderSessionList must ignore that result.
    render_body = _function_body(_SESSIONS, "renderSessionList")
    assert "if(!sessData) return;" in render_body


def test_server_counts_override_client_counts_with_fallback():
    body = _function_body(_SESSIONS, "renderSessionListFromCache")
    assert "_sessionListServerCount('webui')" in body
    assert "_sessionListServerCount('cli')" in body
    assert "_sessionListServerCount('archived')" in body
    assert "_sessionListServerCount('unassigned')" in body
    assert "serverWebuiCount!==null" in body
    assert "serverCliCount!==null" in body
    assert "serverArchivedCount!==null" in body
    assert "serverUnassignedCount>0" in body
    # Legacy client-side fallbacks remain present.
    assert "withMessages.filter(s=>!_isCliSession(s)).length" in body
    assert "withMessages.filter(s=>_isCliSession(s)).length" in body
    assert "projectFiltered.filter(s=>s.archived).length" in body
    assert "profileFiltered.some(s=>!s.project_id)" in body


def test_scope_changes_reset_pagination_and_refresh():
    filter_body = _function_body(_SESSIONS, "filterSessions")
    assert "_resetSessionListPagination();" in filter_body
    assert "renderSessionList()" in filter_body
    assert "_sessionListSearchRefreshTimer = setTimeout" in filter_body

    source_body = _function_body(_SESSIONS, "_setSessionSourceFilter")
    assert "_resetSessionListPaginationAndRefresh();" in source_body

    project_body = _function_body(_SESSIONS, "_setSessionProjectFilter")
    assert "_activeProject=projectId||null;" in project_body
    assert "_resetSessionListPaginationAndRefresh();" in project_body

    archived_body = _function_body(_SESSIONS, "_setSessionArchivedFilter")
    assert "_showArchived=next;" in archived_body
    assert "_resetSessionListPaginationAndRefresh();" in archived_body

    profiles_body = _function_body(_SESSIONS, "_setShowAllProfiles")
    assert "_showAllProfiles=next;" in profiles_body
    assert "_resetSessionListPaginationAndRefresh();" in profiles_body

    render_body = _function_body(_SESSIONS, "renderSessionListFromCache")
    assert "allChip.onclick=()=>{_setSessionProjectFilter(null);};" in render_body
    assert "noneChip.onclick=()=>{_setSessionProjectFilter(NO_PROJECT_FILTER);};" in render_body
    assert "_setSessionProjectFilter(p.project_id);" in render_body
    assert "toggle.onclick=()=>{_setSessionArchivedFilter(!_showArchived);};" in render_body


def test_effective_source_and_scope_key_used_for_requests():
    assert "_sessionListEffectiveSourceFilter()" in _function_body(_SESSIONS, "_buildSessionListQuery")
    scope_body = _function_body(_SESSIONS, "_sessionListScopeKey")
    for key in (
        "all_profiles",
        "active_profile",
        "show_cli_sessions",
        "source_kind",
        "project_id",
        "include_archived",
        "q",
    ):
        assert key in scope_body
    # Pending deferred applies are guarded against stale scope payloads.
    pending_body = _function_body(_SESSIONS, "_schedulePendingSessionListApply")
    assert "payload.scopeKey!==_sessionListScopeKey()" in pending_body
