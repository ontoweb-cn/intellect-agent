"""Tests for R-02: MCP OAuth tokens are bound to the configured server URL.

Token files are keyed only by the configured server *name*. Repointing a
server name at a different URL used to hand the old access/refresh token to
the new endpoint. ``intellectTokenStorage`` now records a normalized
``intellect_resource`` in the token JSON and refuses tokens bound to a
different URL. Legacy files without the field are **not** adopted by a bound
storage (they are left untouched and treated as absent, forcing a fresh
authorization): an unbound file could have been issued for any URL, so
adopting it would bypass URL isolation. Unbound storages (``server_url=None``)
keep the legacy name-only behavior.

All tests are offline and use ``tmp_path`` as INTELLECT_HOME.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from unittest.mock import MagicMock, patch

import pytest

import tools.mcp_oauth as mcp_oauth
from tools.mcp_oauth import (
    _RESOURCE_FIELD,
    intellectTokenStorage,
    normalize_server_url,
)


pytest.importorskip("mcp.client.auth.oauth2", reason="MCP SDK 1.26.0+ required")


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _token_path(home, server_name: str = "srv"):
    return home / "mcp-tokens" / f"{server_name}.json"


def _write_token_file(home, payload: dict, server_name: str = "srv", mtime=None):
    path = _token_path(home, server_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _read_token_file(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Isolated INTELLECT_HOME so token files never touch ~/.intellect."""
    monkeypatch.setenv("INTELLECT_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def no_metadata_prefetch(monkeypatch):
    """Disable pre-flight OAuth metadata discovery during provider cold-load.

    ``_initialize`` kicks off PRM/ASM discovery over HTTP when tokens exist
    and no metadata is cached. These tests are strictly offline, so stub the
    prefetch out (the binding logic is what is under test).
    """
    from tools.mcp_oauth_manager import _intellect_PROVIDER_CLS

    async def _no_prefetch(self):
        return None

    monkeypatch.setattr(
        _intellect_PROVIDER_CLS, "_prefetch_oauth_metadata", _no_prefetch
    )


def _oauth_token(access_token: str, **kwargs):
    from mcp.shared.auth import OAuthToken

    return OAuthToken(access_token=access_token, token_type="Bearer", **kwargs)


# ---------------------------------------------------------------------------
# URL normalization
# ---------------------------------------------------------------------------


class TestNormalizeServerUrl:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://MCP.Example.COM:443/mcp/", "https://mcp.example.com/mcp"),
            ("https://mcp.example.com/mcp", "https://mcp.example.com/mcp"),
            ("HTTPS://mcp.example.com:443/", "https://mcp.example.com"),
            ("http://example.com:80/", "http://example.com"),
            # Default-port stripping is scheme-specific.
            ("http://example.com:443/mcp", "http://example.com:443/mcp"),
            ("https://example.com:8443/mcp", "https://example.com:8443/mcp"),
            ("https://example.com/mcp#frag", "https://example.com/mcp"),
            (
                "https://example.com/mcp?tenant=1#frag",
                "https://example.com/mcp?tenant=1",
            ),
            ("  https://example.com/mcp/  ", "https://example.com/mcp"),
            # Path is case-sensitive and distinct endpoints stay distinct.
            ("https://example.com/MCP/Case", "https://example.com/MCP/Case"),
            ("https://example.com/a/mcp", "https://example.com/a/mcp"),
            (
                "https://[2001:db8::1]:443/mcp",
                "https://[2001:db8::1]/mcp",
            ),
            ("non-url-resource/", "non-url-resource"),
        ],
    )
    def test_normalizes_cosmetic_differences(self, raw, expected):
        assert normalize_server_url(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "   "])
    def test_blank_input_is_unbound(self, raw):
        assert normalize_server_url(raw) is None

    def test_query_is_part_of_the_binding(self):
        assert normalize_server_url(
            "https://example.com/mcp?tenant=a"
        ) != normalize_server_url("https://example.com/mcp?tenant=b")

    def test_trailing_slash_is_cosmetic_by_design(self):
        # Deliberate decision (review §5.2): `/mcp` and `/mcp/` normalize to
        # the same binding. Distinct paths (including query strings) stay
        # distinct; the residual risk is documented in the task report.
        assert normalize_server_url("https://example.com/mcp/") == (
            normalize_server_url("https://example.com/mcp")
        )


# ---------------------------------------------------------------------------
# set_tokens writes the binding
# ---------------------------------------------------------------------------


class TestSetTokensBinding:
    def test_set_tokens_writes_normalized_resource(self, home):
        storage = intellectTokenStorage(
            "srv", server_url="https://MCP.Example.com:443/mcp/"
        )
        assert storage.server_url == "https://mcp.example.com/mcp"
        assert storage.resource == "https://mcp.example.com/mcp"

        asyncio.run(
            storage.set_tokens(
                _oauth_token("tok", expires_in=3600, refresh_token="ref")
            )
        )

        data = _read_token_file(_token_path(home))
        assert data[_RESOURCE_FIELD] == "https://mcp.example.com/mcp"
        assert data["access_token"] == "tok"
        assert data["refresh_token"] == "ref"
        assert "expires_at" in data

    def test_set_tokens_accepts_resource_alias(self, home):
        storage = intellectTokenStorage(
            "srv", resource="https://mcp.example.com/mcp/"
        )
        assert storage.resource == "https://mcp.example.com/mcp"
        asyncio.run(storage.set_tokens(_oauth_token("tok")))
        data = _read_token_file(_token_path(home))
        assert data[_RESOURCE_FIELD] == "https://mcp.example.com/mcp"

    def test_unbound_storage_keeps_legacy_token_format(self, home):
        storage = intellectTokenStorage("srv")
        assert storage.server_url is None
        asyncio.run(storage.set_tokens(_oauth_token("tok")))
        data = _read_token_file(_token_path(home))
        assert data["access_token"] == "tok"
        assert _RESOURCE_FIELD not in data


# ---------------------------------------------------------------------------
# get_tokens enforces the binding
# ---------------------------------------------------------------------------


class TestGetTokensBinding:
    def test_same_url_returns_token_without_rewriting(self, home):
        writer = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        asyncio.run(
            writer.set_tokens(
                _oauth_token("tok", expires_in=3600, refresh_token="ref")
            )
        )
        path = _token_path(home)
        before = path.read_text(encoding="utf-8")
        # Backdate mtime so any rewrite would be observable.
        stale = time.time() - 100
        os.utime(path, (stale, stale))
        mtime_before = path.stat().st_mtime_ns

        # Cosmetically different spelling still matches the stored binding.
        reader = intellectTokenStorage(
            "srv", server_url="https://MCP.Example.COM:443/mcp/"
        )
        token = asyncio.run(reader.get_tokens())

        assert token is not None
        assert token.access_token == "tok"
        assert token.refresh_token == "ref"
        assert token.expires_in is not None
        assert 3500 < token.expires_in <= 3600
        assert path.read_text(encoding="utf-8") == before
        assert path.stat().st_mtime_ns == mtime_before

    def test_stored_value_is_normalized_before_comparison(self, home):
        _write_token_file(
            home,
            {
                "access_token": "tok",
                "token_type": "Bearer",
                _RESOURCE_FIELD: "https://MCP.Example.COM:443/mcp/",
            },
        )
        storage = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        token = asyncio.run(storage.get_tokens())
        assert token is not None
        assert token.access_token == "tok"

    def test_mismatched_url_ignores_token_warns_and_keeps_file(self, home, caplog):
        path = _write_token_file(
            home,
            {
                "access_token": "old-token",
                "token_type": "Bearer",
                "expires_in": 3600,
                "expires_at": time.time() + 3600,
                "refresh_token": "old-refresh",
                _RESOURCE_FIELD: "https://old.example.com/mcp",
            },
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(
            "srv", server_url="https://new.example.com/mcp"
        )

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            token = asyncio.run(storage.get_tokens())

        assert token is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "a URL mismatch must log a warning"
        text = " ".join(r.getMessage() for r in warnings)
        assert "https://old.example.com/mcp" in text
        assert "https://new.example.com/mcp" in text

        # The file is neither deleted nor rewritten — restoring the old URL
        # still recovers the token.
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        restored = intellectTokenStorage(
            "srv", server_url="https://old.example.com/mcp"
        )
        restored_token = asyncio.run(restored.get_tokens())
        assert restored_token is not None
        assert restored_token.access_token == "old-token"

    def test_mismatch_warning_redacts_query_and_userinfo_secrets(
        self, home, caplog
    ):
        _write_token_file(
            home,
            {
                "access_token": "old",
                "token_type": "Bearer",
                _RESOURCE_FIELD: "https://old.example.com/mcp?api_key=stored-secret",
            },
        )
        storage = intellectTokenStorage(
            "srv",
            server_url="https://user:expected-pass@new.example.com/mcp?token=expected-secret",
        )
        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            assert asyncio.run(storage.get_tokens()) is None

        text = caplog.text
        assert "https://old.example.com/mcp" in text
        assert "https://new.example.com/mcp" in text
        for secret in (
            "stored-secret",
            "expected-secret",
            "expected-pass",
            "user:",
        ):
            assert secret not in text

    def test_legacy_file_is_not_adopted_and_returns_none(self, home, caplog):
        abs_expiry = time.time() + 3600
        path = _write_token_file(
            home,
            {
                "access_token": "legacy",
                "token_type": "Bearer",
                "expires_in": 3600,
                "expires_at": abs_expiry,
                "refresh_token": "legacy-refresh",
            },
        )
        before = path.read_text(encoding="utf-8")
        mtime_before = path.stat().st_mtime_ns
        storage = intellectTokenStorage(
            "srv", server_url="https://MCP.Example.com:443/mcp/"
        )

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            token = asyncio.run(storage.get_tokens())

        assert token is None, "bound storage must not adopt an unbound legacy token"
        warnings = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        )
        assert "binding missing" in warnings
        assert "re-authentication required" in warnings
        # The legacy file — including expiry fields and mtime — is untouched.
        assert path.read_text(encoding="utf-8") == before
        assert path.stat().st_mtime_ns == mtime_before
        assert _RESOURCE_FIELD not in _read_token_file(path)

    def test_legacy_token_and_url_change_never_becomes_credential_for_new_url(
        self, home, caplog
    ):
        """Review P1-1 reproduction: a URL-less legacy token for A must not be
        adopted or returned when the server name now points at B."""
        path = _write_token_file(
            home,
            {
                "access_token": "LEGACY_TOKEN_FOR_URL_A",
                "token_type": "Bearer",
                "expires_in": 3600,
                "expires_at": time.time() + 3600,
                "refresh_token": "LEGACY_REFRESH_FOR_URL_A",
            },
        )
        before = path.read_text(encoding="utf-8")
        storage_b = intellectTokenStorage(
            "srv", server_url="https://b.example.com/mcp"
        )

        assert storage_b.has_cached_tokens() is False
        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            token = asyncio.run(storage_b.get_tokens())

        assert token is None
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        data = _read_token_file(path)
        assert _RESOURCE_FIELD not in data
        assert data["access_token"] == "LEGACY_TOKEN_FOR_URL_A"

    def test_legacy_file_read_never_writes_to_disk(self, home, monkeypatch):
        path = _write_token_file(
            home, {"access_token": "legacy", "token_type": "Bearer"}
        )
        before = path.read_text(encoding="utf-8")

        def boom(*args, **kwargs):
            raise AssertionError("legacy read must not attempt an adoption write")

        monkeypatch.setattr(mcp_oauth, "_write_json", boom)
        storage = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )

        assert asyncio.run(storage.get_tokens()) is None
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_token_file(path)

    def test_corrupt_legacy_file_is_not_adopted(self, home):
        path = _write_token_file(home, {"token_type": "Bearer"})
        storage = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        assert asyncio.run(storage.get_tokens()) is None
        assert _RESOURCE_FIELD not in _read_token_file(path)

    def test_unbound_storage_reads_bound_and_legacy_files(self, home):
        bound = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        asyncio.run(bound.set_tokens(_oauth_token("bound")))

        unbound = intellectTokenStorage("srv")
        token = asyncio.run(unbound.get_tokens())
        assert token is not None
        assert token.access_token == "bound"

    def test_unbound_storage_does_not_adopt_legacy_file(self, home):
        path = _write_token_file(
            home, {"access_token": "legacy", "token_type": "Bearer"}
        )
        token = asyncio.run(intellectTokenStorage("srv").get_tokens())
        assert token is not None
        assert token.access_token == "legacy"
        assert _RESOURCE_FIELD not in _read_token_file(path)


# ---------------------------------------------------------------------------
# has_cached_tokens is binding-aware
# ---------------------------------------------------------------------------


class TestHasCachedTokensBinding:
    def test_mismatched_tokens_do_not_count_as_cached(self, home):
        path = _write_token_file(
            home,
            {
                "access_token": "tok",
                "token_type": "Bearer",
                _RESOURCE_FIELD: "https://old.example.com/mcp",
            },
        )
        assert not intellectTokenStorage(
            "srv", server_url="https://new.example.com/mcp"
        ).has_cached_tokens()
        assert path.exists(), "has_cached_tokens must not delete mismatched tokens"
        assert intellectTokenStorage(
            "srv", server_url="https://old.example.com/mcp"
        ).has_cached_tokens()

    def test_legacy_file_does_not_count_as_cached_for_bound_storage(self, home):
        path = _write_token_file(
            home, {"access_token": "tok", "token_type": "Bearer"}
        )
        storage = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        assert storage.has_cached_tokens() is False
        assert path.exists(), "has_cached_tokens must not delete legacy files"

        # Unbound storage keeps the legacy name-only behavior.
        assert intellectTokenStorage("srv").has_cached_tokens() is True

    def test_legacy_file_with_blank_resource_field_not_cached(self, home):
        _write_token_file(
            home,
            {
                "access_token": "tok",
                "token_type": "Bearer",
                _RESOURCE_FIELD: "",
            },
        )
        storage = intellectTokenStorage(
            "srv", server_url="https://mcp.example.com/mcp"
        )
        assert storage.has_cached_tokens() is False


# ---------------------------------------------------------------------------
# Construction sites pass server_url through to storage
# ---------------------------------------------------------------------------


class TestConstructionSites:
    def test_build_oauth_auth_passes_server_url_to_storage(self, home):
        captured: dict = {}

        class _FakeProvider:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        mock_storage = MagicMock()
        mock_storage.has_cached_tokens.return_value = True

        with patch.object(mcp_oauth, "_OAUTH_AVAILABLE", True), \
             patch.object(mcp_oauth, "OAuthClientProvider", _FakeProvider), \
             patch.object(mcp_oauth, "_is_interactive", return_value=True), \
             patch.object(mcp_oauth, "_maybe_preregister_client"), \
             patch.object(
                 mcp_oauth, "intellectTokenStorage", return_value=mock_storage
             ) as storage_cls:
            mcp_oauth.build_oauth_auth(
                "notion", "https://MCP.Notion.com:443/mcp/", {}
            )

        storage_cls.assert_called_once_with(
            "notion", server_url="https://MCP.Notion.com:443/mcp/"
        )
        assert captured["storage"] is mock_storage
        # The raw URL is still forwarded to the SDK provider unmodified.
        assert captured["server_url"] == "https://MCP.Notion.com:443/mcp/"

    def test_build_oauth_auth_real_provider_storage_is_bound(self, home):
        auth = mcp_oauth.build_oauth_auth(
            "srv", "https://MCP.Example.com:443/mcp/"
        )
        assert auth is not None
        storage = auth.context.storage
        assert isinstance(storage, intellectTokenStorage)
        assert storage.server_url == "https://mcp.example.com/mcp"

    def test_manager_build_passes_entry_url_to_storage(self, home, monkeypatch):
        from tools.mcp_oauth_manager import MCPOAuthManager, reset_manager_for_tests

        reset_manager_for_tests()
        calls: list[tuple] = []
        real_storage = mcp_oauth.intellectTokenStorage

        def spy(server_name, *args, **kwargs):
            calls.append((server_name, args, kwargs))
            return real_storage(server_name, *args, **kwargs)

        monkeypatch.setattr(mcp_oauth, "intellectTokenStorage", spy)

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(
            "srv", "https://MCP.Example.com:443/mcp/", None
        )

        assert provider is not None
        assert calls == [
            ("srv", (), {"server_url": "https://MCP.Example.com:443/mcp/"})
        ]
        assert provider.context.storage.server_url == "https://mcp.example.com/mcp"


# ---------------------------------------------------------------------------
# Manager-level behavior (offline: no HTTP, prefetch stubbed)
# ---------------------------------------------------------------------------


class TestManagerUrlBinding:
    @pytest.mark.asyncio
    async def test_manager_url_change_ignores_old_tokens_without_deleting(
        self, home, caplog, no_metadata_prefetch
    ):
        from tools.mcp_oauth_manager import MCPOAuthManager, reset_manager_for_tests

        reset_manager_for_tests()

        old_storage = intellectTokenStorage(
            "srv", server_url="https://old.example.com/mcp"
        )
        await old_storage.set_tokens(
            _oauth_token("OLD", expires_in=3600, refresh_token="OLD_REF")
        )
        path = _token_path(home)
        before = path.read_text(encoding="utf-8")

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(
            "srv", "https://new.example.com/mcp", None
        )
        assert provider is not None
        assert provider.context.storage.server_url == "https://new.example.com/mcp"

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            await provider._initialize()

        assert provider.context.current_tokens is None
        assert "does not match" in caplog.text
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before

        # Pointing the same server name back at the old URL recovers the
        # preserved token — proof the file was not deleted on mismatch.
        old_provider = MCPOAuthManager().get_or_build_provider(
            "srv", "https://old.example.com/mcp", None
        )
        await old_provider._initialize()
        assert old_provider.context.current_tokens is not None
        assert old_provider.context.current_tokens.access_token == "OLD"

    @pytest.mark.asyncio
    async def test_manager_legacy_token_not_loaded_without_binding(
        self, home, no_metadata_prefetch, caplog
    ):
        from tools.mcp_oauth_manager import MCPOAuthManager, reset_manager_for_tests

        reset_manager_for_tests()
        path = _write_token_file(
            home,
            {
                "access_token": "LEGACY",
                "token_type": "Bearer",
                "expires_in": 3600,
                "expires_at": time.time() + 3600,
                "refresh_token": "LEGACY_REF",
            },
        )
        before = path.read_text(encoding="utf-8")
        assert _RESOURCE_FIELD not in _read_token_file(path)

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(
            "srv", "https://mcp.example.com/mcp", None
        )
        assert provider is not None

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            await provider._initialize()

        assert provider.context.current_tokens is None
        assert "binding missing" in caplog.text
        # File preserved verbatim and never adopted.
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_token_file(path)
