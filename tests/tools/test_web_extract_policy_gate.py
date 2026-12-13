"""WE-01: the website policy gate applies to EVERY extract backend at the
tool layer — and the final (post-redirect) URL is re-checked afterwards.

Before this change only firecrawl enforced ``check_website_access``
internally; tavily/exa/parallel/keenable (keyed and keyless) reached any
URL the tool accepted. ``web_extract_tool`` now gates before dispatch
(mirroring the SSRF loop's shape) and re-checks the URL the content
actually came from. All transport is mocked — zero real network.
"""

import asyncio
import json

import pytest

from agent.web_search_provider import WebSearchProvider

BLOCK = {
    "host": "blocked.example",
    "rule": "deny-blocked.example",
    "source": "test-policy",
    "message": "Blocked by test policy (blocked.example)",
}


class _FakeProvider(WebSearchProvider):
    """Records the URLs it receives; echoes them back as results."""

    def __init__(self, name="firecrawl", result_url=None):
        self._name = name
        self.received_urls = []
        self._result_url = result_url

    @property
    def name(self):
        return self._name

    @property
    def display_name(self):
        return self._name.title()

    def is_available(self):
        return True

    def supports_extract(self):
        return True

    def supports_search(self):
        return False

    async def extract(self, urls, format=None):
        self.received_urls.extend(urls)
        return [
            {"url": self._result_url or u, "title": "", "content": "ok",
             "raw_content": "ok", "metadata": {}}
            for u in urls
        ]


@pytest.fixture
def gate_env(monkeypatch):
    """Isolated registry + one fake firecrawl + a policy that blocks
    blocked.example. Yields (web_tools, provider, policy_calls).

    ``is_safe_url`` is pinned too: the real one does DNS resolution and
    conservatively blocks unresolvable .example domains, which would race
    the policy gate under test. internal.example stands in for SSRF hits.
    """
    import tools.web_tools as web_tools
    import agent.web_search_registry as wsr

    wsr._reset_for_tests()
    provider = _FakeProvider("firecrawl")
    wsr.register_provider(provider)
    monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
    monkeypatch.setattr(
        web_tools, "_load_web_config", lambda: {"extract_backend": "firecrawl"}
    )
    monkeypatch.setattr(
        web_tools, "is_safe_url", lambda u: "internal.example" not in u
    )
    policy_calls = []

    def fake_policy(url, config_path=None):
        policy_calls.append(url)
        if "blocked.example" in url:
            return dict(BLOCK)
        return None

    monkeypatch.setattr(
        "tools.website_policy.check_website_access", fake_policy
    )
    yield web_tools, provider, policy_calls
    wsr._reset_for_tests()


def _extract(web_tools, urls):
    return json.loads(asyncio.run(
        web_tools.web_extract_tool(urls, use_llm_processing=False)
    ))


def test_policy_blocked_url_never_reaches_provider(gate_env):
    """The pre-dispatch policy gate must keep blocked URLs away from ANY
    backend (before this change only firecrawl gated internally)."""
    web_tools, provider, policy_calls = gate_env

    result = _extract(web_tools, ["https://blocked.example/page"])

    assert provider.received_urls == [], (
        "a policy-blocked URL must not reach the provider"
    )
    entry = result["results"][0]
    assert entry["error"] == BLOCK["message"]
    assert entry["blocked_by_policy"]["host"] == BLOCK["host"]
    assert entry["content"] == ""


def test_final_url_recheck_blocks_redirect_targets(gate_env):
    """A provider that follows a redirect into a blocked domain gets its
    content dropped and the entry marked final_url_blocked."""
    web_tools, provider, _ = gate_env
    provider._result_url = "https://blocked.example/redirected"

    result = _extract(web_tools, ["https://clean.example/page"])

    assert provider.received_urls == ["https://clean.example/page"]
    entry = result["results"][0]
    assert entry.get("final_url_blocked") is True
    assert entry["content"] == ""
    assert "blocked" in entry["error"].lower()


def test_unreported_final_url_degrades_to_second_confirmation(gate_env):
    """Backends that do not report redirects keep working: the re-check
    runs on the reported URL (the request URL) and clean results pass."""
    web_tools, provider, policy_calls = gate_env

    result = _extract(web_tools, ["https://clean.example/page"])

    entry = result["results"][0]
    assert entry["content"] == "ok"
    assert "final_url_blocked" not in entry
    # the URL was checked twice: pre-dispatch + post-dispatch re-check
    assert policy_calls.count("https://clean.example/page") == 2


def test_policy_gate_covers_search_only_backends_too(gate_env):
    """A second fake backend (a non-firecrawl name) is gated identically —
    the gate lives in the tool layer, not in any one provider."""
    web_tools, _, _ = gate_env
    other = _FakeProvider("tavily")
    import agent.web_search_registry as wsr
    wsr.register_provider(other)
    web_tools._load_web_config = lambda: {"extract_backend": "tavily"}

    result = _extract(web_tools, ["https://blocked.example/deep"])

    assert other.received_urls == [], (
        "non-firecrawl backends must be gated by the tool layer too"
    )
    assert result["results"][0]["error"] == BLOCK["message"]


def test_final_url_ssrf_recheck_uses_same_guard(gate_env):
    """The post-dispatch re-check applies the SSRF guard too: a provider
    that follows a redirect into a private-network address loses content."""
    web_tools, provider, _ = gate_env
    provider._result_url = "https://internal.example/secret"

    result = _extract(web_tools, ["https://clean.example/page"])

    entry = result["results"][0]
    assert entry.get("final_url_blocked") is True
    assert entry["content"] == ""
    assert "private or internal" in entry["error"]
