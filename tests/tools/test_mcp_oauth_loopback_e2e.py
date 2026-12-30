"""Real loopback OAuth 2.1 network acceptance for R-02 (hermes-ref-hardening).

Unlike the unit tests that mock the transport, these tests start a real
aiohttp HTTP server on 127.0.0.1 (ephemeral port) and let Intellect's real
``MCPOAuthManager`` -> ``intellectMCPOAuthProvider`` -> ``MCPOAuthManager``
storage stack drive the full OAuth 2.1 flow over the loopback interface:

* protected-resource metadata discovery (RFC 9728)
* authorization-server metadata discovery (RFC 8414)
* dynamic client registration (RFC 7591)
* authorization code + PKCE redirect (programmatic HTTP GET replaces only the
  human browser; the authorization server's 302 is delivered over real HTTP to
  the production callback listener -- ``tools.mcp_oauth._wait_for_callback``
  bound to the provider's own callback port, using the production
  ``_make_callback_handler`` -- and the SDK validates state + ``iss``)
* token exchange and refresh-token grant
* token/client/metadata persistence with ``intellect_resource`` URL binding
* URL change for the same server name must not reuse old credentials

No public network, real credentials, or real ``~/.intellect`` state is touched:
everything binds 127.0.0.1 and each test points INTELLECT_HOME at tmp_path.
The protected resource is a minimal 401/200 HTTP endpoint rather than a full
MCP JSON-RPC server; the MCP protocol itself is covered by separate suites.
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest


pytest.importorskip("aiohttp", reason="aiohttp is required for loopback OAuth tests")
pytest.importorskip("mcp.client.auth.oauth2", reason="MCP SDK 1.26.0+ required")

from tests.tools._loopback_oauth_harness import (  # noqa: E402
    _ensure_isolated_home,
    run_initial_flow,
    run_missing_iss_flow,
    run_refresh_flow,
    run_url_switch_flow,
)


@pytest.fixture
def loopback_home(tmp_path, monkeypatch):
    """Isolated INTELLECT_HOME for loopback token files."""
    home = tmp_path / "intellect-home"
    home.mkdir()
    monkeypatch.setenv("INTELLECT_HOME", str(home))
    return home


@pytest.mark.asyncio
async def test_real_loopback_initial_oauth_flow_and_storage_binding(loopback_home):
    summary = await run_initial_flow(loopback_home)
    protocol = summary["protocol"]

    assert protocol["prm_requests"], "metadata discovery did not hit loopback HTTP"
    assert protocol["asm_requests"], "AS metadata discovery did not hit loopback HTTP"
    assert protocol["dcr_requests"] == 1
    assert [t["grant_type"] for t in protocol["token_requests"]] == [
        "authorization_code"
    ]
    token_req = protocol["token_requests"][0]
    assert token_req["pkce_verified"] is True
    assert token_req["resource"] == summary["endpoints"]["resource_a"]

    # 401 challenge without stale credentials, then 200 with bearer token.
    resources = protocol["resource_requests"]
    assert resources[0] == {
        "path": "/mcp-a",
        "status": 401,
        "had_authorization": False,
    }
    assert resources[-1]["status"] == 200
    assert resources[-1]["had_authorization"] is True

    # The production callback handler/listener participated in the real HTTP
    # flow; only the human browser click was programmatic.
    callback = summary["callback"]
    assert callback["handler"] == "tools.mcp_oauth._wait_for_callback"
    assert callback["served_by"] == "production"
    assert callback["port"] == urlparse(callback["redirect_uri"]).port
    authz = protocol["authorize_requests"][0]
    assert authz["redirect_uri"] == callback["redirect_uri"]
    assert len(callback["deliveries"]) == 1
    delivery = callback["deliveries"][0]
    assert delivery["delivered_to_production_callback"] is True
    assert delivery["status"] == 200
    assert delivery["authorization_success_page"] is True
    assert delivery["port"] == callback["port"]
    assert {"code", "state", "iss"} <= set(delivery["query_keys"])
    assert delivery["iss"] == summary["endpoints"]["base_url"]

    assert summary["checks"] == {
        "prm_discovery": True,
        "as_metadata_discovery": True,
        "dynamic_client_registration": True,
        "authorize_redirect_with_pkce": True,
        "production_callback_listener_served": True,
        "callback_state_and_iss_validated": True,
        "token_exchange": True,
        "bearer_authorized_resource": True,
        "url_bound_token_client_meta": True,
        "cross_url_token_ignored_without_deleting": True,
    }
    assert summary["storage"]["token_resource"] == summary["endpoints"]["resource_a"]
    assert summary["storage"]["client_resource"] == summary["endpoints"]["resource_a"]
    assert summary["storage"]["meta_resource"] == summary["endpoints"]["resource_a"]


@pytest.mark.asyncio
async def test_real_loopback_refresh_grant_after_cold_restart(loopback_home):
    summary = await run_refresh_flow(loopback_home)
    grants = [t["grant_type"] for t in summary["protocol"]["token_requests"]]
    assert grants == ["authorization_code", "refresh_token"]
    refresh_req = summary["protocol"]["token_requests"][-1]
    assert refresh_req["refresh_token_in"] == "rt-1"
    assert refresh_req["access_token"] == "at-2"
    assert refresh_req["refresh_token"] == "rt-2"
    assert summary["refresh"]["reused_cached_client_and_metadata"] is True
    assert summary["refresh"]["no_rediscovery_or_reauth"] is True
    assert summary["checks"] == {
        "cold_load_expired_token": True,
        "production_callback_listener_served": True,
        "callback_state_and_iss_validated": True,
        "real_http_refresh_grant": True,
        "refresh_token_rotation_persisted": True,
        "intellect_resource_preserved": True,
        "no_re_registration_or_authorize": True,
    }
    assert summary["callback"]["handler"] == "tools.mcp_oauth._wait_for_callback"
    assert len(summary["callback"]["deliveries"]) == 1


@pytest.mark.asyncio
async def test_real_loopback_url_change_does_not_reuse_old_token(loopback_home):
    summary = await run_url_switch_flow(loopback_home)
    protocol = summary["protocol"]
    switch = summary["url_switch"]

    assert protocol["dcr_requests"] == 2
    assert [a["resource"] for a in protocol["authorize_requests"]] == [
        switch["old_url"],
        switch["new_url"],
    ]
    assert [t["resource"] for t in protocol["token_requests"]] == [
        switch["old_url"],
        switch["new_url"],
    ]
    resources = protocol["resource_requests"]
    assert resources == [
        {"path": "/mcp-a", "status": 401, "had_authorization": False},
        {"path": "/mcp-a", "status": 200, "had_authorization": True},
        {"path": "/mcp-b", "status": 401, "had_authorization": False},
        {"path": "/mcp-b", "status": 200, "had_authorization": True},
    ]
    assert switch["old_token_sent_to_new_url"] is False
    assert switch["full_reauth_for_new_url"] is True
    assert switch["old_access_token"] != switch["new_access_token"]
    assert switch["old_client_id"] != switch["new_client_id"]
    assert summary["checks"] == {
        "url_mismatch_ignored_old_token_client_meta": True,
        "old_files_preserved_before_new_auth": True,
        "no_old_bearer_to_new_resource": True,
        "production_callback_listener_served": True,
        "callback_state_and_iss_validated": True,
        "fresh_dcr_authorize_token_for_new_url": True,
        "storage_rebound_to_new_url": True,
    }
    callback = summary["callback"]
    assert callback["handler"] == "tools.mcp_oauth._wait_for_callback"
    assert callback["redirect_uri"] == protocol["authorize_requests"][-1][
        "redirect_uri"
    ]
    assert len(callback["deliveries"]) == 1
    assert callback["deliveries"][0]["iss"] == summary["endpoints"]["base_url"]


@pytest.mark.asyncio
async def test_real_loopback_missing_iss_rejected_by_sdk(loopback_home):
    """RFC 9207: production callback forwards iss; missing iss must fail.

    The loopback AS advertises authorization_response_iss_parameter_supported
    but omits iss from the redirect. The real production callback listener
    serves the redirect and the SDK must raise OAuthFlowError without doing a
    token exchange — proving the callback did not silently drop/forge iss.
    """
    summary = await run_missing_iss_flow(loopback_home)

    assert summary["error"]["type"] == "OAuthFlowError"
    assert "iss" in summary["error"]["message"].lower()
    callback = summary["callback"]
    assert callback["handler"] == "tools.mcp_oauth._wait_for_callback"
    assert len(callback["deliveries"]) == 1
    delivery = callback["deliveries"][0]
    assert delivery["delivered_to_production_callback"] is True
    assert delivery["status"] == 200
    assert "iss" not in delivery["query_keys"]
    assert summary["protocol"]["token_requests"] == []
    assert summary["checks"] == {
        "production_callback_listener_served": True,
        "missing_iss_rejected_by_sdk": True,
        "no_token_exchange_without_iss": True,
    }


def test_loopback_harness_refuses_non_isolated_home(tmp_path, monkeypatch):
    """Guardrail: the harness must never write into the real ~/.intellect."""
    real_home = tmp_path / "not-the-env-home"
    real_home.mkdir()
    monkeypatch.setenv("INTELLECT_HOME", str(tmp_path / "elsewhere"))
    with pytest.raises(AssertionError, match="refusing to run loopback acceptance"):
        _ensure_isolated_home(real_home)
