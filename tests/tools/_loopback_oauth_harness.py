"""Real loopback OAuth 2.1 acceptance harness for R-02 (hermes-ref-hardening).

This module starts a local aiohttp HTTP server on an ephemeral 127.0.0.1 port
that plays both the OAuth 2.1 authorization server and a protected resource
endpoint, then drives Intellect's real MCP OAuth stack
(``MCPOAuthManager`` -> ``intellectMCPOAuthProvider`` ->
``OAuthClientProvider`` + ``intellectTokenStorage``) over real loopback HTTP:

  * RFC 9728 protected-resource metadata discovery (``WWW-Authenticate`` +
    path-based well-known URL)
  * RFC 8414 authorization-server metadata discovery
  * RFC 7591 dynamic client registration
  * authorization-code + PKCE (S256) redirect; the browser UI is the only
    replaced step: ``ProgrammaticBrowser`` performs the real HTTP GET to
    ``/authorize`` and then delivers the real HTTP GET to the production
    loopback callback listener (``tools.mcp_oauth._wait_for_callback`` bound to
    the provider's own callback port, using ``_make_callback_handler``)
  * token exchange and refresh-token grant against a real HTTP token endpoint
  * token/client/metadata persistence with ``intellect_resource`` URL binding,
    plus cross-URL isolation (a token issued for ``/mcp-a`` must not be reused
    for ``/mcp-b``)

Nothing here reaches the public network or uses real credentials: everything
binds 127.0.0.1, tokens are synthetic ``at-N``/``rt-N`` strings, and callers
must point ``INTELLECT_HOME`` at a temporary directory (checked up front).

Coverage boundary: the OAuth transport/provider/storage layers used by the MCP
client are exercised end to end, but the protected resource is a minimal
HTTP endpoint (401 without a valid token, 200 with one) rather than a full MCP
JSON-RPC server. The MCP protocol itself is covered by the separate unit and
integration suites.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import io
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from aiohttp import web

from tools import mcp_compat
from tools.mcp_oauth import intellectTokenStorage


SERVER_NAME = "loopback-srv"
RESOURCE_A_PATH = "/mcp-a"
RESOURCE_B_PATH = "/mcp-b"
PROTOCOL_VERSION = "2025-06-18"
PROTOCOL_VERSION_HEADER = "mcp-protocol-version"
SCOPE = "mcp:tools"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _ensure_isolated_home(home: Path) -> Path:
    """Refuse to run unless INTELLECT_HOME points at the caller's temp dir."""
    home = Path(home).resolve()
    from intellect_constants import get_intellect_home

    actual = Path(get_intellect_home()).resolve()
    _check(
        actual == home,
        f"refusing to run loopback acceptance outside isolated home: "
        f"INTELLECT_HOME is {actual}, expected {home}",
    )
    return home


@contextmanager
def _headless_stdin():
    """Run with a non-TTY stdin so the production interactive paste fallback
    does not block on a terminal during automated acceptance."""
    old_stdin = sys.stdin
    sys.stdin = io.StringIO("")
    try:
        yield
    finally:
        sys.stdin = old_stdin


def _token_files(home: Path, name: str = SERVER_NAME) -> dict[str, Path]:
    base = Path(home) / "mcp-tokens"
    return {
        "tokens": base / f"{name}.json",
        "client": base / f"{name}.client.json",
        "meta": base / f"{name}.meta.json",
    }


@dataclass
class ProgrammaticBrowser:
    """Loopback replacement for the human browser UI only.

    The SDK builds the real authorization URL, calls this async redirect
    handler, and then awaits the provider's **production** callback handler
    (``tools.mcp_oauth._wait_for_callback``), which binds a real HTTP listener
    on the provider's callback port. This stand-in only replaces the human
    click/browser:

    1. It issues the real HTTP GET to the authorization server's
       ``/authorize`` endpoint (without auto-following) and captures the 302
       ``Location`` (the production callback URL with code/state/iss).
    2. It delivers that redirect by issuing the real HTTP GET to the
       production callback listener, retrying briefly until the listener is
       accepting connections (the SDK awaits ``_wait_for_callback`` right
       after this handler returns, and that call binds the listener).

    The callback handler itself is never replaced, and the callback response
    is parsed by the production ``_make_callback_handler``, not here.
    """

    httpx_mod: Any
    authorization_urls: list[str] = field(default_factory=list)
    callback_urls: list[str] = field(default_factory=list)
    callback_results: list[dict] = field(default_factory=list)
    callback_port: int | None = None
    callback_handler_name: str = ""
    redirect_uri: str = ""
    _pending_url: str | None = None
    _delivery_tasks: list[Any] = field(default_factory=list, repr=False)

    async def redirect_handler(self, authorization_url: str) -> None:
        self.authorization_urls.append(authorization_url)
        async with self.httpx_mod.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=10.0
        ) as client:
            resp = await client.get(authorization_url)
        if resp.status_code not in (302, 303, 307, 308):
            raise AssertionError(
                f"authorization endpoint did not redirect: "
                f"HTTP {resp.status_code} {resp.text[:200]}"
            )
        location = resp.headers.get("location")
        if not location:
            raise AssertionError("authorization redirect missing Location header")
        parsed = urlparse(location)
        if parsed.hostname not in ("127.0.0.1", "localhost"):
            raise AssertionError(f"callback redirect is not loopback: {location}")
        if parsed.path != "/callback":
            raise AssertionError(
                f"callback redirect path is not /callback: {parsed.path}"
            )
        query = parse_qs(parsed.query)
        if "code" not in query or "state" not in query:
            raise AssertionError(
                f"callback redirect missing code/state: keys={sorted(query)}"
            )
        self._pending_url = location
        self.callback_urls.append(location)
        # Deliver the redirect asynchronously: redirect_handler must return so
        # the SDK can call and bind the production callback listener.
        self._delivery_tasks.append(
            asyncio.create_task(self._deliver_callback(location))
        )

    async def _deliver_callback(self, callback_url: str) -> None:
        parsed = urlparse(callback_url)
        query = parse_qs(parsed.query)
        deadline = time.monotonic() + 10.0
        last_error: Exception | None = None
        async with self.httpx_mod.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=5.0
        ) as client:
            while time.monotonic() < deadline:
                try:
                    resp = await client.get(callback_url)
                except Exception as exc:  # listener not bound yet — retry
                    last_error = exc
                    await asyncio.sleep(0.02)
                    continue
                self.callback_results.append({
                    "url": f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
                    "port": parsed.port,
                    "status": resp.status_code,
                    "authorization_success_page": (
                        "Authorization Successful" in resp.text
                    ),
                    "query_keys": sorted(query),
                    "iss": query.get("iss", [None])[0],
                    "delivered_to_production_callback": True,
                })
                if resp.status_code != 200:
                    raise AssertionError(
                        f"callback delivery failed: HTTP {resp.status_code} "
                        f"{resp.text[:200]}"
                    )
                if "Authorization Successful" not in resp.text:
                    raise AssertionError(
                        "callback response was not the production success page: "
                        f"{resp.text[:200]}"
                    )
                return
        raise AssertionError(
            f"could not deliver callback to production listener {callback_url}: "
            f"{last_error!r}"
        )

    async def wait_deliveries(self) -> None:
        """Await every in-flight callback delivery (raises on failure)."""
        if self._delivery_tasks:
            await asyncio.gather(*self._delivery_tasks)


class LoopbackOAuthServer:
    """Local HTTP OAuth 2.1 AS + protected resource endpoint (real socket)."""

    def __init__(self, *, include_iss: bool = True) -> None:
        # RFC 9207 issuer parameter toggle (used by the negative regression
        # test: the AS advertises support but omits ``iss`` from the redirect).
        self.include_iss = include_iss
        self.app = web.Application()
        self.app.router.add_get(
            "/.well-known/oauth-protected-resource", self._handle_prm_root
        )
        self.app.router.add_get(
            "/.well-known/oauth-protected-resource/{path:.*}",
            self._handle_prm_path,
        )
        self.app.router.add_get(
            "/.well-known/oauth-authorization-server", self._handle_asm
        )
        self.app.router.add_post("/register", self._handle_register)
        self.app.router.add_get("/authorize", self._handle_authorize)
        self.app.router.add_post("/token", self._handle_token)
        self.app.router.add_get(RESOURCE_A_PATH, self._handle_resource_a)
        self.app.router.add_get(RESOURCE_B_PATH, self._handle_resource_b)

        self.records: dict[str, list] = {
            "prm": [],
            "asm": [],
            "register": [],
            "authorize": [],
            "token": [],
            "resource": [],
        }
        self.clients: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.access_tokens: dict[str, dict] = {}
        self.refresh_tokens: dict[str, dict] = {}

        self._client_counter = 0
        self._code_counter = 0
        self._access_counter = 0
        self._refresh_counter = 0

        self.port: int | None = None
        self.base_url: str = ""
        self._runner: web.AppRunner | None = None

    # -- lifecycle ---------------------------------------------------------

    async def __aenter__(self) -> "LoopbackOAuthServer":
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        host, port = self._runner.addresses[0]
        self.port = int(port)
        self.base_url = f"http://{host}:{self.port}"
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def resource_url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _resource_for_request(self, request: web.Request) -> str:
        return f"{self.base_url}{request.path}"

    def _www_authenticate(self, resource: str) -> str:
        prm_path = resource[len(self.base_url):]
        prm_url = f"{self.base_url}/.well-known/oauth-protected-resource{prm_path}"
        return (
            f'Bearer resource_metadata="{prm_url}", scope="{SCOPE}"'
        )

    # -- discovery ---------------------------------------------------------

    async def _handle_prm_root(self, request: web.Request) -> web.Response:
        resource = self.base_url
        self.records["prm"].append(
            {"path": request.path, "resource": resource}
        )
        return web.json_response({
            "resource": resource,
            "authorization_servers": [self.base_url],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
        })

    async def _handle_prm_path(self, request: web.Request) -> web.Response:
        suffix = request.match_info.get("path", "")
        resource = f"{self.base_url}/{suffix}" if suffix else self.base_url
        self.records["prm"].append(
            {"path": request.path, "resource": resource}
        )
        return web.json_response({
            "resource": resource,
            "authorization_servers": [self.base_url],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
        })

    async def _handle_asm(self, request: web.Request) -> web.Response:
        self.records["asm"].append({"path": request.path})
        return web.json_response({
            "issuer": self.base_url,
            "authorization_endpoint": f"{self.base_url}/authorize",
            "token_endpoint": f"{self.base_url}/token",
            "registration_endpoint": f"{self.base_url}/register",
            "scopes_supported": [SCOPE],
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        })

    # -- dynamic client registration (RFC 7591) ----------------------------

    async def _handle_register(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"error": "invalid_client_metadata"}, status=400
            )
        redirect_uris = body.get("redirect_uris") or []
        if not redirect_uris:
            return web.json_response(
                {"error": "invalid_redirect_uri"}, status=400
            )
        self._client_counter += 1
        client_id = f"loopback-client-{self._client_counter}"
        client = {
            "client_id": client_id,
            "client_id_issued_at": int(time.time()),
            "redirect_uris": list(redirect_uris),
            "grant_types": list(
                body.get("grant_types")
                or ["authorization_code", "refresh_token"]
            ),
            "response_types": list(body.get("response_types") or ["code"]),
            "token_endpoint_auth_method": body.get(
                "token_endpoint_auth_method"
            )
            or "none",
        }
        if body.get("client_name"):
            client["client_name"] = body["client_name"]
        if body.get("scope"):
            client["scope"] = body["scope"]
        self.clients[client_id] = client
        self.records["register"].append(
            {"client_id": client_id, "body": body}
        )
        return web.json_response(client, status=201)

    # -- authorization endpoint -------------------------------------------

    async def _handle_authorize(self, request: web.Request) -> web.Response:
        query = {k: request.query.get(k) for k in request.query}
        self.records["authorize"].append(query)

        client_id = query.get("client_id") or ""
        redirect_uri = query.get("redirect_uri") or ""
        state = query.get("state") or ""
        challenge = query.get("code_challenge") or ""
        client = self.clients.get(client_id)
        if query.get("response_type") != "code" or client is None:
            return web.Response(status=400, text="invalid client/response_type")
        if redirect_uri not in client["redirect_uris"]:
            return web.Response(status=400, text="invalid redirect_uri")
        if not state or query.get("code_challenge_method") != "S256" or not challenge:
            return web.Response(status=400, text="missing state/PKCE")

        self._code_counter += 1
        code = f"code-{self._code_counter}"
        self.codes[code] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "resource": query.get("resource"),
            "scope": query.get("scope"),
            "state": state,
            "used": False,
        }
        params = {"code": code, "state": state}
        if self.include_iss:
            params["iss"] = self.base_url
        if query.get("scope"):
            params["scope"] = query["scope"]
        location = f"{redirect_uri}?{urlencode(params)}"
        return web.Response(status=302, headers={"Location": location})

    # -- token endpoint ----------------------------------------------------

    def _issue_new_access_token(
        self, client_id: str, resource: str | None, scope: str | None
    ) -> str:
        self._access_counter += 1
        token = f"at-{self._access_counter}"
        self.access_tokens[token] = {
            "client_id": client_id,
            "resource": resource,
            "scope": scope,
            "expires_at": time.time() + 3600,
        }
        return token

    def _issue_new_refresh_token(
        self, client_id: str, resource: str | None, scope: str | None
    ) -> str:
        self._refresh_counter += 1
        token = f"rt-{self._refresh_counter}"
        self.refresh_tokens[token] = {
            "client_id": client_id,
            "resource": resource,
            "scope": scope,
            "revoked": False,
        }
        return token

    def _token_response(self, access: str, refresh: str, scope: str | None) -> web.Response:
        payload = {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": refresh,
        }
        if scope:
            payload["scope"] = scope
        return web.json_response(payload)

    async def _handle_token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        grant_type = form.get("grant_type")
        client_id = form.get("client_id") or ""
        record: dict[str, Any] = {
            "grant_type": grant_type,
            "client_id": client_id,
            "resource": form.get("resource"),
        }
        self.records["token"].append(record)

        if grant_type == "authorization_code":
            code = form.get("code") or ""
            record["code"] = code
            entry = self.codes.get(code)
            if not entry or entry["used"]:
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "unknown code"},
                    status=400,
                )
            if entry["client_id"] != client_id or entry["redirect_uri"] != form.get("redirect_uri"):
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "client/redirect mismatch"},
                    status=400,
                )
            verifier = form.get("code_verifier") or ""
            digest = hashlib.sha256(verifier.encode("ascii")).digest()
            computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if computed != entry["code_challenge"]:
                record["pkce_verified"] = False
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "PKCE mismatch"},
                    status=400,
                )
            record["pkce_verified"] = True
            resource = form.get("resource") or entry["resource"]
            if entry["resource"] and resource != entry["resource"]:
                return web.json_response(
                    {"error": "invalid_target", "error_description": "resource mismatch"},
                    status=400,
                )
            entry["used"] = True
            access = self._issue_new_access_token(
                client_id, resource, entry["scope"]
            )
            refresh = self._issue_new_refresh_token(
                client_id, resource, entry["scope"]
            )
            record["access_token"] = access
            record["refresh_token"] = refresh
            return self._token_response(access, refresh, entry["scope"])

        if grant_type == "refresh_token":
            refresh_in = form.get("refresh_token") or ""
            record["refresh_token_in"] = refresh_in
            entry = self.refresh_tokens.get(refresh_in)
            if not entry or entry.get("revoked") or entry["client_id"] != client_id:
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "invalid refresh token"},
                    status=400,
                )
            resource = form.get("resource") or entry["resource"]
            if entry["resource"] and resource != entry["resource"]:
                return web.json_response(
                    {"error": "invalid_target", "error_description": "resource mismatch"},
                    status=400,
                )
            entry["revoked"] = True
            access = self._issue_new_access_token(
                client_id, resource, entry["scope"]
            )
            refresh = self._issue_new_refresh_token(
                client_id, resource, entry["scope"]
            )
            record["access_token"] = access
            record["refresh_token"] = refresh
            return self._token_response(access, refresh, entry["scope"])

        return web.json_response(
            {"error": "unsupported_grant_type"}, status=400
        )

    # -- protected resource ------------------------------------------------

    async def _handle_resource(
        self, request: web.Request, resource_path: str
    ) -> web.Response:
        resource = self.resource_url(resource_path)
        auth_header = request.headers.get("Authorization")
        token = None
        if auth_header and auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        entry = self.access_tokens.get(token) if token else None
        valid = (
            entry is not None
            and entry["resource"] == resource
            and entry["expires_at"] > time.time()
        )
        self.records["resource"].append({
            "path": request.path,
            "authorization": auth_header,
            "status": 200 if valid else 401,
        })
        if not valid:
            return web.Response(
                status=401,
                headers={"WWW-Authenticate": self._www_authenticate(resource)},
                text="unauthorized",
            )
        return web.json_response({
            "ok": True,
            "resource": resource_path,
            "token": token,
        })

    async def _handle_resource_a(self, request: web.Request) -> web.Response:
        return await self._handle_resource(request, RESOURCE_A_PATH)

    async def _handle_resource_b(self, request: web.Request) -> web.Response:
        return await self._handle_resource(request, RESOURCE_B_PATH)

    def protocol_summary(self) -> dict:
        return {
            "prm_requests": [r["path"] for r in self.records["prm"]],
            "asm_requests": [r["path"] for r in self.records["asm"]],
            "dcr_requests": len(self.records["register"]),
            "authorize_requests": [
                {
                    "resource": r.get("resource"),
                    "client_id": r.get("client_id"),
                    "redirect_uri": r.get("redirect_uri"),
                    "code_challenge_method": r.get("code_challenge_method"),
                    "scope": r.get("scope"),
                }
                for r in self.records["authorize"]
            ],
            "token_requests": [
                {
                    "grant_type": r.get("grant_type"),
                    "resource": r.get("resource"),
                    "pkce_verified": r.get("pkce_verified"),
                    "refresh_token_in": r.get("refresh_token_in"),
                    "access_token": r.get("access_token"),
                    "refresh_token": r.get("refresh_token"),
                }
                for r in self.records["token"]
            ],
            "resource_requests": [
                {
                    "path": r["path"],
                    "status": r["status"],
                    "had_authorization": r["authorization"] is not None,
                }
                for r in self.records["resource"]
            ],
        }


# ---------------------------------------------------------------------------
# Client-side helpers
# ---------------------------------------------------------------------------


def _http_module():
    return mcp_compat.http_lib()


async def _new_provider(
    server: LoopbackOAuthServer,
    server_url: str,
    *,
    name: str = SERVER_NAME,
):
    """Build a real managed OAuth provider and attach only the programmatic browser.

    The provider's callback handler remains the production
    ``tools.mcp_oauth._wait_for_callback`` partial bound to its own callback
    port; it is asserted here and never overwritten.
    """
    from tools import mcp_oauth as mcp_oauth_mod
    from tools.mcp_oauth_manager import get_manager

    provider = get_manager().get_or_build_provider(
        name, server_url, {"redirect_port": 0}
    )
    _check(provider is not None, "MCP OAuth provider could not be built")

    redirect_uri = str(provider.context.client_metadata.redirect_uris[0])
    parsed_redirect = urlparse(redirect_uri)
    _check(
        parsed_redirect.hostname == "127.0.0.1",
        f"redirect_uri is not loopback: {redirect_uri}",
    )
    _check(
        parsed_redirect.path == "/callback",
        f"redirect_uri path is not /callback: {redirect_uri}",
    )
    callback_port = parsed_redirect.port
    _check(
        isinstance(callback_port, int) and callback_port > 0,
        f"redirect_uri has no valid callback port: {redirect_uri}",
    )
    _check(
        callback_port != server.port,
        "production callback port must differ from the mock AS port",
    )

    callback_handler = provider.context.callback_handler
    _check(
        isinstance(callback_handler, functools.partial)
        and callback_handler.func is mcp_oauth_mod._wait_for_callback,
        "callback_handler must be the production _wait_for_callback partial",
    )
    _check(
        callback_handler.keywords.get("callback_port") == callback_port,
        f"callback handler is bound to {callback_handler.keywords.get('callback_port')}, "
        f"not redirect_uri port {callback_port}",
    )
    redirect_handler = provider.context.redirect_handler
    _check(
        isinstance(redirect_handler, functools.partial)
        and redirect_handler.func is mcp_oauth_mod._redirect_handler
        and redirect_handler.keywords.get("callback_port") == callback_port,
        "redirect_handler must be bound to the provider's callback port",
    )

    browser = ProgrammaticBrowser(
        _http_module(),
        callback_port=callback_port,
        callback_handler_name="tools.mcp_oauth._wait_for_callback",
        redirect_uri=redirect_uri,
    )
    # Only the human browser step is replaced; callback_handler stays the
    # production _wait_for_callback bound to this provider's callback port.
    provider.context.redirect_handler = browser.redirect_handler
    return provider, browser


def _callback_evidence(browser: ProgrammaticBrowser) -> dict:
    return {
        "handler": browser.callback_handler_name,
        "served_by": "production",
        "port": browser.callback_port,
        "redirect_uri": browser.redirect_uri,
        "deliveries": list(browser.callback_results),
    }


async def _fetch_resource(provider, url: str):
    async with _http_module().AsyncClient(
        auth=provider, trust_env=False, timeout=15.0
    ) as client:
        return await client.get(
            url, headers={PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION}
        )


def _assert_storage_binding(home: Path, url: str) -> dict:
    files = _token_files(home)
    for kind, path in files.items():
        _check(path.exists(), f"{kind} file missing at {path}")
    tokens = _read_json(files["tokens"])
    client = _read_json(files["client"])
    meta = _read_json(files["meta"])

    _check(
        tokens.get("intellect_resource") == url,
        f"token file not bound to {url}: {tokens.get('intellect_resource')!r}",
    )
    _check(
        client.get("intellect_resource") == url,
        f"client file not bound to {url}: {client.get('intellect_resource')!r}",
    )
    _check(
        meta.get("intellect_resource") == url,
        f"meta file not bound to {url}: {meta.get('intellect_resource')!r}",
    )
    _check(
        str(tokens.get("access_token", "")).startswith("at-"),
        f"unexpected access token: {tokens.get('access_token')!r}",
    )
    _check(
        str(tokens.get("refresh_token", "")).startswith("rt-"),
        f"unexpected refresh token: {tokens.get('refresh_token')!r}",
    )
    _check(
        isinstance(tokens.get("expires_at"), (int, float))
        and tokens["expires_at"] > time.time(),
        "token file missing a future absolute expires_at",
    )
    _check(
        str(client.get("client_id", "")).startswith("loopback-client-"),
        f"client file missing DCR client_id: {client.get('client_id')!r}",
    )
    return {"tokens": tokens, "client": client, "meta": meta}


def _assert_oauth_tokens_present(url_a: str, url_b: str) -> None:
    from intellect_cli.mcp_config import _oauth_tokens_present

    _check(
        _oauth_tokens_present(SERVER_NAME, url_a) is True,
        f"_oauth_tokens_present should accept token for {url_a}",
    )
    _check(
        _oauth_tokens_present(SERVER_NAME, url_b) is False,
        f"_oauth_tokens_present must not accept token for {url_b}",
    )


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


async def run_initial_flow(home: Path) -> dict:
    """Full metadata → DCR → authorize → production callback → token → resource."""
    from tools.mcp_oauth_manager import reset_manager_for_tests

    home = _ensure_isolated_home(home)
    reset_manager_for_tests()
    try:
        async with LoopbackOAuthServer() as server:
            url_a = server.resource_url(RESOURCE_A_PATH)
            url_b = server.resource_url(RESOURCE_B_PATH)
            provider, browser = await _new_provider(server, url_a)

            resp = await _fetch_resource(provider, url_a)
            await browser.wait_deliveries()
            _check(
                resp.status_code == 200,
                f"resource request failed: HTTP {resp.status_code} {resp.text[:200]}",
            )
            _check(resp.json()["resource"] == RESOURCE_A_PATH, "wrong resource echoed")

            # --- protocol evidence: every leg hit the real HTTP server ------
            _check(len(server.records["prm"]) >= 1, "PRM discovery not requested")
            _check(
                server.records["prm"][0]["resource"] == url_a,
                f"PRM resource mismatch: {server.records['prm'][0]}",
            )
            _check(len(server.records["asm"]) == 1, "AS metadata discovery not requested")
            _check(len(server.records["register"]) == 1, "DCR not performed")
            _check(len(server.records["authorize"]) == 1, "authorize endpoint not hit")

            authz = server.records["authorize"][0]
            _check(authz.get("resource") == url_a, f"authorize resource mismatch: {authz}")
            _check(authz.get("code_challenge_method") == "S256", "PKCE S256 not requested")
            _check(bool(authz.get("code_challenge")), "missing PKCE challenge")
            _check(
                authz.get("client_id", "").startswith("loopback-client-"),
                "authorize did not use DCR client",
            )
            # The redirect_uri must target the *production* callback listener
            # (not the mock AS), and the browser must deliver the real 302
            # redirect to that listener.
            _check(
                authz.get("redirect_uri") == browser.redirect_uri,
                f"redirect_uri does not match production callback: "
                f"{authz.get('redirect_uri')} != {browser.redirect_uri}",
            )
            _check(
                browser.callback_port != server.port,
                "callback port must not be the mock AS port",
            )
            _check(
                len(browser.callback_urls) == 1,
                "programmatic browser did not capture the authorize redirect",
            )
            cb_parsed = urlparse(browser.callback_urls[0])
            cb_query = parse_qs(cb_parsed.query)
            _check(
                cb_parsed.port == browser.callback_port
                and cb_parsed.path == "/callback",
                f"callback redirect did not target production listener: "
                f"{browser.callback_urls[0]}",
            )
            _check(
                "code" in cb_query and "state" in cb_query,
                "callback redirect missing code/state",
            )
            _check(
                cb_query.get("iss", [None])[0] == server.base_url,
                "callback redirect missing/mismatched iss",
            )
            _check(
                len(browser.callback_results) == 1,
                "production callback listener did not receive the real GET",
            )
            delivery = browser.callback_results[0]
            _check(
                delivery["delivered_to_production_callback"] is True
                and delivery["status"] == 200
                and delivery["authorization_success_page"] is True,
                f"unexpected production callback response: {delivery}",
            )
            _check(
                "iss" in delivery["query_keys"]
                and delivery["iss"] == server.base_url,
                f"production callback evidence missing iss: {delivery}",
            )

            token_reqs = server.records["token"]
            _check(
                [r["grant_type"] for r in token_reqs] == ["authorization_code"],
                f"unexpected token grants: {[r['grant_type'] for r in token_reqs]}",
            )
            _check(token_reqs[0].get("pkce_verified") is True, "PKCE verifier rejected")
            _check(
                token_reqs[0].get("resource") == url_a,
                f"token resource mismatch: {token_reqs[0]}",
            )

            resource_reqs = server.records["resource"]
            _check(len(resource_reqs) >= 2, "expected a 401 challenge then authorized retry")
            _check(resource_reqs[0]["status"] == 401, "first resource request must be 401")
            _check(
                resource_reqs[0]["authorization"] is None,
                "first resource request must not carry stale bearer token",
            )
            _check(resource_reqs[-1]["status"] == 200, "authorized retry did not succeed")

            # --- persisted state + URL binding --------------------------------
            stored = _assert_storage_binding(home, url_a)
            _check(
                stored["tokens"]["access_token"]
                == token_reqs[0]["access_token"],
                "token file access_token does not match token endpoint response",
            )
            _check(
                stored["meta"]["token_endpoint"] == f"{server.base_url}/token",
                "bound metadata missing token_endpoint",
            )
            _check(
                stored["client"]["client_id"] == authz["client_id"],
                "stored client_id does not match DCR/authorize client",
            )
            _assert_oauth_tokens_present(url_a, url_b)

            # Storage-level mismatch check: URL B must ignore URL A's token
            # without deleting it.
            token_before = _token_files(home)["tokens"].read_text(encoding="utf-8")
            storage_b = intellectTokenStorage(SERVER_NAME, server_url=url_b)
            _check(storage_b.has_cached_tokens() is False, "URL B counted URL A token")
            _check(
                await storage_b.get_tokens() is None,
                "URL B loaded URL A token",
            )
            _check(
                await storage_b.get_client_info() is None,
                "URL B loaded URL A client registration",
            )
            _check(
                storage_b.load_oauth_metadata() is None,
                "URL B loaded URL A OAuth metadata",
            )
            _check(
                _token_files(home)["tokens"].read_text(encoding="utf-8")
                == token_before,
                "mismatched URL read modified the token file",
            )

            return {
                "scenario": "initial_flow",
                "endpoints": {
                    "base_url": server.base_url,
                    "resource_a": url_a,
                    "resource_b": url_b,
                    "callback": browser.redirect_uri,
                },
                "protocol": server.protocol_summary(),
                "callback": _callback_evidence(browser),
                "storage": {
                    "token_resource": stored["tokens"]["intellect_resource"],
                    "client_resource": stored["client"]["intellect_resource"],
                    "meta_resource": stored["meta"]["intellect_resource"],
                    "access_token": stored["tokens"]["access_token"],
                    "refresh_token": stored["tokens"]["refresh_token"],
                    "client_id": stored["client"]["client_id"],
                },
                "checks": {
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
                },
            }
    finally:
        reset_manager_for_tests()


async def run_refresh_flow(home: Path) -> dict:
    """Cold-start refresh-token grant after the persisted token expires."""
    from tools.mcp_oauth_manager import reset_manager_for_tests

    home = _ensure_isolated_home(home)
    reset_manager_for_tests()
    try:
        async with LoopbackOAuthServer() as server:
            url_a = server.resource_url(RESOURCE_A_PATH)
            provider, browser = await _new_provider(server, url_a)
            resp = await _fetch_resource(provider, url_a)
            await browser.wait_deliveries()
            _check(resp.status_code == 200, f"initial flow failed: {resp.status_code}")

            files = _token_files(home)
            first_data = _read_json(files["tokens"])
            first_access = first_data["access_token"]
            first_refresh = first_data["refresh_token"]
            counts_after_initial = {
                key: len(server.records[key])
                for key in ("prm", "asm", "register", "authorize")
            }
            resource_count_initial = len(server.records["resource"])

            # Simulate wall-clock expiry while the process was down. The
            # provider cold-loads the stored (expired) token next.
            first_data["expires_at"] = time.time() - 60
            files["tokens"].write_text(
                json.dumps(first_data), encoding="utf-8"
            )

            # Simulated process restart: fresh manager/provider reading disk.
            reset_manager_for_tests()
            provider2, browser2 = await _new_provider(server, url_a)
            resp2 = await _fetch_resource(provider2, url_a)
            await browser2.wait_deliveries()
            _check(
                resp2.status_code == 200,
                f"refresh-backed request failed: HTTP {resp2.status_code}",
            )
            _check(
                browser2.callback_urls == [] and browser2.callback_results == [],
                "refresh flow unexpectedly ran a browser authorization/callback",
            )

            refresh_reqs = [
                r for r in server.records["token"]
                if r["grant_type"] == "refresh_token"
            ]
            _check(
                len(refresh_reqs) == 1,
                f"expected exactly one refresh_token grant, got {len(refresh_reqs)}",
            )
            refresh_req = refresh_reqs[0]
            _check(
                refresh_req.get("refresh_token_in") == first_refresh,
                "refresh grant did not present the stored refresh token",
            )
            new_access = refresh_req["access_token"]
            new_refresh = refresh_req["refresh_token"]
            _check(new_access != first_access, "refresh did not rotate access token")
            _check(new_refresh != first_refresh, "refresh did not rotate refresh token")

            # Cold refresh should reuse persisted metadata/client info and not
            # re-run discovery or registration.
            counts_after_refresh = {
                key: len(server.records[key])
                for key in ("prm", "asm", "register", "authorize")
            }
            _check(
                counts_after_refresh == counts_after_initial,
                f"refresh unexpectedly re-ran discovery/authorization: "
                f"{counts_after_initial} -> {counts_after_refresh}",
            )

            # The refresh path sends the refreshed token directly (no 401).
            new_resource_reqs = server.records["resource"][resource_count_initial:]
            _check(
                len(new_resource_reqs) == 1
                and new_resource_reqs[0]["status"] == 200,
                f"expected one authorized resource request after refresh: "
                f"{new_resource_reqs}",
            )
            _check(
                new_resource_reqs[0]["authorization"] == f"Bearer {new_access}",
                "resource request did not use refreshed access token",
            )

            updated = _read_json(files["tokens"])
            _check(updated["access_token"] == new_access, "token file not refreshed")
            _check(updated["refresh_token"] == new_refresh, "refresh token not rotated on disk")
            _check(
                updated["intellect_resource"] == url_a,
                "refresh lost intellect_resource binding",
            )
            _check(
                updated["expires_at"] > time.time(),
                "refreshed token file missing future expires_at",
            )
            _assert_storage_binding(home, url_a)
            _assert_oauth_tokens_present(url_a, server.resource_url(RESOURCE_B_PATH))

            return {
                "scenario": "refresh_flow",
                "endpoints": {
                    "base_url": server.base_url,
                    "resource_a": url_a,
                    "callback": browser.redirect_uri,
                },
                "protocol": server.protocol_summary(),
                "callback": _callback_evidence(browser),
                "refresh": {
                    "refresh_token_in": first_refresh,
                    "new_access_token": new_access,
                    "new_refresh_token": new_refresh,
                    "reused_cached_client_and_metadata": True,
                    "no_rediscovery_or_reauth": True,
                },
                "checks": {
                    "cold_load_expired_token": True,
                    "production_callback_listener_served": True,
                    "callback_state_and_iss_validated": True,
                    "real_http_refresh_grant": True,
                    "refresh_token_rotation_persisted": True,
                    "intellect_resource_preserved": True,
                    "no_re_registration_or_authorize": True,
                },
            }
    finally:
        reset_manager_for_tests()


async def run_url_switch_flow(home: Path) -> dict:
    """Pointing the same server name at a new URL must not reuse old tokens."""
    from tools.mcp_oauth_manager import reset_manager_for_tests

    home = _ensure_isolated_home(home)
    reset_manager_for_tests()
    try:
        async with LoopbackOAuthServer() as server:
            url_a = server.resource_url(RESOURCE_A_PATH)
            url_b = server.resource_url(RESOURCE_B_PATH)

            provider_a, browser_a = await _new_provider(server, url_a)
            resp_a = await _fetch_resource(provider_a, url_a)
            await browser_a.wait_deliveries()
            _check(resp_a.status_code == 200, "initial flow for URL A failed")
            _check(
                len(browser_a.callback_results) == 1,
                "URL A production callback was not served",
            )
            old_data = _read_json(_token_files(home)["tokens"])
            old_access = old_data["access_token"]
            old_client_id = _read_json(_token_files(home)["client"])["client_id"]

            # Storage checks against URL B before any new network request.
            token_before = _token_files(home)["tokens"].read_text(encoding="utf-8")
            client_before = _token_files(home)["client"].read_text(encoding="utf-8")
            meta_before = _token_files(home)["meta"].read_text(encoding="utf-8")
            storage_b = intellectTokenStorage(SERVER_NAME, server_url=url_b)
            _check(storage_b.has_cached_tokens() is False, "URL B counts URL A token")
            _check(await storage_b.get_tokens() is None, "URL B reused URL A token")
            _check(
                await storage_b.get_client_info() is None,
                "URL B reused URL A client registration",
            )
            _check(
                storage_b.load_oauth_metadata() is None,
                "URL B reused URL A metadata",
            )
            _check(
                _token_files(home)["tokens"].read_text(encoding="utf-8")
                == token_before,
                "URL-mismatch read modified token file",
            )
            _check(
                _token_files(home)["client"].read_text(encoding="utf-8")
                == client_before,
                "URL-mismatch read modified client file",
            )
            _check(
                _token_files(home)["meta"].read_text(encoding="utf-8")
                == meta_before,
                "URL-mismatch read modified metadata file",
            )
            _assert_oauth_tokens_present(url_a, url_b)

            counts_before_switch = {
                key: len(server.records[key])
                for key in ("prm", "asm", "register", "authorize", "token")
            }
            resource_count_before = len(server.records["resource"])

            # Same server name, new URL, simulated fresh process.
            reset_manager_for_tests()
            provider_b, browser_b = await _new_provider(server, url_b)
            resp_b = await _fetch_resource(provider_b, url_b)
            await browser_b.wait_deliveries()
            _check(
                resp_b.status_code == 200,
                f"URL B request failed: HTTP {resp_b.status_code} {resp_b.text[:200]}",
            )
            _check(
                len(browser_b.callback_results) == 1,
                "URL B production callback was not served",
            )

            new_resource_reqs = server.records["resource"][resource_count_before:]
            _check(len(new_resource_reqs) >= 2, "URL B did not run challenge + retry")
            _check(
                new_resource_reqs[0]["path"] == RESOURCE_B_PATH
                and new_resource_reqs[0]["status"] == 401,
                f"first URL B resource request unexpected: {new_resource_reqs[0]}",
            )
            _check(
                new_resource_reqs[0]["authorization"] is None,
                "old URL A bearer token was sent to URL B",
            )
            _check(
                new_resource_reqs[-1]["status"] == 200,
                "retry with URL B token did not succeed",
            )

            # URL B must have gone through a fresh discovery/DCR/authorize/token.
            for key in ("prm", "asm", "register", "authorize", "token"):
                _check(
                    len(server.records[key]) == counts_before_switch[key] + 1,
                    f"expected one new {key} exchange for URL B, "
                    f"before={counts_before_switch[key]}, "
                    f"after={len(server.records[key])}",
                )
            _check(
                server.records["authorize"][-1].get("resource") == url_b,
                "URL B authorize request not bound to URL B",
            )
            _check(
                server.records["token"][-1].get("resource") == url_b,
                "URL B token request not bound to URL B",
            )

            stored = _assert_storage_binding(home, url_b)
            new_access = stored["tokens"]["access_token"]
            _check(new_access != old_access, "URL B reused the URL A access token")
            _check(
                stored["client"]["client_id"] != old_client_id,
                "URL B reused the URL A client registration",
            )
            _check(
                new_resource_reqs[-1]["authorization"] == f"Bearer {new_access}",
                "URL B resource request did not use URL B token",
            )
            _assert_oauth_tokens_present(url_b, url_a)

            return {
                "scenario": "url_switch_flow",
                "endpoints": {
                    "base_url": server.base_url,
                    "resource_a": url_a,
                    "resource_b": url_b,
                    "callback": browser_b.redirect_uri,
                },
                "protocol": server.protocol_summary(),
                "callback": _callback_evidence(browser_b),
                "url_switch": {
                    "old_url": url_a,
                    "old_access_token": old_access,
                    "old_client_id": old_client_id,
                    "new_url": url_b,
                    "new_access_token": new_access,
                    "new_client_id": stored["client"]["client_id"],
                    "old_token_sent_to_new_url": False,
                    "full_reauth_for_new_url": True,
                },
                "checks": {
                    "url_mismatch_ignored_old_token_client_meta": True,
                    "old_files_preserved_before_new_auth": True,
                    "no_old_bearer_to_new_resource": True,
                    "production_callback_listener_served": True,
                    "callback_state_and_iss_validated": True,
                    "fresh_dcr_authorize_token_for_new_url": True,
                    "storage_rebound_to_new_url": True,
                },
            }
    finally:
        reset_manager_for_tests()


async def run_missing_iss_flow(home: Path) -> dict:
    """Negative RFC 9207 test: AS advertises iss support but omits ``iss``.

    The production callback handler delivers the real redirect to the
    production listener; the SDK must reject the missing issuer instead of
    silently completing the flow (this is the P1-2 regression: before ``iss``
    parsing was added, the callback dropped ``iss`` and the SDK could not
    validate it).
    """
    from tools.mcp_oauth_manager import reset_manager_for_tests

    home = _ensure_isolated_home(home)
    reset_manager_for_tests()
    try:
        async with LoopbackOAuthServer(include_iss=False) as server:
            url_a = server.resource_url(RESOURCE_A_PATH)
            provider, browser = await _new_provider(server, url_a)

            error_type = ""
            error_message = ""
            try:
                await _fetch_resource(provider, url_a)
            except BaseException as exc:  # unwrap anyio/ExceptionGroup wrappers
                while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
                    exc = exc.exceptions[0]
                error_type = type(exc).__name__
                error_message = str(exc)
            await browser.wait_deliveries()

            _check(
                error_type == "OAuthFlowError",
                f"expected OAuthFlowError for missing iss, got "
                f"{error_type}: {error_message}",
            )
            _check(
                "iss" in error_message.lower(),
                f"OAuthFlowError did not mention iss: {error_message}",
            )
            _check(
                len(browser.callback_results) == 1
                and browser.callback_results[0]["delivered_to_production_callback"]
                and browser.callback_results[0]["status"] == 200,
                f"production callback did not serve the missing-iss redirect: "
                f"{browser.callback_results}",
            )
            _check(
                "iss" not in browser.callback_results[0]["query_keys"],
                "test server unexpectedly included iss",
            )
            _check(
                server.records["token"] == [],
                "token exchange must not run when iss validation fails",
            )
            return {
                "scenario": "missing_iss_flow",
                "endpoints": {
                    "base_url": server.base_url,
                    "resource_a": url_a,
                    "callback": browser.redirect_uri,
                },
                "protocol": server.protocol_summary(),
                "callback": _callback_evidence(browser),
                "error": {
                    "type": error_type,
                    "message": error_message,
                },
                "checks": {
                    "production_callback_listener_served": True,
                    "missing_iss_rejected_by_sdk": True,
                    "no_token_exchange_without_iss": True,
                },
            }
    finally:
        reset_manager_for_tests()


async def run_all_flows(home: Path) -> dict:
    """Run every loopback scenario sequentially against isolated homes."""
    base = Path(home)
    results = {}
    # Automated acceptance runs headless: disable the interactive TTY paste
    # fallback so it cannot block on a real terminal. Production still runs the
    # real HTTP callback path (the paste path is covered by unit tests).
    with _headless_stdin():
        for name, coro in (
            ("initial_flow", run_initial_flow),
            ("refresh_flow", run_refresh_flow),
            ("url_switch_flow", run_url_switch_flow),
        ):
            scenario_home = base / name
            scenario_home.mkdir(parents=True, exist_ok=True)
            old = os.environ.get("INTELLECT_HOME")
            os.environ["INTELLECT_HOME"] = str(scenario_home)
            try:
                results[name] = await coro(scenario_home)
            finally:
                if old is None:
                    os.environ.pop("INTELLECT_HOME", None)
                else:
                    os.environ["INTELLECT_HOME"] = old
    results["environment"] = {
        "mcp_sdk": "installed",
        "http_client": "httpx2" if mcp_compat.is_v2() else "httpx",
        "loopback_only": True,
        "external_network": False,
        "browser_ui_replaced": True,
        "callback_handler": "production (_wait_for_callback + _make_callback_handler)",
        "paste_fallback_exercised": False,
    }
    return results


__all__ = [
    "LoopbackOAuthServer",
    "ProgrammaticBrowser",
    "run_initial_flow",
    "run_refresh_flow",
    "run_url_switch_flow",
    "run_missing_iss_flow",
    "run_all_flows",
]
