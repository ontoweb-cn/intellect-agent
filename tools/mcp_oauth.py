#!/usr/bin/env python3
"""
MCP OAuth 2.1 Client Support

Implements the browser-based OAuth 2.1 authorization code flow with PKCE
for MCP servers that require OAuth authentication instead of static bearer
tokens.

Uses the MCP Python SDK's ``OAuthClientProvider`` (an ``httpx.Auth`` subclass)
which handles discovery, dynamic client registration, PKCE, token exchange,
refresh, and step-up authorization automatically.

This module provides the glue:
    - ``intellectTokenStorage``: persists tokens/client-info to disk so they
      survive across process restarts.
    - Callback server: ephemeral localhost HTTP server to capture the OAuth
      redirect with the authorization code.
    - ``build_oauth_auth()``: entry point called by ``mcp_tool.py`` that wires
      everything together and returns the ``httpx.Auth`` object.

Configuration in config.yaml::

    mcp_servers:
      my_server:
        url: "https://mcp.example.com/mcp"
        auth: oauth
        oauth:                                  # all fields optional
          client_id: "pre-registered-id"        # skip dynamic registration
          client_secret: "secret"               # confidential clients only
          scope: "read write"                   # default: server-provided
          redirect_port: 0                      # 0 = auto-pick free port
          client_name: "My Custom Client"       # default: "Intellect Agent"
"""

import asyncio
import functools
import html
import json
import logging
import os
import re
import secrets
import socket
import stat
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit
from intellect_constants import secure_parent_dir

from tools import mcp_compat

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lazy imports -- MCP SDK with OAuth support is optional
# ---------------------------------------------------------------------------

_OAUTH_AVAILABLE=False
try:
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import (
        OAuthClientInformationFull,
        OAuthClientMetadata,
        OAuthMetadata,
        OAuthToken,
    )

    _OAUTH_AVAILABLE=True
except ImportError:
    logger.debug("MCP OAuth types not available -- OAuth MCP auth disabled")

try:
    from pydantic import AnyUrl
except ImportError:
    AnyUrl = None  # type: ignore[assignment, misc]


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class OAuthNonInteractiveError(RuntimeError):
    """Raised when OAuth requires browser interaction in a non-interactive env."""


class OAuthCallbackBindError(OAuthNonInteractiveError):
    """Raised when the local OAuth callback listener cannot bind its port.

    Subclasses :class:`OAuthNonInteractiveError` so callers that classify
    OAuth failures keep treating it as an auth-flow failure, while the
    distinct type/message lets callers and tests tell a port-bind problem
    apart from a genuine callback timeout.
    """


# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

# Legacy module-level port from the most recent provider build.  Kept for
# backward compatibility and direct-call tests only: each provider now binds
# its own callback port through its redirect/callback handler partials (see
# ``_bind_provider_handlers``), so building a second provider no longer
# overwrites the first provider's callback port (issue #5344 / review P2-9).
_oauth_port: int | None = None


# Skip tokens accepted at the paste prompt — exit OAuth without auth.
_SKIP_TOKENS = frozenset({"skip", "cancel", "s", "n", "no", "q", "quit"})

# Sentinel value written to result["error"] when the user skipped via stdin.
# _wait_for_callback maps this to OAuthNonInteractiveError ("user_skipped")
# so the MCP setup path treats it as a non-fatal "continue without this
# server" rather than a hard failure.
_USER_SKIPPED_SENTINEL = "__intellect_user_skipped__"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_token_dir() -> Path:
    """Return the directory for MCP OAuth token files.

    Uses INTELLECT_HOME so each profile gets its own OAuth tokens.
    Layout: ``INTELLECT_HOME/mcp-tokens/``
    """
    try:
        from intellect_constants import get_intellect_home
        base = Path(get_intellect_home())
    except ImportError:
        base = Path(os.environ.get("INTELLECT_HOME", str(Path.home() / ".intellect")))
    return base / "mcp-tokens"


def _safe_filename(name: str) -> str:
    """Sanitize a server name for use as a filename (no path separators).

    Note: distinct server names may collide after sanitization (e.g. ``a.b``
    and ``a_b``).  Credential deletion paths therefore check for configured
    name collisions before removing files (see ``remove_oauth_tokens``).
    """
    return re.sub(r"[^\w\-]", "_", name).strip("_")[:128] or "default"


# Key embedded in the tokens JSON recording which MCP server URL the token
# was issued for. Changing it invalidates every existing binding.
_RESOURCE_FIELD = "intellect_resource"


def _normalize_server_url(server_url: str | None) -> str | None:
    """Normalize a server URL for token binding.

    Cosmetic differences in spelling must not break the binding: scheme and
    host case, default ports (``:443`` for https, ``:80`` for http), trailing
    slashes, and URL fragments are normalized away. Path and query are kept
    because distinct MCP endpoints on the same host are distinct OAuth
    resources (e.g. Notion's ``https://mcp.notion.com/mcp`` — see #16015).
    Trailing slashes are deliberately treated as cosmetic (``/mcp`` and
    ``/mcp/`` normalize to the same binding); query strings, including their
    exact spelling, take part in the binding.

    Returns ``None`` for ``None``/blank input (storage stays unbound). Non-URL
    identifiers are kept verbatim (minus trailing slashes).
    """
    if server_url is None:
        return None
    raw = str(server_url).strip()
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return raw.rstrip("/") or raw
    if not scheme or not host:
        return raw.rstrip("/") or raw

    host_part = host.lower()
    if ":" in host_part:  # IPv6 literal; hostname stripped the brackets
        host_part = f"[{host_part}]"
    default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    netloc = host_part
    if port is not None and not default_port:
        netloc = f"{host_part}:{port}"
    if parsed.username is not None:
        userinfo = parsed.username
        if parsed.password is not None:
            userinfo = f"{userinfo}:{parsed.password}"
        netloc = f"{userinfo}@{netloc}"

    path = parsed.path or ""
    if len(path) > 1:
        path = path.rstrip("/")
    if path == "/":
        path = ""
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


# Public alias for callers/tests that want to compare identifiers.
normalize_server_url = _normalize_server_url


def redact_server_url(server_url: str | None) -> str:
    """Return a log/display-safe form of *server_url*: scheme+host+path.

    Userinfo (``user:password@``), query strings and fragments are dropped so
    embedded credentials or sensitive query parameters never reach logs or
    error prompts.  Opaque non-URL identifiers are returned only when they do
    not look credential-bearing; otherwise ``<redacted>``.
    """
    if server_url is None:
        return ""
    raw = str(server_url).strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return "<redacted-url>"
    if not scheme or not host:
        if any(ch in raw for ch in ("@", "?", "=", "#")):
            return "<redacted>"
        return raw[:80] + ("…" if len(raw) > 80 else "")
    host_part = host.lower()
    if ":" in host_part:  # IPv6 literal; hostname stripped the brackets
        host_part = f"[{host_part}]"
    default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    netloc = host_part
    if port is not None and not default_port:
        netloc = f"{host_part}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "", "", ""))


# Query keys that conventionally carry static credentials.  Keys are compared
# after stripping non-alphanumeric characters and lowercasing.
_SENSITIVE_QUERY_KEYS = frozenset({
    "accesstoken",
    "auth",
    "authorization",
    "bearer",
    "clientsecret",
    "credential",
    "credentials",
    "idtoken",
    "key",
    "apikey",
    "password",
    "passwd",
    "pwd",
    "refreshtoken",
    "secret",
    "session",
    "sessionid",
    "sig",
    "signature",
    "token",
    "xapikey",
})
_SENSITIVE_QUERY_SUFFIXES = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "credential",
    "credentials",
    "signature",
    "authkey",
    "accesskey",
)


def _is_sensitive_query_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
    if not normalized:
        return False
    if normalized in _SENSITIVE_QUERY_KEYS:
        return True
    return any(normalized.endswith(suffix) for suffix in _SENSITIVE_QUERY_SUFFIXES)


def url_has_embedded_credentials(url: str | None) -> bool:
    """True when *url* embeds static credentials in userinfo or query/fragment.

    Used by interactive OAuth entry points to refuse URLs that smuggle a static
    secret into an OAuth flow (where it would be re-exposed in prompts/logs).
    """
    if not url:
        return False
    raw = str(url).strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return True  # unparseable URL could hide credentials
    if parsed.username is not None or parsed.password is not None:
        return True
    for key in parse_qs(parsed.query, keep_blank_values=True):
        if _is_sensitive_query_key(key):
            return True
    if parsed.fragment:
        for key in parse_qs(parsed.fragment, keep_blank_values=True):
            if _is_sensitive_query_key(key):
                return True
    return False


def _find_free_port() -> int:
    """Find an available TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _is_interactive() -> bool:
    """Return True if we can reasonably expect to interact with a user."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _can_open_browser() -> bool:
    """Return True if opening a browser is likely to work."""
    # Explicit SSH session → no local display
    if os.environ.get("SSH_CLIENT") or os.environ.get("SSH_TTY"):
        return False
    # macOS and Windows usually have a display
    if os.name == "nt":
        return True
    try:
        if os.uname().sysname == "Darwin":
            return True
    except AttributeError:
        pass
    # Linux/other posix: need DISPLAY or WAYLAND_DISPLAY
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return True
    return False


def _read_json(path: Path) -> dict | None:
    """Read a JSON file, returning None if it doesn't exist or is invalid."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to read %s: %s", path, exc)
        return None


def _write_json(path: Path, data: dict) -> None:
    """Write a dict as JSON with restricted permissions (0o600).

    Uses ``os.open`` with ``O_EXCL`` and an explicit mode so the file is
    created atomically at 0o600. The previous ``write_text`` + post-write
    ``chmod`` opened a TOCTOU window where the temp file briefly inherited
    the process umask (commonly 0o644 = world-readable), exposing OAuth
    tokens to other local users between create and chmod. Mirrors the fix
    in ``agent/google_oauth.py`` (#19673).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Tighten parent dir to 0o700 so siblings can't traverse to the creds.
    # No-op on Windows (POSIX mode bits aren't enforced); ignore failures.
    # secure_parent_dir refuses to chmod / or top-level dirs (#25821).
    secure_parent_dir(path)
    # Per-process random suffix avoids collisions between concurrent
    # writers and stale leftovers from a prior crashed write.
    tmp = path.with_suffix(f".tmp.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        fd = os.open(
            str(tmp),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            stat.S_IRUSR | stat.S_IWUSR,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# intellectTokenStorage -- persistent token/client-info on disk
# ---------------------------------------------------------------------------


class intellectTokenStorage:
    """Persist OAuth tokens and client registration to JSON files.

    File layout::

        INTELLECT_HOME/mcp-tokens/<server_name>.json         -- tokens
        INTELLECT_HOME/mcp-tokens/<server_name>.client.json   -- client info
        INTELLECT_HOME/mcp-tokens/<server_name>.meta.json     -- oauth server metadata

    When constructed with ``server_url`` (or ``resource``), the token,
    client-info, and OAuth-metadata files are bound to that MCP server URL:
    ``set_tokens``/``set_client_info``/``save_oauth_metadata`` record the
    normalized URL under ``intellect_resource``, and the matching readers
    refuse files issued for a different URL (return ``None``, log a warning,
    leave the file in place). Without a URL the storage keeps the legacy
    name-only behavior so existing construction sites stay backward
    compatible.

    Legacy files with no ``intellect_resource`` field are **never adopted** by
    a bound storage: an unbound file may belong to any URL (for example the
    old config URL before a server was repointed), so treating it as a
    credential for the current URL would bypass URL isolation. Such files are
    left untouched and treated as absent, forcing a fresh authorization.
    Unbound storages (``server_url=None``) retain the legacy name-only read
    behavior for callers that construct them without a URL.
    """

    def __init__(
        self,
        server_name: str,
        server_url: str | None = None,
        *,
        resource: str | None = None,
    ):
        self._server_name = _safe_filename(server_name)
        self._server_url = _normalize_server_url(
            server_url if server_url is not None else resource
        )

    @property
    def server_url(self) -> str | None:
        """Normalized server URL this storage is bound to (None = unbound)."""
        return self._server_url

    @property
    def resource(self) -> str | None:
        """Alias for :attr:`server_url` (the OAuth resource identifier)."""
        return self._server_url

    def _tokens_path(self) -> Path:
        return _get_token_dir() / f"{self._server_name}.json"

    def _client_info_path(self) -> Path:
        return _get_token_dir() / f"{self._server_name}.client.json"

    def _meta_path(self) -> Path:
        return _get_token_dir() / f"{self._server_name}.meta.json"

    # -- resource binding helpers ------------------------------------------

    def _binding_decision(self, data: dict, *, kind: str, path: Path) -> bool:
        """Decide whether a raw JSON payload may be used for this storage.

        Unbound storages accept everything. For bound storages, a stored
        ``intellect_resource`` must exist and normalize to the configured URL:
        a missing/blank binding (legacy unbound file) or a binding for another
        URL is rejected with a warning while the file is preserved. Legacy
        files are never adopted in place.
        """
        expected = self._server_url
        if expected is None:
            return True
        stored_raw = data.get(_RESOURCE_FIELD)
        stored_resource = (
            _normalize_server_url(str(stored_raw))
            if stored_raw is not None
            else None
        )
        if not stored_resource:
            logger.warning(
                "MCP OAuth server URL binding missing for '%s' (%s): legacy "
                "unbound file has no intellect_resource; refusing to adopt it "
                "for %s — re-authentication required (file left untouched: %s).",
                self._server_name,
                kind,
                redact_server_url(expected),
                path,
            )
            return False
        if stored_resource != expected:
            logger.warning(
                "MCP OAuth server URL mismatch for '%s' (%s): stored %s is "
                "bound to %s, but the configured server_url is %s — does not "
                "match; ignoring stored %s (file left untouched: %s).",
                self._server_name,
                kind,
                kind,
                redact_server_url(stored_resource),
                redact_server_url(expected),
                kind,
                path,
            )
            return False
        return True

    # -- tokens ------------------------------------------------------------

    async def get_tokens(self) -> "OAuthToken | None":
        path = self._tokens_path()
        data = _read_json(path)
        if data is None:
            return None
        if not isinstance(data, dict):
            logger.warning(
                "Corrupt tokens at %s -- ignoring: expected a JSON object",
                path,
            )
            return None

        # Resource binding: tokens issued for one MCP server URL must never be
        # handed to a server configured at a different URL. A mismatch — or a
        # legacy file with no binding at all — is treated as "no token"
        # (forces re-authentication) without deleting or rewriting the file.
        expected_resource = self._server_url
        if expected_resource is not None:
            stored_raw = data.get(_RESOURCE_FIELD)
            stored_resource = (
                _normalize_server_url(str(stored_raw))
                if stored_raw is not None
                else None
            )
            if not stored_resource:
                logger.warning(
                    "MCP OAuth server URL binding missing for '%s' (token): "
                    "legacy unbound file has no intellect_resource; ignoring "
                    "it — re-authentication required for %s (token file left "
                    "untouched).",
                    self._server_name,
                    redact_server_url(expected_resource),
                )
                return None
            if stored_resource != expected_resource:
                logger.warning(
                    "MCP OAuth server URL mismatch for '%s': stored token "
                    "was issued for %s, but the configured server_url %s "
                    "does not match — ignoring stored token "
                    "(re-authentication required; token file left untouched).",
                    self._server_name,
                    redact_server_url(stored_resource),
                    redact_server_url(expected_resource),
                )
                return None

        # Intellect records an absolute wall-clock ``expires_at`` alongside the
        # SDK's serialized token (see ``set_tokens``). On read we rewrite
        # ``expires_in`` to the remaining seconds so the SDK's downstream
        # ``update_token_expiry`` computes the correct absolute time and
        # ``is_token_valid()`` correctly reports False for tokens that
        # expired while the process was down.
        #
        # Legacy token files (pre-Fix-A) have ``expires_in`` but no
        # ``expires_at``. We fall back to the file's mtime as a best-effort
        # wall-clock proxy for when the token was written: if (mtime +
        # expires_in) is in the past, clamp ``expires_in`` to zero so the
        # SDK refreshes before the first request. This self-heals one-time
        # on the next successful ``set_tokens``, which writes the new
        # ``expires_at`` field. The stored ``expires_at`` is stripped before
        # model_validate because it's not part of the SDK's OAuthToken schema.
        absolute_expiry = data.pop("expires_at", None)
        if absolute_expiry is not None:
            data["expires_in"] = int(max(absolute_expiry - time.time(), 0))
        elif data.get("expires_in") is not None:
            try:
                file_mtime = self._tokens_path().stat().st_mtime
            except OSError:
                file_mtime = None
            if file_mtime is not None:
                try:
                    implied_expiry = file_mtime + int(data["expires_in"])
                    data["expires_in"] = int(max(implied_expiry - time.time(), 0))
                except (TypeError, ValueError):
                    pass
        try:
            token = OAuthToken.model_validate(data)
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Corrupt tokens at %s -- ignoring: %s", self._tokens_path(), exc)
            return None

        return token

    async def set_tokens(self, tokens: "OAuthToken") -> None:
        payload = tokens.model_dump(mode="json", exclude_none=True)
        # Persist an absolute ``expires_at`` so a process restart can
        # reconstruct the correct remaining TTL. Without this the MCP SDK's
        # ``_initialize`` reloads a relative ``expires_in`` which has no
        # wall-clock reference, leaving ``context.token_expiry_time=None``
        # and ``is_token_valid()`` falsely reporting True. See Fix A in
        # ``mcp-oauth-token-diagnosis`` skill + Claude Code's
        # ``OAuthTokens.expiresAt`` persistence (auth.ts ~180).
        expires_in = payload.get("expires_in")
        if expires_in is not None:
            try:
                payload["expires_at"] = time.time() + int(expires_in)
            except (TypeError, ValueError):
                # Mock tokens or unusual shapes: skip the expires_at write
                # rather than fail persistence.
                pass
        if self._server_url is not None:
            payload[_RESOURCE_FIELD] = self._server_url
        _write_json(self._tokens_path(), payload)
        logger.debug("OAuth tokens saved for %s", self._server_name)

    # -- client info -------------------------------------------------------

    async def get_client_info(self) -> "OAuthClientInformationFull | None":
        path = self._client_info_path()
        data = _read_json(path)
        if data is None:
            return None
        if not isinstance(data, dict):
            logger.warning(
                "Corrupt client info at %s -- ignoring: expected a JSON object",
                path,
            )
            return None
        allowed = self._binding_decision(
            data, kind="client info", path=path
        )
        if not allowed:
            return None
        # OAuthClientInformationFull ignores unknown fields, so strip our
        # binding marker before model validation (and tolerate strict schemas).
        payload = {k: v for k, v in data.items() if k != _RESOURCE_FIELD}
        try:
            client_info = OAuthClientInformationFull.model_validate(payload)
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Corrupt client info at %s -- ignoring: %s", path, exc)
            return None
        return client_info

    async def set_client_info(self, client_info: "OAuthClientInformationFull") -> None:
        payload = client_info.model_dump(mode="json", exclude_none=True)
        if self._server_url is not None:
            payload[_RESOURCE_FIELD] = self._server_url
        _write_json(self._client_info_path(), payload)
        logger.debug("OAuth client info saved for %s", self._server_name)

    # -- oauth server metadata --------------------------------------------
    # The MCP SDK keeps discovered ``OAuthMetadata`` (token endpoint URL,
    # etc.) in memory only. Persisting it here lets a restarted process
    # refresh tokens without re-running metadata discovery. Without this,
    # cold-start refresh requests fall back to the SDK's guessed
    # ``{server_url}/token`` which returns 404 on most real providers and
    # forces a full browser re-authorization.

    def save_oauth_metadata(self, metadata: "OAuthMetadata") -> None:
        payload = metadata.model_dump(exclude_none=True, mode="json")
        if self._server_url is not None:
            payload[_RESOURCE_FIELD] = self._server_url
        _write_json(self._meta_path(), payload)
        logger.debug("OAuth metadata saved for %s", self._server_name)

    def load_oauth_metadata(self) -> "OAuthMetadata | None":
        path = self._meta_path()
        data = _read_json(path)
        if data is None:
            return None
        if not isinstance(data, dict):
            logger.warning(
                "Corrupt OAuth metadata at %s -- ignoring: expected a JSON object",
                path,
            )
            return None
        allowed = self._binding_decision(
            data, kind="OAuth metadata", path=path
        )
        if not allowed:
            return None
        payload = {k: v for k, v in data.items() if k != _RESOURCE_FIELD}
        try:
            metadata = OAuthMetadata.model_validate(payload)
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Corrupt OAuth metadata at %s -- ignoring: %s", path, exc)
            return None
        return metadata

    # -- cleanup -----------------------------------------------------------

    def remove(self) -> None:
        """Delete all stored OAuth state for this server."""
        for p in (self._tokens_path(), self._client_info_path(), self._meta_path()):
            p.unlink(missing_ok=True)

    def has_cached_tokens(self) -> bool:
        """Return True if we have tokens on disk (may be expired).

        When bound to a server URL, tokens issued for a different URL do not
        count as cached, and neither do legacy files without a binding: they
        are treated as absent until the user re-authorizes. Unbound storages
        (``server_url=None``) keep the legacy "any token file" behavior.
        """
        path = self._tokens_path()
        if not path.exists():
            return False
        if self._server_url is None:
            return True
        data = _read_json(path)
        if not isinstance(data, dict):
            return False
        stored_raw = data.get(_RESOURCE_FIELD)
        if stored_raw is None:
            return False
        stored_resource = _normalize_server_url(str(stored_raw))
        if not stored_resource:
            return False
        return stored_resource == self._server_url


# ---------------------------------------------------------------------------
# Callback handler factory -- each invocation gets its own result dict
# ---------------------------------------------------------------------------


def _make_callback_handler() -> tuple[type, dict]:
    """Create a per-flow callback HTTP handler class with its own result dict.

    Returns ``(HandlerClass, result_dict)`` where *result_dict* is a mutable
    dict that the handler writes ``auth_code``, ``state``, ``iss`` and
    ``error`` into when the OAuth redirect arrives on ``/callback``.  Each
    call returns a fresh pair so concurrent flows don't stomp on each other.

    Only ``GET /callback`` completes the flow: browser probes such as
    ``/favicon.ico`` receive a 404 and cannot end the listener early or poison
    the result. Error text is HTML-escaped before being reflected in the
    response page.
    """
    result: dict[str, Any] = {
        "auth_code": None,
        "state": None,
        "error": None,
        "iss": None,
    }

    class _Handler(BaseHTTPRequestHandler):
        def _send_html(self, status: int, body: str) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/callback":
                payload = b"Not found"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            # A completed flow must not be overwritten by a late duplicate.
            if result["auth_code"] is not None or result["error"] is not None:
                self._send_html(
                    200,
                    "<html><body><h2>Authorization Already Received</h2>"
                    "<p>You can close this tab and return to Intellect.</p>"
                    "</body></html>",
                )
                return

            params = parse_qs(parsed.query)
            code = params.get("code", [None])[0]
            state = params.get("state", [None])[0]
            error = params.get("error", [None])[0]
            iss = params.get("iss", [None])[0]

            result["auth_code"] = code
            result["state"] = state
            result["error"] = error
            result["iss"] = iss

            if code and not error:
                body = (
                    "<html><body><h2>Authorization Successful</h2>"
                    "<p>You can close this tab and return to Intellect.</p>"
                    "</body></html>"
                )
            else:
                safe_error = html.escape(str(error or "unknown"))
                body = (
                    "<html><body><h2>Authorization Failed</h2>"
                    f"<p>Error: {safe_error}</p></body></html>"
                )
            self._send_html(200, body)

        def log_message(self, fmt: str, *args: Any) -> None:
            # Never log the request line verbatim: it contains the
            # authorization code/state/iss query parameters.
            logger.debug("OAuth callback: HTTP request handled")

    return _Handler, result


# ---------------------------------------------------------------------------
# Async redirect + callback handlers for OAuthClientProvider
# ---------------------------------------------------------------------------


def _callback_port_for_url(
    authorization_url: str, callback_port: int | None = None
) -> int | None:
    """Resolve the callback port for *authorization_url*.

    Provider-bound handler partials pass ``callback_port`` explicitly. Direct
    callers (legacy tests, older wiring) fall back to parsing ``redirect_uri``
    from the authorization URL and finally to the legacy module global.
    """
    if callback_port is not None:
        return callback_port
    try:
        params = parse_qs(urlparse(authorization_url).query)
        redirect_uri = params.get("redirect_uri", [None])[0]
        if redirect_uri:
            parsed = urlparse(redirect_uri)
            if parsed.port is not None:
                return parsed.port
    except (ValueError, TypeError):
        pass
    return _oauth_port


async def _redirect_handler(
    authorization_url: str, *, callback_port: int | None = None
) -> None:
    """Show the authorization URL to the user.

    Opens the browser automatically when possible; always prints the URL
    as a fallback for headless/SSH/gateway environments. ``callback_port`` is
    bound per provider via ``functools.partial``; the legacy module global is
    only a direct-call fallback.
    """
    port = _callback_port_for_url(authorization_url, callback_port)
    msg = (
        f"\n  MCP OAuth: authorization required.\n"
        f"  Open this URL in your browser:\n\n"
        f"    {authorization_url}\n"
    )
    print(msg, file=sys.stderr)

    # On a remote SSH session the OAuth provider redirects to
    # http://127.0.0.1:<port>/callback, which reaches the callback server on
    # the *remote* machine — not the user's local machine where the browser
    # opened.  Two ways out: paste the redirect URL back (default fallback,
    # offered by _wait_for_callback on interactive TTYs), or set up an SSH
    # port forward so the redirect tunnels through.
    if port and (os.getenv("SSH_CLIENT") or os.getenv("SSH_TTY")):
        print(
            f"  Remote session detected. After you authorize, the provider redirects to\n"
            f"    http://127.0.0.1:{port}/callback\n"
            f"  which only the listener on THIS machine can receive. Two options:\n"
            f"\n"
            f"    1. Easiest — when your browser shows a connection error after\n"
            f"       authorizing, copy the full URL from the address bar and paste\n"
            f"       it at the prompt below. The pasted ``code=...&state=...`` is\n"
            f"       enough to complete the flow.\n"
            f"\n"
            f"    2. Or forward the port first in a separate terminal:\n"
            f"         ssh -N -L {port}:127.0.0.1:{port} <user>@<this-host>\n"
            f"       then open the URL above and let it redirect normally.\n"
            f"\n"
            f"  See: https://intellect.ontoweb.cn/docs/guides/oauth-over-ssh\n",
            file=sys.stderr,
        )

    if _can_open_browser():
        try:
            opened = webbrowser.open(authorization_url)
            if opened:
                print("  (Browser opened automatically.)\n", file=sys.stderr)
            else:
                print("  (Could not open browser — please open the URL manually.)\n", file=sys.stderr)
        except Exception:
            print("  (Could not open browser — please open the URL manually.)\n", file=sys.stderr)
    else:
        print("  (Headless environment detected — open the URL manually.)\n", file=sys.stderr)


def _callback_result_complete(result: dict) -> bool:
    """True once the callback/paste path has produced a code or an error."""
    return result.get("auth_code") is not None or result.get("error") is not None


async def _wait_for_callback(*, callback_port: int | None = None) -> Any:
    """Wait for the OAuth callback to arrive on the local callback server.

    Returns the shape the installed SDK consumes: a ``(code, state)`` tuple on
    mcp 1.x, an ``AuthorizationCodeResult`` on 2.x (see
    :func:`tools.mcp_compat.authorization_code_result`). ``iss`` (RFC 9207)
    captured from the callback URL is forwarded for both the HTTP and paste
    paths.

    ``callback_port`` is bound per provider by ``_bind_provider_handlers``;
    when omitted, the legacy module-level ``_oauth_port`` is used so direct
    callers keep working. Polls for the result without blocking the event
    loop while a background thread serves requests until the flow finishes,
    errors, or the timeout elapses (a stray browser probe cannot end the
    listener early).

    On an interactive TTY, races the HTTP listener against a stdin paste
    fallback so users without an SSH tunnel can copy the redirect URL (or
    just the ``code=...&state=...`` query string) from a browser on another
    machine and paste it back. The HTTP listener wins when the redirect
    reaches it first; the paste fallback wins when it doesn't.

    Raises:
        OAuthNonInteractiveError: If the callback times out (no user present
            to complete the browser auth).
        OAuthCallbackBindError: If the local callback port cannot be bound
            (distinct from a timeout).
        RuntimeError: If ``_oauth_port`` has not been set, which would indicate
            that ``build_oauth_auth`` was skipped — the asserting form below
            was a silent failure when running Python with ``-O``/``-OO``.
    """
    port = callback_port if callback_port is not None else _oauth_port
    if port is None:
        raise RuntimeError(
            "OAuth callback port not set — build_oauth_auth must be called "
            "before _wait_for_oauth_callback"
        )

    handler_cls, result = _make_callback_handler()

    # Bind the local callback listener on the provider's own port.
    try:
        server = HTTPServer(("127.0.0.1", int(port)), handler_cls)
    except OSError as exc:
        raise OAuthCallbackBindError(
            f"OAuth callback bind error — could not bind callback port "
            f"127.0.0.1:{port} for the local redirect listener: {exc}"
        ) from exc

    # Short per-request accept timeout lets the serving loop observe shutdown
    # promptly without busy-spinning.
    server.timeout = 0.1
    stop_event = threading.Event()

    def _serve_requests() -> None:
        # Keep accepting requests until the flow completes/timeouts. A single
        # handle_request() would let browser probes (favicon, etc.) end the
        # listener and force a 300s timeout.
        while not stop_event.is_set():
            try:
                server.handle_request()
            except OSError:
                break

    server_thread = threading.Thread(target=_serve_requests, daemon=True)
    server_thread.start()

    # Optional paste-fallback thread: only on interactive TTYs. Reads one
    # line from stdin and writes the parsed code/state into the shared
    # result dict. The HTTP listener and this thread race for the result;
    # whichever fills it first wins.
    paste_thread: threading.Thread | None = None
    if _is_interactive():
        print(
            "\n  Or paste the redirect URL here (or the ``?code=...&state=...`` "
            "portion) and press Enter. Type ``skip`` + Enter to continue "
            "without this server:",
            file=sys.stderr,
            flush=True,
        )
        paste_thread = threading.Thread(
            target=_paste_callback_reader, args=(result,), daemon=True
        )
        paste_thread.start()

    timeout = 300.0
    poll_interval = 0.5
    elapsed = 0.0
    try:
        while elapsed < timeout:
            if _callback_result_complete(result):
                break
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
    finally:
        stop_event.set()
        server.server_close()
        server_thread.join(timeout=0.3)

    if result["error"] == _USER_SKIPPED_SENTINEL:
        raise OAuthNonInteractiveError("user_skipped")
    if result["error"]:
        raise RuntimeError(f"OAuth authorization failed: {result['error']}")
    if result["auth_code"] is None:
        raise OAuthNonInteractiveError(
            "OAuth callback timed out — no authorization code received. "
            "Ensure you completed the browser authorization flow."
        )

    return mcp_compat.authorization_code_result(
        result["auth_code"], result["state"], result.get("iss")
    )


def _paste_callback_reader(result: dict) -> None:
    """Read one line from stdin, parse it as an OAuth redirect, write to result.

    Accepts any of:
      - Full redirect URL: ``http://127.0.0.1:37949/callback?code=...&state=...&iss=...``
      - The provider's own callback URL: ``https://mcp.example.com/callback?code=...&state=...``
      - Just the query string: ``?code=...&state=...&iss=...`` or ``code=...&state=...``
      - A skip token (``skip``, ``cancel``, ``s``, ``n``, ``no``, ``q``, ``quit``)
        — exits the OAuth flow cleanly without auth. Caller raises
        :class:`OAuthNonInteractiveError` so MCP connection setup treats this
        as a non-fatal "user opted out" and continues without that server.

    Failures to parse, EOF, or interrupts are swallowed — this is best-effort
    fallback alongside the HTTP listener, which remains the primary path.
    """
    try:
        line = sys.stdin.readline()
    except (KeyboardInterrupt, OSError, ValueError):
        return
    if not line:
        return  # EOF
    line = line.strip()
    if not line:
        return

    # Skip if HTTP listener already won.
    if _callback_result_complete(result):
        return

    # Skip token: user explicitly opted out of authorization. Mark the
    # result with a sentinel error string that _wait_for_callback maps
    # to OAuthNonInteractiveError (already handled by mcp_tool.py as a
    # non-fatal "skip this server and continue startup" path).
    if line.lower() in _SKIP_TOKENS:
        if _callback_result_complete(result):
            return
        result["error"] = _USER_SKIPPED_SENTINEL
        print(
            "  OAuth skipped. Run `intellect mcp login <server>` later to "
            "authenticate, or set ``enabled: false`` on that server in "
            "config.yaml to disable persistently.",
            file=sys.stderr,
        )
        return

    # Strip a leading "?" if user pasted just a query string.
    query = line
    if "?" in line:
        # Either a full URL or "?code=...". Take everything after the first "?".
        query = line.split("?", 1)[1]
    if query.startswith("?"):
        query = query[1:]

    try:
        params = parse_qs(query)
    except (ValueError, TypeError):
        print(
            "  Could not parse pasted input as an OAuth redirect — ignoring.",
            file=sys.stderr,
        )
        return

    code = params.get("code", [None])[0]
    state = params.get("state", [None])[0]
    error = params.get("error", [None])[0]
    iss = params.get("iss", [None])[0]

    if not code and not error:
        print(
            "  Pasted input did not contain ``code=`` or ``error=`` — ignoring.",
            file=sys.stderr,
        )
        return

    # One more race-check before writing.
    if _callback_result_complete(result):
        return

    result["auth_code"] = code
    result["state"] = state
    result["error"] = error
    result["iss"] = iss
    if code:
        print("  Got authorization code from paste — completing flow.", file=sys.stderr)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def remove_oauth_tokens(
    server_name: str,
    *,
    expected_url: str | None = None,
    other_server_names: Iterable[str] = (),
) -> list[Path]:
    """Delete stored OAuth token/client/meta files for a server.

    Safe mode is enabled when ``expected_url`` and/or ``other_server_names``
    are supplied (catalog ``uninstall`` / ``intellect mcp remove``):

    - If another configured server maps to the same sanitized filename (for
      example ``a.b`` and ``a_b`` both map to ``a_b.json``), nothing is
      deleted: the shared files may hold that other server's credentials.
    - When ``expected_url`` is given, a file explicitly bound to a different
      URL is preserved; unbound legacy files and files bound to the removed
      server's URL are deleted.

    Calls without those arguments keep the legacy unconditional cleanup used
    by forced re-authentication (``intellect mcp login``).

    Returns the list of removed file paths.
    """
    safe_name = _safe_filename(server_name)
    colliding = sorted(
        {
            str(other)
            for other in other_server_names
            if _safe_filename(str(other)) == safe_name
        }
    )
    if colliding:
        logger.warning(
            "Refusing to delete MCP OAuth credentials for '%s': its credential "
            "filename (%s.*) is shared with other configured server(s): %s. "
            "Remove or rename those servers first.",
            server_name,
            safe_name,
            ", ".join(colliding),
        )
        return []

    storage = intellectTokenStorage(server_name)
    paths = (
        storage._tokens_path(),
        storage._client_info_path(),
        storage._meta_path(),
    )
    normalized_expected = (
        _normalize_server_url(expected_url) if expected_url else None
    )
    removed: list[Path] = []
    for path in paths:
        if not path.exists():
            continue
        if normalized_expected is not None:
            data = _read_json(path)
            if isinstance(data, dict):
                stored_raw = data.get(_RESOURCE_FIELD)
                stored_resource = (
                    _normalize_server_url(str(stored_raw))
                    if stored_raw is not None
                    else None
                )
                if stored_resource and stored_resource != normalized_expected:
                    logger.warning(
                        "Preserving MCP OAuth file '%s' for '%s': it is bound "
                        "to %s, not the removed server URL %s.",
                        path.name,
                        server_name,
                        redact_server_url(stored_resource),
                        redact_server_url(normalized_expected),
                    )
                    continue
        path.unlink(missing_ok=True)
        removed.append(path)
    if removed:
        logger.info("OAuth tokens removed for '%s'", server_name)
    return removed


# ---------------------------------------------------------------------------
# Extracted helpers (Task 3 of MCP OAuth consolidation)
#
# These compose into ``build_oauth_auth`` below, and are also used by
# ``tools.mcp_oauth_manager.MCPOAuthManager._build_provider`` so the two
# construction paths share one implementation.
# ---------------------------------------------------------------------------


def _configure_callback_port(cfg: dict) -> int:
    """Pick or validate the OAuth callback port.

    Stores the resolved port into ``cfg['_resolved_port']`` so sibling
    helpers (and the manager) can read it from the same dict. Returns the
    resolved port.

    NOTE: also updates the legacy module-level ``_oauth_port`` so direct
    callers/tests that invoke ``_wait_for_callback()`` without a port keep
    working. Providers do NOT rely on the global: both construction paths
    pass this returned port into :func:`_bind_provider_handlers`, which binds
    each provider's redirect/callback handlers to its own port (issue #5344 /
    review P2-9).
    """
    global _oauth_port
    requested = int(cfg.get("redirect_port", 0))
    port = _find_free_port() if requested == 0 else requested
    cfg["_resolved_port"] = port
    _oauth_port = port  # legacy/direct-call fallback only
    return port


def _bind_provider_handlers(
    callback_port: int,
) -> tuple[Callable[..., Any], Callable[..., Any]]:
    """Return provider-bound ``(redirect_handler, callback_handler)`` closures.

    Using ``functools.partial`` keeps each provider pinned to the callback
    port that matches its ``redirect_uri``; building a second provider with a
    different port no longer redirects the first provider's callback wait to
    the global ``_oauth_port``.
    """
    return (
        functools.partial(_redirect_handler, callback_port=callback_port),
        functools.partial(_wait_for_callback, callback_port=callback_port),
    )


def _build_client_metadata(cfg: dict) -> "OAuthClientMetadata":
    """Build OAuthClientMetadata from the oauth config dict.

    Requires ``cfg['_resolved_port']`` to have been populated by
    :func:`_configure_callback_port` first.
    """
    port = cfg.get("_resolved_port")
    if port is None:
        raise ValueError(
            "_configure_callback_port() must be called before _build_client_metadata()"
        )
    client_name = cfg.get("client_name", "Intellect Agent")
    scope = cfg.get("scope")
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    metadata_kwargs: dict[str, Any] = {
        "client_name": client_name,
        "redirect_uris": [AnyUrl(redirect_uri)],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    if scope:
        metadata_kwargs["scope"] = scope
    if cfg.get("client_secret"):
        metadata_kwargs["token_endpoint_auth_method"] = "client_secret_post"

    return OAuthClientMetadata.model_validate(metadata_kwargs)


def _maybe_preregister_client(
    storage: "intellectTokenStorage",
    cfg: dict,
    client_metadata: "OAuthClientMetadata",
) -> None:
    """If cfg has a pre-registered client_id, persist it to storage."""
    client_id = cfg.get("client_id")
    if not client_id:
        return
    port = cfg["_resolved_port"]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    info_dict: dict[str, Any] = {
        "client_id": client_id,
        "redirect_uris": [redirect_uri],
        "grant_types": client_metadata.grant_types,
        "response_types": client_metadata.response_types,
        "token_endpoint_auth_method": client_metadata.token_endpoint_auth_method,
    }
    if cfg.get("client_secret"):
        info_dict["client_secret"] = cfg["client_secret"]
    if cfg.get("client_name"):
        info_dict["client_name"] = cfg["client_name"]
    if cfg.get("scope"):
        info_dict["scope"] = cfg["scope"]

    client_info = OAuthClientInformationFull.model_validate(info_dict)
    payload = client_info.model_dump(mode="json", exclude_none=True)
    resource = getattr(storage, "server_url", None)
    if isinstance(resource, str) and resource:
        payload[_RESOURCE_FIELD] = resource
    _write_json(storage._client_info_path(), payload)
    logger.debug("Pre-registered client_id=%s for '%s'", client_id, storage._server_name)


def build_oauth_auth(
    server_name: str,
    server_url: str,
    oauth_config: dict | None = None,
) -> "OAuthClientProvider | None":
    """Build an ``httpx.Auth``-compatible OAuth handler for an MCP server.

    Public API preserved for backwards compatibility. New code should use
    :func:`tools.mcp_oauth_manager.get_manager` so OAuth state is shared
    across config-time, runtime, and reconnect paths.

    Args:
        server_name: Server key in mcp_servers config (used for storage).
        server_url: MCP server endpoint URL.
        oauth_config: Optional dict from the ``oauth:`` block in config.yaml.

    Returns:
        An ``OAuthClientProvider`` instance, or None if the MCP SDK lacks
        OAuth support.
    """
    if not _OAUTH_AVAILABLE:
        logger.warning(
            "MCP OAuth requested for '%s' but SDK auth types are not available. "
            "Install with: pip install 'mcp>=1.26.0'",
            server_name,
        )
        return None

    cfg = dict(oauth_config or {})  # copy — we mutate _resolved_port
    storage = intellectTokenStorage(server_name, server_url=server_url)

    if not _is_interactive() and not storage.has_cached_tokens():
        logger.warning(
            "MCP OAuth for '%s': non-interactive environment and no cached tokens "
            "found. The OAuth flow requires browser authorization. Run "
            "interactively first to complete the initial authorization, then "
            "cached tokens will be reused.",
            server_name,
        )

    callback_port = _configure_callback_port(cfg)
    client_metadata = _build_client_metadata(cfg)
    _maybe_preregister_client(storage, cfg, client_metadata)
    redirect_handler, callback_handler = _bind_provider_handlers(callback_port)

    return OAuthClientProvider(
        **mcp_compat.supported_kwargs(
            OAuthClientProvider,
            {
                "server_url": server_url,
                "client_metadata": client_metadata,
                "storage": storage,
                "redirect_handler": redirect_handler,
                "callback_handler": callback_handler,
                # mcp 1.x accepted a flow timeout here; 2.x dropped the
                # parameter (the flow is bounded by callback_handler's own
                # timeout), so supported_kwargs trims it on v2.
                "timeout": float(cfg.get("timeout", 300)),
            },
        )
    )
