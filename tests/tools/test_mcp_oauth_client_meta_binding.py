"""Tests for R-02 residual: MCP OAuth client-info / metadata URL binding.

The token file was already bound to the configured server URL (see
``test_mcp_oauth_resource_binding.py``). ``.client.json`` and ``.meta.json``
are keyed by server *name* too: repointing a server name at a different URL
must not reuse a client registration or authorization-server metadata issued
for the old endpoint. ``intellectTokenStorage`` now records ``intellect_resource``
in all three files and ignores mismatched files (warning, file preserved).
Legacy files without a binding are **not adopted** by a bound storage — they
are treated as absent and left untouched, forcing re-authorization; unbound
storages (``server_url=None``) keep the legacy read behavior.

All tests are offline and use ``tmp_path`` as INTELLECT_HOME.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import pytest
from pydantic import AnyUrl

import tools.mcp_oauth as mcp_oauth
from tools.mcp_oauth import _RESOURCE_FIELD, intellectTokenStorage


pytest.importorskip("mcp.client.auth.oauth2", reason="MCP SDK 1.26.0+ required")

from mcp.shared.auth import (  # noqa: E402
    OAuthClientInformationFull,
    OAuthMetadata,
)


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


SRV = "srv"
OLD_URL = "https://old.example.com/mcp"
NEW_URL = "https://new.example.com/mcp"
CANONICAL_URL = "https://mcp.example.com/mcp"


def _client_path(home, server_name: str = SRV):
    return home / "mcp-tokens" / f"{server_name}.client.json"


def _meta_path(home, server_name: str = SRV):
    return home / "mcp-tokens" / f"{server_name}.meta.json"


def _write_json_file(path, payload, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _read_json_file(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _client_info(client_id: str = "client-123", secret: str = "s3cret"):
    return OAuthClientInformationFull(
        client_id=client_id,
        client_secret=secret,
        redirect_uris=[AnyUrl("http://127.0.0.1:12345/callback")],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )


def _metadata(token_endpoint: str = "https://auth.example.com/token"):
    return OAuthMetadata(
        issuer="https://auth.example.com",
        authorization_endpoint="https://auth.example.com/authorize",
        token_endpoint=token_endpoint,
    )


def _raw_client_payload(client_id: str = "legacy-client") -> dict:
    return {
        "client_id": client_id,
        "client_secret": "legacy-secret",
        "redirect_uris": ["http://127.0.0.1:12345/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def _raw_meta_payload(token_endpoint: str = "https://legacy.example.com/token") -> dict:
    return {
        "issuer": "https://legacy.example.com",
        "authorization_endpoint": "https://legacy.example.com/authorize",
        "token_endpoint": token_endpoint,
    }


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Isolated INTELLECT_HOME so files never touch ~/.intellect."""
    monkeypatch.setenv("INTELLECT_HOME", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------------------
# .client.json binding: writes
# ---------------------------------------------------------------------------


class TestClientInfoWrites:
    def test_set_client_info_writes_normalized_resource(self, home):
        storage = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.com:443/mcp/"
        )
        asyncio.run(storage.set_client_info(_client_info()))

        data = _read_json_file(_client_path(home))
        assert data[_RESOURCE_FIELD] == CANONICAL_URL
        assert data["client_id"] == "client-123"
        assert data["client_secret"] == "s3cret"

    def test_set_client_info_accepts_resource_alias(self, home):
        storage = intellectTokenStorage(SRV, resource="https://MCP.Example.com/mcp/")
        asyncio.run(storage.set_client_info(_client_info()))
        data = _read_json_file(_client_path(home))
        assert data[_RESOURCE_FIELD] == CANONICAL_URL

    def test_unbound_set_client_info_keeps_legacy_format(self, home):
        storage = intellectTokenStorage(SRV)
        asyncio.run(storage.set_client_info(_client_info()))
        data = _read_json_file(_client_path(home))
        assert data["client_id"] == "client-123"
        assert _RESOURCE_FIELD not in data


# ---------------------------------------------------------------------------
# .client.json binding: reads
# ---------------------------------------------------------------------------


class TestClientInfoReads:
    def test_same_url_returns_client_info_without_rewriting(self, home):
        writer = intellectTokenStorage(SRV, server_url=CANONICAL_URL)
        asyncio.run(writer.set_client_info(_client_info()))
        path = _client_path(home)
        before = path.read_text(encoding="utf-8")
        stale = time.time() - 100
        os.utime(path, (stale, stale))
        mtime_before = path.stat().st_mtime_ns

        # Cosmetically different spelling of the same URL must match.
        reader = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.COM:443/mcp/"
        )
        client = asyncio.run(reader.get_client_info())

        assert client is not None
        assert client.client_id == "client-123"
        assert client.client_secret == "s3cret"
        assert path.read_text(encoding="utf-8") == before
        assert path.stat().st_mtime_ns == mtime_before

    def test_stored_resource_is_normalized_before_comparison(self, home):
        path = _write_json_file(
            _client_path(home),
            {
                **_raw_client_payload("normalized-client"),
                _RESOURCE_FIELD: "https://MCP.Example.COM:443/mcp/",
            },
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        client = asyncio.run(storage.get_client_info())

        assert client is not None
        assert client.client_id == "normalized-client"
        # Matching (even unnormalized) binding must not trigger a rewrite.
        assert path.read_text(encoding="utf-8") == before

    def test_mismatched_url_ignores_client_info_warns_and_keeps_file(
        self, home, caplog
    ):
        path = _write_json_file(
            _client_path(home),
            {**_raw_client_payload("old-client"), _RESOURCE_FIELD: OLD_URL},
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=NEW_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            client = asyncio.run(storage.get_client_info())

        assert client is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "a client-info URL mismatch must log a warning"
        text = " ".join(r.getMessage() for r in warnings)
        assert OLD_URL in text
        assert NEW_URL in text
        assert "does not match" in text

        # File is neither deleted nor rewritten; restoring the old URL
        # recovers the registration.
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        restored = intellectTokenStorage(SRV, server_url=OLD_URL)
        restored_client = asyncio.run(restored.get_client_info())
        assert restored_client is not None
        assert restored_client.client_id == "old-client"

    def test_legacy_client_info_not_adopted_and_preserved(
        self, home, caplog
    ):
        stale = time.time() - 500
        path = _write_json_file(
            _client_path(home), _raw_client_payload("legacy-client"), mtime=stale
        )
        before = path.read_text(encoding="utf-8")
        mtime_before = path.stat().st_mtime_ns
        storage = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.com:443/mcp/"
        )

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            client = asyncio.run(storage.get_client_info())

        assert client is None
        assert "binding missing" in caplog.text
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_json_file(path)
        assert path.stat().st_mtime_ns == mtime_before

    def test_corrupt_client_info_is_not_adopted(self, home, caplog):
        path = _write_json_file(
            _client_path(home),
            {"not_a_client": True, _RESOURCE_FIELD: CANONICAL_URL},
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            client = asyncio.run(storage.get_client_info())

        assert client is None
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        assert "Corrupt client info" in caplog.text

    def test_non_object_client_json_returns_none_without_rewriting(
        self, home, caplog
    ):
        path = _write_json_file(_client_path(home), [1, 2, 3])
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            assert asyncio.run(storage.get_client_info()) is None

        assert path.read_text(encoding="utf-8") == before
        assert "expected a JSON object" in caplog.text

    def test_legacy_client_info_read_never_writes(
        self, home, monkeypatch
    ):
        path = _write_json_file(_client_path(home), _raw_client_payload("legacy"))
        before = path.read_text(encoding="utf-8")

        def boom(*args, **kwargs):
            raise AssertionError("legacy read must not attempt an adoption write")

        monkeypatch.setattr(mcp_oauth, "_write_json", boom)
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        assert asyncio.run(storage.get_client_info()) is None
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_json_file(path)

    def test_unbound_storage_reads_bound_and_legacy_client_info(self, home):
        bound = intellectTokenStorage(SRV, server_url=CANONICAL_URL)
        asyncio.run(bound.set_client_info(_client_info("bound-client")))
        unbound = intellectTokenStorage(SRV)
        client = asyncio.run(unbound.get_client_info())
        assert client is not None
        assert client.client_id == "bound-client"

        legacy_path = _client_path(home)
        _write_json_file(legacy_path, _raw_client_payload("legacy-client"))
        legacy_before = legacy_path.read_text(encoding="utf-8")
        legacy = asyncio.run(unbound.get_client_info())
        assert legacy is not None
        assert legacy.client_id == "legacy-client"
        # Unbound storages must never adopt (no resource written).
        assert legacy_path.read_text(encoding="utf-8") == legacy_before
        assert _RESOURCE_FIELD not in _read_json_file(legacy_path)


# ---------------------------------------------------------------------------
# .meta.json binding: writes
# ---------------------------------------------------------------------------


class TestOAuthMetadataWrites:
    def test_save_oauth_metadata_writes_normalized_resource(self, home):
        storage = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.com:443/mcp/"
        )
        storage.save_oauth_metadata(_metadata())

        data = _read_json_file(_meta_path(home))
        assert data[_RESOURCE_FIELD] == CANONICAL_URL
        assert data["issuer"] == "https://auth.example.com"
        assert data["authorization_endpoint"] == (
            "https://auth.example.com/authorize"
        )
        assert data["token_endpoint"] == "https://auth.example.com/token"

    def test_save_oauth_metadata_accepts_resource_alias(self, home):
        storage = intellectTokenStorage(SRV, resource="https://MCP.Example.com/mcp/")
        storage.save_oauth_metadata(_metadata())
        data = _read_json_file(_meta_path(home))
        assert data[_RESOURCE_FIELD] == CANONICAL_URL

    def test_unbound_save_oauth_metadata_keeps_legacy_format(self, home):
        storage = intellectTokenStorage(SRV)
        storage.save_oauth_metadata(_metadata())
        data = _read_json_file(_meta_path(home))
        assert data["token_endpoint"] == "https://auth.example.com/token"
        assert _RESOURCE_FIELD not in data


# ---------------------------------------------------------------------------
# .meta.json binding: reads
# ---------------------------------------------------------------------------


class TestOAuthMetadataReads:
    def test_same_url_returns_metadata_without_rewriting(self, home):
        writer = intellectTokenStorage(SRV, server_url=CANONICAL_URL)
        writer.save_oauth_metadata(_metadata())
        path = _meta_path(home)
        before = path.read_text(encoding="utf-8")
        stale = time.time() - 100
        os.utime(path, (stale, stale))
        mtime_before = path.stat().st_mtime_ns

        reader = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.COM:443/mcp/"
        )
        meta = reader.load_oauth_metadata()

        assert meta is not None
        assert str(meta.token_endpoint) == "https://auth.example.com/token"
        assert path.read_text(encoding="utf-8") == before
        assert path.stat().st_mtime_ns == mtime_before

    def test_stored_resource_is_normalized_before_comparison(self, home):
        path = _write_json_file(
            _meta_path(home),
            {
                **_raw_meta_payload(),
                _RESOURCE_FIELD: "https://MCP.Example.COM:443/mcp/",
            },
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        meta = storage.load_oauth_metadata()

        assert meta is not None
        assert str(meta.token_endpoint) == "https://legacy.example.com/token"
        assert path.read_text(encoding="utf-8") == before

    def test_mismatched_url_ignores_metadata_warns_and_keeps_file(
        self, home, caplog
    ):
        path = _write_json_file(
            _meta_path(home),
            {**_raw_meta_payload("https://old.example.com/token"), _RESOURCE_FIELD: OLD_URL},
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=NEW_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            meta = storage.load_oauth_metadata()

        assert meta is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "a metadata URL mismatch must log a warning"
        text = " ".join(r.getMessage() for r in warnings)
        assert OLD_URL in text
        assert NEW_URL in text
        assert "does not match" in text

        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        restored = intellectTokenStorage(SRV, server_url=OLD_URL)
        restored_meta = restored.load_oauth_metadata()
        assert restored_meta is not None
        assert str(restored_meta.token_endpoint) == "https://old.example.com/token"

    def test_legacy_metadata_not_adopted_and_preserved(self, home, caplog):
        stale = time.time() - 500
        path = _write_json_file(
            _meta_path(home), _raw_meta_payload(), mtime=stale
        )
        before = path.read_text(encoding="utf-8")
        mtime_before = path.stat().st_mtime_ns
        storage = intellectTokenStorage(
            SRV, server_url="https://MCP.Example.com:443/mcp/"
        )

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            meta = storage.load_oauth_metadata()

        assert meta is None
        assert "binding missing" in caplog.text
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_json_file(path)
        assert path.stat().st_mtime_ns == mtime_before

    def test_corrupt_metadata_is_not_adopted(self, home, caplog):
        path = _write_json_file(
            _meta_path(home),
            {"not_metadata": True, _RESOURCE_FIELD: CANONICAL_URL},
        )
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            meta = storage.load_oauth_metadata()

        assert meta is None
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        assert "Corrupt OAuth metadata" in caplog.text

    def test_non_object_metadata_json_returns_none_without_rewriting(
        self, home, caplog
    ):
        path = _write_json_file(_meta_path(home), "not-an-object")
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            assert storage.load_oauth_metadata() is None

        assert path.read_text(encoding="utf-8") == before
        assert "expected a JSON object" in caplog.text

    def test_legacy_metadata_read_never_writes(
        self, home, monkeypatch
    ):
        path = _write_json_file(_meta_path(home), _raw_meta_payload())
        before = path.read_text(encoding="utf-8")

        def boom(*args, **kwargs):
            raise AssertionError("legacy read must not attempt an adoption write")

        monkeypatch.setattr(mcp_oauth, "_write_json", boom)
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        assert storage.load_oauth_metadata() is None
        assert path.read_text(encoding="utf-8") == before
        assert _RESOURCE_FIELD not in _read_json_file(path)

    def test_unbound_storage_reads_bound_and_legacy_metadata(self, home):
        bound = intellectTokenStorage(SRV, server_url=CANONICAL_URL)
        bound.save_oauth_metadata(_metadata())
        unbound = intellectTokenStorage(SRV)
        meta = unbound.load_oauth_metadata()
        assert meta is not None
        assert str(meta.token_endpoint) == "https://auth.example.com/token"

        legacy_path = _meta_path(home)
        _write_json_file(legacy_path, _raw_meta_payload())
        legacy_before = legacy_path.read_text(encoding="utf-8")
        legacy = unbound.load_oauth_metadata()
        assert legacy is not None
        assert str(legacy.token_endpoint) == "https://legacy.example.com/token"
        assert legacy_path.read_text(encoding="utf-8") == legacy_before
        assert _RESOURCE_FIELD not in _read_json_file(legacy_path)


# ---------------------------------------------------------------------------
# Pre-registered client direct write
# ---------------------------------------------------------------------------


class TestPreregisteredClientBinding:
    def test_build_oauth_auth_preregistration_writes_resource(self, home):
        auth = mcp_oauth.build_oauth_auth(
            SRV,
            "https://MCP.Example.com:443/mcp/",
            {"client_id": "pre-id", "client_secret": "pre-secret"},
        )
        assert auth is not None

        path = _client_path(home)
        data = _read_json_file(path)
        assert data["client_id"] == "pre-id"
        assert data["client_secret"] == "pre-secret"
        assert data[_RESOURCE_FIELD] == CANONICAL_URL

        # Matching URL can load the pre-registered client; a different URL
        # ignores it without deleting the file.
        matching = asyncio.run(
            intellectTokenStorage(SRV, server_url=CANONICAL_URL).get_client_info()
        )
        assert matching is not None
        assert matching.client_id == "pre-id"
        before = path.read_text(encoding="utf-8")
        mismatched = asyncio.run(
            intellectTokenStorage(SRV, server_url=NEW_URL).get_client_info()
        )
        assert mismatched is None
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before

    def test_preregister_unbound_storage_keeps_legacy_format(self, home):
        storage = intellectTokenStorage(SRV)
        cfg = {"client_id": "pre-id", "_resolved_port": 12345}
        client_metadata = mcp_oauth._build_client_metadata(cfg)
        mcp_oauth._maybe_preregister_client(storage, cfg, client_metadata)

        data = _read_json_file(_client_path(home))
        assert data["client_id"] == "pre-id"
        assert _RESOURCE_FIELD not in data


# ---------------------------------------------------------------------------
# Manager-level offline restoration
# ---------------------------------------------------------------------------


class TestManagerClientAndMetadataBinding:
    @pytest.mark.asyncio
    async def test_manager_ignores_legacy_unbound_client_and_metadata(
        self, home, caplog, monkeypatch
    ):
        """P1-1: bound manager load must never adopt legacy unbound files."""
        from tools.mcp_oauth_manager import (
            MCPOAuthManager,
            _intellect_PROVIDER_CLS,
        )

        async def _no_prefetch(self):
            return None

        monkeypatch.setattr(
            _intellect_PROVIDER_CLS, "_prefetch_oauth_metadata", _no_prefetch
        )
        _write_json_file(_client_path(home), _raw_client_payload("legacy"))
        _write_json_file(_meta_path(home), _raw_meta_payload())
        client_before = _client_path(home).read_text(encoding="utf-8")
        meta_before = _meta_path(home).read_text(encoding="utf-8")

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(SRV, NEW_URL, None)
        assert provider is not None
        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            await provider._initialize()

        assert provider.context.client_info is None
        assert provider.context.oauth_metadata is None
        assert _client_path(home).read_text(encoding="utf-8") == client_before
        assert _meta_path(home).read_text(encoding="utf-8") == meta_before
        assert "binding missing" in caplog.text

    @pytest.mark.asyncio
    async def test_manager_ignores_cross_url_client_and_metadata(self, home):
        from tools.mcp_oauth_manager import MCPOAuthManager

        old_storage = intellectTokenStorage(SRV, server_url=OLD_URL)
        await old_storage.set_client_info(_client_info("old-client"))
        old_storage.save_oauth_metadata(
            _metadata("https://old.example.com/token")
        )
        client_before = _client_path(home).read_text(encoding="utf-8")
        meta_before = _meta_path(home).read_text(encoding="utf-8")

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(SRV, NEW_URL, None)
        assert provider is not None
        await provider._initialize()

        assert provider.context.client_info is None
        assert provider.context.oauth_metadata is None
        assert _client_path(home).read_text(encoding="utf-8") == client_before
        assert _meta_path(home).read_text(encoding="utf-8") == meta_before

    @pytest.mark.asyncio
    async def test_manager_restores_same_url_client_and_metadata(self, home):
        from tools.mcp_oauth_manager import MCPOAuthManager

        storage = intellectTokenStorage(SRV, server_url=NEW_URL)
        await storage.set_client_info(_client_info("new-client"))
        storage.save_oauth_metadata(_metadata("https://new.example.com/token"))

        mgr = MCPOAuthManager()
        provider = mgr.get_or_build_provider(SRV, NEW_URL, None)
        assert provider is not None
        await provider._initialize()

        assert provider.context.client_info is not None
        assert provider.context.client_info.client_id == "new-client"
        assert provider.context.oauth_metadata is not None
        assert (
            str(provider.context.oauth_metadata.token_endpoint)
            == "https://new.example.com/token"
        )


# ---------------------------------------------------------------------------
# Token-file shape hardening used by _oauth_tokens_present
# ---------------------------------------------------------------------------


class TestTokenCorruptShape:
    def test_non_object_token_json_returns_none_without_rewriting(
        self, home, caplog
    ):
        path = _write_json_file(home / "mcp-tokens" / "srv.json", [1, 2, 3])
        before = path.read_text(encoding="utf-8")
        storage = intellectTokenStorage(SRV, server_url=CANONICAL_URL)

        with caplog.at_level(logging.WARNING, logger="tools.mcp_oauth"):
            token = asyncio.run(storage.get_tokens())

        assert token is None
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        assert "expected a JSON object" in caplog.text
        assert storage.has_cached_tokens() is False
