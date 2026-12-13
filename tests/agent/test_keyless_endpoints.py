"""Keyless endpoint tests for the web-search vendors (G-15 / A3-3 rollout).

All transport is mocked — zero real network. Live endpoint verification is
done separately via the curl archive in
docs/plans/2026-09-02-a3-3-keyless-endpoints-analysis.md."""

import httpx
import pytest


# ── firecrawl (raw REST, no key) ────────────────────────────────────────

@pytest.fixture
def firecrawl_provider():
    from plugins.web.firecrawl.provider import FirecrawlWebSearchProvider

    return FirecrawlWebSearchProvider()


def test_firecrawl_is_keyless_available(firecrawl_provider):
    assert firecrawl_provider.is_keyless_available() is True


def test_firecrawl_search_keyless_no_auth_header(firecrawl_provider, tmp_path, monkeypatch):
    captured = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"success": True, "data": [
                {"url": "https://x", "title": "X",
                 "description": "desc", "markdown": "# X"},
            ]}

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["body"] = json
        captured["headers"] = headers
        return _Resp()

    monkeypatch.setenv("FIRECRAWL_KEYLESS_API_URL", "https://fake.fc")

    monkeypatch.setattr(httpx, "post", _fake_post)

    out = firecrawl_provider.search_keyless("test query", limit=3)

    assert captured["url"] == "https://fake.fc/v1/search"
    assert captured["body"]["query"] == "test query"
    assert captured["body"]["limit"] == 3
    assert "Authorization" not in (captured["headers"] or {})
    assert "api_key" not in (captured["body"] or {})
    assert out["success"] is True
    assert out["data"]["web"][0]["url"] == "https://x"
    assert out["data"]["web"][0]["position"] == 1


@pytest.mark.asyncio
async def test_firecrawl_extract_keyless_legacy_shape(firecrawl_provider, tmp_path, monkeypatch):
    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"success": True, "data": {
                "markdown": "# Page",
                "metadata": {"title": "Page"},
            }}

    monkeypatch.setenv("FIRECRAWL_KEYLESS_API_URL", "https://fake.fc")

    monkeypatch.setattr(httpx, "post",
                        lambda url, json=None, headers=None, timeout=None: _Resp())

    out = await firecrawl_provider.extract_keyless(["https://example.com"])
    assert out[0]["url"] == "https://example.com"
    assert out[0]["content"] == "# Page"
    assert out[0]["metadata"]["title"] == "Page"


@pytest.mark.asyncio
async def test_firecrawl_extract_keyless_per_url_error(firecrawl_provider, tmp_path, monkeypatch):
    def _boom(url, json=None, headers=None, timeout=None):
        raise RuntimeError("refused")

    monkeypatch.setenv("FIRECRAWL_KEYLESS_API_URL", "https://fake.fc")

    monkeypatch.setattr(httpx, "post", _boom)

    out = await firecrawl_provider.extract_keyless(["https://bad.example"])
    assert "error" in out[0]


# ── parallel (stateless MCP JSON-RPC) ───────────────────────────────────

@pytest.fixture
def parallel_provider():
    from plugins.web.parallel.provider import ParallelWebSearchProvider

    return ParallelWebSearchProvider()


def test_parallel_is_keyless_available(parallel_provider):
    assert parallel_provider.is_keyless_available() is True


def test_parallel_search_keyless_stateless_call(parallel_provider, monkeypatch):
    import agent.web_keyless_mcp as wk

    captured = {}

    def _fake_call(endpoint, tool, arguments, timeout=60.0):
        captured["endpoint"] = endpoint
        captured["tool"] = tool
        captured["arguments"] = arguments
        return "first line\nsecond line"

    monkeypatch.setattr(wk, "mcp_call", _fake_call)
    monkeypatch.setenv("PARALLEL_KEYLESS_MCP_URL", "https://fake.parallel/mcp")

    out = parallel_provider.search_keyless("test query", limit=5)
    assert out["success"] is True
    assert captured["endpoint"] == "https://fake.parallel/mcp"
    assert captured["tool"] == "web_search"
    assert captured["arguments"]["query"] == "test query"
    assert out["data"]["web"][0]["position"] == 1
    assert len(out["data"]["web"]) == 2


@pytest.mark.asyncio
async def test_parallel_extract_keyless(parallel_provider, monkeypatch):
    import agent.web_keyless_mcp as wk

    captured = {}

    def _fake_call(endpoint, tool, arguments, timeout=60.0):
        captured["tool"] = tool
        captured["arguments"] = arguments
        return "page content"

    monkeypatch.setattr(wk, "mcp_call", _fake_call)

    out = await parallel_provider.extract_keyless(["https://example.com"])
    assert out[0]["content"] == "page content"
    assert captured["tool"] == "web_fetch"
    assert captured["arguments"] == {"url": "https://example.com"}


def test_mcp_session_call_handshake_sequence(monkeypatch):
    """Exa (session MCP): initialize → session header → initialized →
    tools/call, SSE-framed responses unwrapped."""
    import agent.web_keyless_mcp as wk

    calls = []

    class _Resp:
        status_code = 200
        headers = {"mcp-session-id": "sess-123"}
        text = (
            'event: message\n'
            'data: {"jsonrpc":"2.0","id":9,"result":{"content":'
            '[{"type":"text","text":"found it"}]}}\n'
        )
        # WE-01 decode path reads .content (+ Content-Type charset)
        content = text.encode("utf-8")

        def raise_for_status(self):
            return None

    def _fake_post(endpoint, json=None, headers=None, timeout=None):
        calls.append((json.get("method"), headers.get("Mcp-Session-Id")))
        return _Resp()

    monkeypatch.setattr(wk.httpx, "post", _fake_post)

    text = wk.mcp_session_call("https://fake.exa/mcp", "web_search_exa",
                               {"query": "q", "numResults": 3})
    assert text == "found it"
    # sequence: initialize (no session) → initialized (session) → tools/call
    assert calls[0][0] == "initialize" and calls[0][1] is None
    assert calls[1][0] == "notifications/initialized" and calls[1][1] == "sess-123"
    assert calls[2][0] == "tools/call" and calls[2][1] == "sess-123"
    assert calls[2][1] is not None or calls[1][1] == "sess-123"


# ── exa (session MCP, keyless) ──────────────────────────────────────────

@pytest.fixture
def exa_provider():
    from plugins.web.exa.provider import ExaWebSearchProvider

    return ExaWebSearchProvider()


def test_exa_is_keyless_available(exa_provider):
    assert exa_provider.is_keyless_available() is True


def test_exa_search_keyless_parses_text_blob(exa_provider, monkeypatch):
    import agent.web_keyless_mcp as wk

    blob = (
        "Title: First Result\n"
        "URL: https://first.example\n"
        "Published: 2026-09-01\n"
        "Author: N/A\n"
        "Highlights:\n"
        "some highlights here\n"
        "Title: Second Result\n"
        "URL: https://second.example\n"
        "Highlights:\n"
        "other\n"
    )
    captured = {}

    def _fake_call(endpoint, tool, arguments, timeout=60.0):
        captured["endpoint"] = endpoint
        captured["tool"] = tool
        captured["arguments"] = arguments
        return blob

    monkeypatch.setattr(wk, "mcp_session_call", _fake_call)

    out = exa_provider.search_keyless("intellect agent", limit=5)
    assert out["success"] is True
    web = out["data"]["web"]
    assert [w["url"] for w in web] == [
        "https://first.example", "https://second.example"]
    assert web[0]["position"] == 1
    assert "some highlights here" in web[0]["description"]
    assert captured["tool"] == "web_search_exa"
    assert captured["arguments"]["numResults"] == 5


def test_exa_search_keyless_unparseable_blob_falls_back(exa_provider, monkeypatch):
    import agent.web_keyless_mcp as wk

    monkeypatch.setattr(
        wk, "mcp_session_call",
        lambda *a, **kw: "completely unstructured response body")

    out = exa_provider.search_keyless("q")
    assert out["success"] is True
    web = out["data"]["web"]
    assert len(web) == 1
    assert web[0]["note"] == "text-only result"
    assert "unstructured" in web[0]["description"]


@pytest.mark.asyncio
async def test_exa_extract_keyless(exa_provider, monkeypatch):
    from plugins.web.exa import provider as exa_prov

    captured = {}

    def _fake_call(endpoint, tool, arguments, timeout=60.0):
        captured["tool"] = tool
        captured["arguments"] = arguments
        return "page body"

    monkeypatch.setattr(wk := __import__(
        "agent.web_keyless_mcp", fromlist=["mcp_session_call"]),
        "mcp_session_call", _fake_call)
    _ = wk

    out = await exa_prov.ExaWebSearchProvider.extract_keyless(
        exa_provider, ["https://example.com"])
    assert out[0]["content"] == "page body"
    assert captured["tool"] == "web_fetch_exa"


# ── WE-01: transport robustness ─────────────────────────────────────────

def test_unwrap_sse_keeps_u2028_inside_json_strings():
    """str.splitlines() cuts at U+2028 — a legal character INSIDE a JSON
    string — truncating the data: payload mid-line. The SSE split must
    treat only CRLF/CR/LF as line terminators (raw U+2028, not the escape)."""
    from agent.web_keyless_mcp import _extract_text, _unwrap_sse

    text = "A\u2028B"  # escape in source -> RAW U+2028 at runtime
    data_line = (
        'data: {"result": {"content": [{"text": "' + text + '"}], '
        '"isError": false}}'
    )
    body = f"event: message\r\n{data_line}\r\n\r\n"
    assert chr(0x2028) in body  # the RAW character is in the bytes

    result = _unwrap_sse(body)
    assert result is not None, (
        "U+2028 inside the JSON string must not break SSE parsing"
    )
    assert _extract_text(result.get("result") or {}) == text


def test_unwrap_sse_bare_cr_frames():
    """Bare CR (no LF) is a valid SSE frame terminator."""
    from agent.web_keyless_mcp import _unwrap_sse

    body = (
        'data: {"id": 1}\r'
        'data: {"result": {"content": [{"text": "ok"}]}}\r'
    )
    result = _unwrap_sse(body)
    assert result is not None
    assert (result.get("result") or {}).get("content")[0]["text"] == "ok"


def test_post_json_decodes_declared_charset(monkeypatch):
    """A Content-Type charset=gbk body must be decoded as GBK (utf-8 would
    yield mojibake that fails JSON parsing or corrupts text)."""

    import agent.web_keyless_mcp as wk

    body = (
        'data: {"result": {"content": [{"text": "中文结果"}]}}\n\n'
    ).encode("gbk")

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        headers = {"content-type": "text/event-stream; charset=gbk",
                   "mcp-session-id": ""}

        content = body

    captured = {}

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        return _Resp()

    monkeypatch.setattr(httpx, "post", _fake_post)
    _session, result = wk._post_json("https://mcp.example/", {"q": 1}, 5)
    assert result is not None
    assert wk._extract_text(result.get("result") or {}) == "中文结果"
    _ = captured


def test_mcp_call_no_text_content_message(monkeypatch):
    """A parsed-but-empty envelope reports 'no text content', distinct from
    the missing-payload error."""
    from types import SimpleNamespace


    from agent.web_keyless_mcp import mcp_call

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        headers = {"content-type": "application/json"}
        content = b'{"result": {"content": []}, "isError": false}'

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
    try:
        mcp_call("https://mcp.example/", "search", {})
    except RuntimeError as exc:
        assert "no text content" in str(exc)
        assert "no payload" not in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected a no-text-content RuntimeError")
    _ = SimpleNamespace  # linter guard


def test_firecrawl_extract_keyless_reports_final_url(firecrawl_provider, monkeypatch):
    """WE-01: the keyless firecrawl scrape reports the vendor's final URL
    (post-redirect) instead of hard-coding the request URL — the tool
    layer's policy re-check reads it."""
    import asyncio
    from unittest.mock import patch

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "success": True,
                "data": {
                    "markdown": "# X",
                    "metadata": {
                        "url": "https://final.example/after-redirect",
                        "title": "X",
                    },
                },
            }

    with patch("httpx.post", lambda *a, **k: _Resp()):
        results = asyncio.run(
            firecrawl_provider.extract_keyless(["https://orig.example/page"])
        )

    entry = results[0]
    assert entry["url"] == "https://final.example/after-redirect"
    assert entry["metadata"]["sourceURL"] == "https://final.example/after-redirect"


def test_post_json_unknown_charset_falls_back_to_utf8(monkeypatch):
    """Q-WE1-02: an unknown charset name (LookupError on .decode) falls
    back to UTF-8 with replacement instead of crashing the parser."""
    import httpx

    import agent.web_keyless_mcp as wk

    body = 'data: {"result": {"content": [{"text": "ok"}]}}\n\n'.encode("utf-8")

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        headers = {"content-type": "text/event-stream; charset=x-nonexistent"}
        content = body

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
    _session, result = wk._post_json("https://mcp.example/", {"q": 1}, 5)
    assert result is not None
    assert wk._extract_text(result.get("result") or {}) == "ok"
