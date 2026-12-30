"""Tests for intellect_cli.mcp_catalog and intellect_cli.mcp_picker.

Manifest parsing, install/uninstall config writes, and picker plumbing
are exercised here. Anything that would actually clone a repo or
launch an MCP is mocked.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _default_mock_probe(monkeypatch):
    """By default tests run the probe-fails path so install_entry() doesn\'t
    try to talk to a real MCP server.

    Individual tests that exercise probe-success behaviour patch
    ``intellect_cli.mcp_catalog._probe_tools`` themselves.
    """
    # Patch the catalog\'s probe wrapper, not the underlying
    # mcp_config._probe_single_server (so tests stay decoupled from that
    # module\'s plumbing).
    import intellect_cli.mcp_catalog as mc

    monkeypatch.setattr(mc, "_probe_tools", lambda name, server_cfg=None: None)


@pytest.fixture
def catalog_dir(tmp_path, monkeypatch):
    """Provide an isolated optional-mcps/ directory."""
    cat = tmp_path / "optional-mcps"
    cat.mkdir()
    monkeypatch.setenv("INTELLECT_OPTIONAL_MCPS", str(cat))
    return cat


@pytest.fixture(autouse=True)
def _isolate_intellect_home(tmp_path, monkeypatch):
    """Redirect all config I/O to a temp INTELLECT_HOME."""
    hh = tmp_path / "intellect-home"
    hh.mkdir()
    monkeypatch.setenv("INTELLECT_HOME", str(hh))
    monkeypatch.setattr(
        "intellect_cli.config.get_intellect_home", lambda: hh
    )
    monkeypatch.setattr(
        "intellect_cli.config.get_config_path", lambda: hh / "config.yaml"
    )
    monkeypatch.setattr(
        "intellect_cli.config.get_env_path", lambda: hh / ".env"
    )
    # mcp_catalog grabs get_intellect_home() lazily through intellect_constants
    monkeypatch.setattr(
        "intellect_constants.get_intellect_home", lambda: hh
    )
    return hh


def _write_manifest(catalog_dir: Path, name: str, body: dict) -> Path:
    entry_dir = catalog_dir / name
    entry_dir.mkdir(exist_ok=True)
    path = entry_dir / "manifest.yaml"
    with open(path, "w") as f:
        yaml.safe_dump(body, f)
    return path


def _basic_manifest(name: str = "demo", **overrides) -> dict:
    body = {
        "manifest_version": 1,
        "name": name,
        "description": "Demo MCP",
        "source": "https://example.com",
        "transport": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "demo-mcp"],
        },
        "auth": {"type": "none"},
    }
    body.update(overrides)
    return body


def _entry(name: str):
    """Wrapper that asserts entry exists (satisfies type-checker + nicer failure msg)."""
    from intellect_cli.mcp_catalog import get_entry

    e = get_entry(name)
    assert e is not None, f"catalog entry {name!r} missing"
    return e


@pytest.fixture
def home(_isolate_intellect_home):
    """Alias for the isolated INTELLECT_HOME fixture (readable in tests)."""
    return _isolate_intellect_home


def _oauth_http_manifest(url: str = "https://mcp.example.com/sse", **extra) -> dict:
    body = _basic_manifest(
        transport={"type": "http", "url": url},
        auth={"type": "oauth"},
    )
    body.update(extra)
    return body


def _write_oauth_token(home: Path, name: str, url: str | None = None) -> Path:
    """Write a minimal (optionally URL-bound) MCP OAuth token file."""
    token_dir = home / "mcp-tokens"
    token_dir.mkdir(parents=True, exist_ok=True)
    payload = {"access_token": "tok", "token_type": "Bearer"}
    if url is not None:
        payload["intellect_resource"] = url
    path = token_dir / f"{name}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _capture_probe(monkeypatch, result):
    """Patch _probe_tools to record both the in-memory probe config and what
    was on disk at probe time."""
    import intellect_cli.mcp_catalog as mc

    seen: dict = {}

    def fake(name, server_cfg=None):
        cfg = server_cfg or {}
        seen["auth"] = cfg.get("auth")
        seen["url"] = cfg.get("url")
        seen["probe_server_cfg"] = dict(cfg)
        from intellect_cli.config import load_config

        disk_cfg = load_config().get("mcp_servers") or {}
        seen["disk_entry_during_probe"] = disk_cfg.get(name)
        seen["disk_servers_during_probe"] = dict(disk_cfg)
        return result

    monkeypatch.setattr(mc, "_probe_tools", fake)
    return seen



# ---------------------------------------------------------------------------
# Manifest parsing
# ---------------------------------------------------------------------------


class TestManifestParsing:
    def test_minimal_valid(self, catalog_dir):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_catalog import list_catalog

        entries = list_catalog()
        assert len(entries) == 1
        e = entries[0]
        assert e.name == "demo"
        assert e.transport.type == "stdio"
        assert e.transport.command == "npx"
        assert e.transport.args == ["-y", "demo-mcp"]
        assert e.auth.type == "none"
        assert e.install is None

    def test_api_key_auth(self, catalog_dir):
        body = _basic_manifest(
            auth={
                "type": "api_key",
                "env": [
                    {"name": "DEMO_KEY", "prompt": "API key", "secret": True},
                    {"name": "DEMO_URL", "prompt": "Base URL", "secret": False, "required": False},
                ],
            }
        )
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import list_catalog

        e = list_catalog()[0]
        assert e.auth.type == "api_key"
        assert len(e.auth.env) == 2
        assert e.auth.env[0].name == "DEMO_KEY"
        assert e.auth.env[0].secret is True
        assert e.auth.env[1].required is False
        assert e.auth.env[1].secret is False

    def test_install_block(self, catalog_dir):
        body = _basic_manifest(
            install={
                "type": "git",
                "url": "https://example.com/demo.git",
                "ref": "v1.0.0",
                "bootstrap": ["pip install -r requirements.txt"],
            },
            transport={
                "type": "stdio",
                "command": "${INSTALL_DIR}/.venv/bin/python",
                "args": ["${INSTALL_DIR}/server.py"],
            },
        )
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import list_catalog

        e = list_catalog()[0]
        assert e.install is not None
        assert e.install.url == "https://example.com/demo.git"
        assert e.install.ref == "v1.0.0"
        assert e.install.bootstrap == ["pip install -r requirements.txt"]

    def test_invalid_manifest_skipped(self, catalog_dir):
        # Broken: wrong manifest_version
        _write_manifest(catalog_dir, "bad", {
            "manifest_version": 99,
            "name": "bad",
            "description": "x",
            "transport": {"type": "stdio", "command": "x"},
        })
        # Good
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_catalog import list_catalog

        entries = list_catalog()
        assert [e.name for e in entries] == ["demo"]

    def test_missing_transport_command_rejected(self, catalog_dir):
        body = _basic_manifest()
        body["transport"] = {"type": "stdio"}  # no command
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import list_catalog

        assert list_catalog() == []

    def test_get_entry_strips_official_prefix(self, catalog_dir):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_catalog import get_entry

        assert get_entry("demo") is not None
        assert get_entry("official/demo") is not None
        assert get_entry("missing") is None


# ---------------------------------------------------------------------------
# Install flow
# ---------------------------------------------------------------------------


class TestInstall:
    def test_install_simple_stdio_writes_config(self, catalog_dir):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)

        cfg = load_config()
        servers = cfg["mcp_servers"]
        assert "demo" in servers
        assert servers["demo"]["command"] == "npx"
        assert servers["demo"]["args"] == ["-y", "demo-mcp"]
        assert servers["demo"]["enabled"] is True

    def test_install_with_install_dir_substitution(self, catalog_dir, tmp_path):
        body = _basic_manifest(
            install={
                "type": "git",
                "url": "https://example.com/demo.git",
                "ref": "main",
                "bootstrap": [],
            },
            transport={
                "type": "stdio",
                "command": "${INSTALL_DIR}/run.sh",
                "args": ["${INSTALL_DIR}/cfg.json"],
            },
        )
        _write_manifest(catalog_dir, "demo", body)

        # Mock the git clone — return a known directory
        fake_clone = tmp_path / "fake-clone"
        fake_clone.mkdir()

        from intellect_cli import mcp_catalog
        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        with patch.object(mcp_catalog, "_do_git_install", return_value=fake_clone):
            install_entry(_entry("demo"), enable=True)

        servers = load_config()["mcp_servers"]
        assert servers["demo"]["command"] == f"{fake_clone}/run.sh"
        assert servers["demo"]["args"] == [f"{fake_clone}/cfg.json"]

    def test_install_with_api_key_prompts_and_saves(self, catalog_dir, monkeypatch):
        body = _basic_manifest(
            auth={
                "type": "api_key",
                "env": [{"name": "DEMO_KEY", "prompt": "key", "secret": True}],
            }
        )
        _write_manifest(catalog_dir, "demo", body)

        from intellect_cli import mcp_catalog

        monkeypatch.setattr(mcp_catalog, "_prompt_input", lambda *a, **kw: "secret-val")

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import get_env_value, load_config

        install_entry(_entry("demo"), enable=True)

        assert get_env_value("DEMO_KEY") == "secret-val"
        assert "demo" in load_config()["mcp_servers"]

    def test_install_http_oauth_writes_auth_marker(self, catalog_dir, home):
        body = _oauth_http_manifest()
        _write_manifest(catalog_dir, "demo", body)
        # A token bound to the configured URL backs the auth marker.
        _write_oauth_token(home, "demo", "https://MCP.Example.com:443/sse/")

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)

        server = load_config()["mcp_servers"]["demo"]
        assert server["url"] == "https://mcp.example.com/sse"
        assert server["auth"] == "oauth"


class TestOAuthInstallAuthTiming:
    """R-02: catalog installs persist auth: oauth only with a matching token."""

    def test_probe_fail_without_token_strips_auth_marker(
        self, catalog_dir, home, capsys
    ):
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert "No OAuth token was obtained" in out
        assert "auth: oauth was not saved" in out
        assert "intellect mcp login demo" in out
        assert "Run `intellect mcp login demo` to finish OAuth" in out
        server = load_config()["mcp_servers"]["demo"]
        assert server["url"] == "https://mcp.example.com/sse"
        assert "auth" not in server

    def test_probe_success_no_tools_without_token_strips_auth_marker(
        self, catalog_dir, home, capsys, monkeypatch
    ):
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())
        seen = _capture_probe(monkeypatch, [])

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        # The probe saw auth: oauth in memory so OAuth could run, but nothing
        # was written to config.yaml during the probe (P2-7).
        assert seen["auth"] == "oauth"
        assert seen["url"] == "https://mcp.example.com/sse"
        assert seen["disk_entry_during_probe"] is None
        assert "No OAuth token was obtained" in out
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server
        assert "tools" not in server

    def test_false_success_tools_without_token_strips_auth_marker(
        self, catalog_dir, home, capsys, monkeypatch
    ):
        """Server allows anonymous tools/list → probe succeeds, no token."""
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())
        seen = _capture_probe(monkeypatch, [("alpha", "a"), ("beta", "b")])
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert seen["auth"] == "oauth"
        assert seen["disk_entry_during_probe"] is None
        assert "No OAuth token was obtained" in out
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server

    def test_probe_success_with_matching_token_keeps_auth_marker(
        self, catalog_dir, home, capsys, monkeypatch
    ):
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())
        _write_oauth_token(home, "demo", "https://mcp.example.com/sse")
        seen = _capture_probe(monkeypatch, [("alpha", "a")])
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert seen["auth"] == "oauth"
        assert seen["disk_entry_during_probe"] is None
        assert "auth: oauth was not saved" not in out
        assert "Run `intellect mcp login demo` to finish OAuth" not in out
        server = load_config()["mcp_servers"]["demo"]
        assert server["auth"] == "oauth"
        assert "tools" not in server

    def test_url_mismatched_token_strips_auth_marker_and_preserves_file(
        self, catalog_dir, home, capsys
    ):
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())
        token_path = _write_oauth_token(
            home, "demo", "https://old.example.com/sse"
        )
        before = token_path.read_text(encoding="utf-8")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert "No OAuth token was obtained" in out
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server
        assert token_path.exists()
        assert token_path.read_text(encoding="utf-8") == before

    def test_provider_mediated_oauth_keeps_auth_marker_without_token(
        self, catalog_dir, home, capsys
    ):
        """Provider-mediated entries rely on `intellect auth <provider>`."""
        body = _basic_manifest(
            transport={"type": "http", "url": "https://mcp.example.com/sse"},
            auth={"type": "oauth", "provider": "google"},
        )
        _write_manifest(catalog_dir, "demo", body)

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert "intellect auth google" in out
        assert "No OAuth token was obtained" not in out
        server = load_config()["mcp_servers"]["demo"]
        assert server["auth"] == "oauth"

    def test_login_after_stripped_install_restores_auth_marker(
        self, catalog_dir, home, capsys, monkeypatch
    ):
        """mcp install (no token) → auth stripped → mcp login → auth restored."""
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())

        from intellect_cli.config import load_config
        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        assert "auth" not in load_config()["mcp_servers"]["demo"]

        class _FakeManager:
            def remove(self, name):
                pass

        monkeypatch.setattr(
            "tools.mcp_oauth_manager.get_manager", lambda: _FakeManager()
        )
        probe_seen = {}

        def fake_probe(name, cfg):
            probe_seen["auth"] = cfg.get("auth")
            _write_oauth_token(home, name, "https://mcp.example.com/sse")
            return [("alpha", "a")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", fake_probe
        )

        from types import SimpleNamespace
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(SimpleNamespace(name="demo"))
        out = capsys.readouterr().out

        assert probe_seen["auth"] == "oauth"
        assert "Authenticated — 1 tool(s) available" in out
        assert "Saved auth: oauth for 'demo' in config." in out
        server = load_config()["mcp_servers"]["demo"]
        assert server["auth"] == "oauth"
        assert server["url"] == "https://mcp.example.com/sse"

    def test_tool_selection_exception_still_strips_unbacked_auth(
        self, catalog_dir, home, monkeypatch
    ):
        """The finally-reconcile must not leave auth: oauth on a crashed probe."""
        _write_manifest(catalog_dir, "demo", _oauth_http_manifest())
        import intellect_cli.mcp_catalog as mc
        from intellect_cli.config import load_config

        seen: dict = {}

        def boom(*args, **kwargs):
            seen["disk_during_probe"] = (
                (load_config().get("mcp_servers") or {}).get("demo")
            )
            raise RuntimeError("probe crashed")

        monkeypatch.setattr(mc, "_apply_tool_selection", boom)

        from intellect_cli.mcp_catalog import install_entry

        with pytest.raises(RuntimeError, match="probe crashed"):
            install_entry(_entry("demo"), enable=True)

        assert seen["disk_during_probe"] is None, (
            "config must not be written before/during probe"
        )
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server
        assert server["url"] == "https://mcp.example.com/sse"
        assert server["enabled"] is True

    def test_install_writes_config_exactly_once_with_consistent_auth(
        self, catalog_dir, home, monkeypatch, capsys
    ):
        """P2-7: no temporary auth: oauth file write; one final consistent write."""
        body = _oauth_http_manifest()
        body["tools"] = {"default_enabled": ["alpha"]}
        _write_manifest(catalog_dir, "demo", body)
        seen = _capture_probe(monkeypatch, [("alpha", "a"), ("beta", "b")])
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        import intellect_cli.mcp_catalog as mc
        from intellect_cli.config import load_config

        real_save = mc.save_config
        writes: list[dict] = []

        def spy_save(cfg):
            writes.append(
                {
                    "demo": (cfg.get("mcp_servers") or {}).get("demo"),
                }
            )
            real_save(cfg)

        monkeypatch.setattr(mc, "save_config", spy_save)

        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)

        assert seen["auth"] == "oauth"
        assert seen["disk_entry_during_probe"] is None
        assert len(writes) == 1, f"expected one final config write, got {writes}"
        assert writes[0]["demo"]["url"] == "https://mcp.example.com/sse"
        assert "auth" not in writes[0]["demo"]
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server
        assert server["tools"]["include"] == ["alpha"]

    def test_install_probe_failure_writes_once_without_temp_auth(
        self, catalog_dir, home, monkeypatch, capsys
    ):
        """Probe failure path keeps its save semantics but only persists once."""
        body = _oauth_http_manifest()
        body["tools"] = {"default_enabled": ["alpha", "beta"]}
        _write_manifest(catalog_dir, "demo", body)
        seen = _capture_probe(monkeypatch, None)

        import intellect_cli.mcp_catalog as mc
        from intellect_cli.config import load_config

        real_save = mc.save_config
        writes = []
        monkeypatch.setattr(
            mc, "save_config", lambda cfg: (writes.append(cfg), real_save(cfg))
        )

        from intellect_cli.mcp_catalog import install_entry

        install_entry(_entry("demo"), enable=True)
        out = capsys.readouterr().out

        assert seen["auth"] == "oauth"
        assert seen["disk_entry_during_probe"] is None
        assert "No OAuth token was obtained" in out
        assert len(writes) == 1
        server = load_config()["mcp_servers"]["demo"]
        assert "auth" not in server
        assert server["tools"]["include"] == ["alpha", "beta"]
        assert server["enabled"] is True

    def test_install_required_env_missing_raises(self, catalog_dir, monkeypatch):
        body = _basic_manifest(
            auth={
                "type": "api_key",
                "env": [{"name": "MUST", "prompt": "x", "required": True, "secret": False}],
            }
        )
        _write_manifest(catalog_dir, "demo", body)

        from intellect_cli import mcp_catalog
        from intellect_cli.mcp_catalog import install_entry, CatalogError

        # User hits enter — empty input, no default
        monkeypatch.setattr(mcp_catalog, "_prompt_input", lambda *a, **kw: "")

        with pytest.raises(CatalogError):
            install_entry(_entry("demo"), enable=True)


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


class TestUninstall:
    def test_uninstall_removes_server_block(self, catalog_dir):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_catalog import install_entry, uninstall_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        assert "demo" in load_config().get("mcp_servers", {})

        assert uninstall_entry("demo") is True
        assert "demo" not in load_config().get("mcp_servers", {})

    def test_uninstall_missing_returns_false(self):
        from intellect_cli.mcp_catalog import uninstall_entry

        assert uninstall_entry("nonexistent") is False

    def test_uninstall_removes_oauth_token_client_meta(self, catalog_dir, home):
        from intellect_cli.config import load_config, save_config
        from intellect_cli.mcp_catalog import uninstall_entry

        url = "https://mcp.example.com/sse"
        cfg = load_config()
        cfg.setdefault("mcp_servers", {})["demo"] = {
            "url": url,
            "auth": "oauth",
            "enabled": True,
        }
        save_config(cfg)
        token_dir = home / "mcp-tokens"
        token_dir.mkdir(parents=True, exist_ok=True)
        files = {
            "tokens": token_dir / "demo.json",
            "client": token_dir / "demo.client.json",
            "meta": token_dir / "demo.meta.json",
        }
        for path in files.values():
            path.write_text(
                json.dumps(
                    {"access_token": "tok", "intellect_resource": url}
                ),
                encoding="utf-8",
            )
        # Another server's credentials must remain untouched.
        other = token_dir / "other.json"
        other.write_text(
            json.dumps({"access_token": "other", "intellect_resource": "https://other.example.com/mcp"}),
            encoding="utf-8",
        )

        assert uninstall_entry("demo", purge_install_dir=False) is True

        assert "demo" not in load_config().get("mcp_servers", {})
        for path in files.values():
            assert not path.exists(), f"{path} should have been removed"
        assert other.exists(), "unrelated server credentials were deleted"

    def test_uninstall_preserves_credentials_bound_to_other_url(
        self, catalog_dir, home
    ):
        from intellect_cli.config import load_config, save_config
        from intellect_cli.mcp_catalog import uninstall_entry

        cfg = load_config()
        cfg.setdefault("mcp_servers", {})["demo"] = {
            "url": "https://new.example.com/sse",
            "auth": "oauth",
        }
        save_config(cfg)
        token_dir = home / "mcp-tokens"
        token_dir.mkdir(parents=True, exist_ok=True)
        token_file = token_dir / "demo.json"
        token_file.write_text(
            json.dumps(
                {
                    "access_token": "old",
                    "intellect_resource": "https://old.example.com/sse",
                }
            ),
            encoding="utf-8",
        )

        assert uninstall_entry("demo", purge_install_dir=False) is True
        assert "demo" not in load_config().get("mcp_servers", {})
        assert token_file.exists(), "credential bound to a different URL was deleted"

    def test_uninstall_preserves_shared_credential_file_on_name_collision(
        self, catalog_dir, home
    ):
        from intellect_cli.config import load_config, save_config
        from intellect_cli.mcp_catalog import uninstall_entry

        cfg = load_config()
        cfg.setdefault("mcp_servers", {})["a.b"] = {
            "url": "https://a.example.com/mcp",
        }
        cfg["mcp_servers"]["a_b"] = {
            "url": "https://b.example.com/mcp",
        }
        save_config(cfg)
        token_dir = home / "mcp-tokens"
        token_dir.mkdir(parents=True, exist_ok=True)
        shared = token_dir / "a_b.json"
        shared.write_text(
            json.dumps(
                {"access_token": "b", "intellect_resource": "https://b.example.com/mcp"}
            ),
            encoding="utf-8",
        )

        assert uninstall_entry("a.b", purge_install_dir=False) is True
        assert "a.b" not in load_config().get("mcp_servers", {})
        assert "a_b" in load_config().get("mcp_servers", {})
        assert shared.exists(), "shared credential file for colliding server was deleted"


# ---------------------------------------------------------------------------
# Picker (non-TTY paths only — interactive curses is integration-tested)
# ---------------------------------------------------------------------------


class TestPicker:
    def test_show_catalog_empty(self, catalog_dir, capsys):
        from intellect_cli.mcp_picker import show_catalog

        show_catalog()
        out = capsys.readouterr().out
        assert "No MCPs in the catalog or configured" in out

    def test_show_catalog_lists_entry(self, catalog_dir, capsys):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_picker import show_catalog

        show_catalog()
        out = capsys.readouterr().out
        assert "demo" in out
        assert "available" in out

    def test_install_by_name_unknown(self, catalog_dir, capsys):
        from intellect_cli.mcp_picker import install_by_name

        rc = install_by_name("nope")
        assert rc == 1
        assert "not in the catalog" in capsys.readouterr().out

    def test_install_by_name_success(self, catalog_dir):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        from intellect_cli.mcp_picker import install_by_name
        from intellect_cli.config import load_config

        rc = install_by_name("demo")
        assert rc == 0
        assert "demo" in load_config().get("mcp_servers", {})

    def test_run_picker_non_tty_falls_back(self, catalog_dir, capsys, monkeypatch):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        # Force isatty false
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)
        from intellect_cli.mcp_picker import run_picker

        run_picker()
        out = capsys.readouterr().out
        assert "MCP Catalog + configured servers" in out


# ---------------------------------------------------------------------------
# Shipped catalog (sanity: every manifest in the repo's optional-mcps/ parses)
# ---------------------------------------------------------------------------


class TestToolSelection:
    def _make_probed(self, *names):
        """Return a list of (tool_name, description) tuples for mocking."""
        return [(n, f"description of {n}") for n in names]

    def test_probe_fail_no_default_writes_no_filter(self, catalog_dir):
        body = _basic_manifest()
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        # No tools.include => all tools active when reachable
        assert "tools" not in server, server

    def test_probe_fail_with_default_applies_directly(self, catalog_dir):
        body = _basic_manifest(
            tools={"default_enabled": ["a", "b", "c"]},
        )
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        assert server["tools"]["include"] == ["a", "b", "c"]

    def test_probe_success_non_tty_with_default_filters_to_default(
        self, catalog_dir, monkeypatch
    ):
        body = _basic_manifest(
            tools={"default_enabled": ["alpha", "gamma"]},
        )
        _write_manifest(catalog_dir, "demo", body)
        import intellect_cli.mcp_catalog as mc

        probed = self._make_probed("alpha", "beta", "gamma", "delta")
        monkeypatch.setattr(mc, "_probe_tools", lambda name, server_cfg=None: probed)
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        # Only the manifest defaults that actually exist on the server
        assert server["tools"]["include"] == ["alpha", "gamma"]

    def test_probe_success_non_tty_no_default_clears_filter(
        self, catalog_dir, monkeypatch
    ):
        _write_manifest(catalog_dir, "demo", _basic_manifest())
        import intellect_cli.mcp_catalog as mc

        probed = self._make_probed("x", "y")
        monkeypatch.setattr(mc, "_probe_tools", lambda name, server_cfg=None: probed)
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        assert "tools" not in server

    def test_default_enabled_filters_out_unknown_tool_names(
        self, catalog_dir, monkeypatch
    ):
        """If manifest names a tool the server doesn\'t actually expose, it
        silently drops out — never written into tools.include."""
        body = _basic_manifest(
            tools={"default_enabled": ["real", "ghost"]},
        )
        _write_manifest(catalog_dir, "demo", body)
        import intellect_cli.mcp_catalog as mc

        probed = self._make_probed("real", "other")
        monkeypatch.setattr(mc, "_probe_tools", lambda name, server_cfg=None: probed)
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config

        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        assert server["tools"]["include"] == ["real"]

    def test_reinstall_preserves_prior_user_selection(
        self, catalog_dir, monkeypatch
    ):
        """Second install of the same entry uses the user\'s prior
        tools.include as the pre-check, NOT the manifest default."""
        body = _basic_manifest(
            tools={"default_enabled": ["alpha"]},
        )
        _write_manifest(catalog_dir, "demo", body)

        import intellect_cli.mcp_catalog as mc
        probed = self._make_probed("alpha", "beta", "gamma")
        monkeypatch.setattr(mc, "_probe_tools", lambda name, server_cfg=None: probed)
        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)

        from intellect_cli.mcp_catalog import install_entry
        from intellect_cli.config import load_config, save_config

        # First install
        install_entry(_entry("demo"), enable=True)
        # Simulate user opening configure and choosing beta+gamma
        cfg = load_config()
        cfg["mcp_servers"]["demo"]["tools"]["include"] = ["beta", "gamma"]
        save_config(cfg)

        # Reinstall (non-TTY honors prior_selection over manifest default)
        install_entry(_entry("demo"), enable=True)
        server = load_config()["mcp_servers"]["demo"]
        assert server["tools"]["include"] == ["beta", "gamma"], server

    def test_manifest_invalid_default_enabled_rejected(self, catalog_dir):
        body = _basic_manifest()
        body["tools"] = {"default_enabled": "not a list"}
        _write_manifest(catalog_dir, "demo", body)
        from intellect_cli.mcp_catalog import list_catalog

        # Invalid manifests are silently skipped at list_catalog level
        assert list_catalog() == []




# ---------------------------------------------------------------------------
# Forward-compat / diagnostics
# ---------------------------------------------------------------------------


class TestCatalogDiagnostics:
    def test_future_manifest_version_skipped_with_diagnostic(self, catalog_dir):
        """A manifest with a newer manifest_version is skipped, but the skip
        is reported via catalog_diagnostics so the UI can tell the user."""
        body = _basic_manifest()
        body["manifest_version"] = 999  # Future version
        _write_manifest(catalog_dir, "futuristic", body)
        # Plus one valid entry
        _write_manifest(catalog_dir, "demo", _basic_manifest())

        from intellect_cli.mcp_catalog import list_catalog, catalog_diagnostics

        entries = list_catalog()
        assert [e.name for e in entries] == ["demo"]

        diags = catalog_diagnostics()
        # At least one future_manifest diagnostic for the futuristic entry
        future = [d for d in diags if d[1] == "future_manifest"]
        assert len(future) == 1
        assert future[0][0] == "futuristic"

    def test_invalid_manifest_diagnostic(self, catalog_dir):
        body = _basic_manifest()
        body["transport"] = {"type": "unsupported"}
        _write_manifest(catalog_dir, "broken", body)

        from intellect_cli.mcp_catalog import list_catalog, catalog_diagnostics

        entries = list_catalog()
        assert entries == []
        diags = catalog_diagnostics()
        invalid = [d for d in diags if d[1] == "invalid"]
        assert len(invalid) == 1

    def test_picker_surfaces_future_manifest_warning(self, catalog_dir, capsys, monkeypatch):
        """The text-dump path should print a warning line for future-manifest
        entries so users running headless or after `intellect setup` know to update."""
        body = _basic_manifest()
        body["manifest_version"] = 999
        _write_manifest(catalog_dir, "futuristic", body)
        _write_manifest(catalog_dir, "demo", _basic_manifest())

        import sys as _sys
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: False)
        from intellect_cli.mcp_picker import show_catalog

        show_catalog()
        out = capsys.readouterr().out
        assert "futuristic" in out
        assert "requires a newer Intellect" in out


# ---------------------------------------------------------------------------
# Picker — custom (non-catalog) MCP rows
# ---------------------------------------------------------------------------


class TestCustomMcpRows:
    def test_custom_mcp_shown_alongside_catalog(self, catalog_dir, capsys):
        """Servers in mcp_servers that aren't in the catalog show up in the
        picker text dump with a 'custom' status."""
        _write_manifest(catalog_dir, "demo", _basic_manifest())

        from intellect_cli.config import load_config, save_config
        cfg = load_config()
        cfg.setdefault("mcp_servers", {})["my-custom"] = {
            "command": "npx",
            "args": ["-y", "my-custom-mcp"],
            "enabled": True,
        }
        save_config(cfg)

        from intellect_cli.mcp_picker import show_catalog
        show_catalog()
        out = capsys.readouterr().out
        assert "demo" in out
        assert "my-custom" in out
        assert "custom" in out  # The status badge

    def test_custom_mcp_only_no_catalog(self, catalog_dir, capsys):
        """If the catalog is empty but the user has custom MCPs, they\'re
        still visible — the picker is the unified surface."""
        from intellect_cli.config import load_config, save_config
        cfg = load_config()
        cfg.setdefault("mcp_servers", {})["my-custom"] = {
            "url": "https://mcp.example.com",
            "enabled": False,
        }
        save_config(cfg)

        from intellect_cli.mcp_picker import show_catalog
        show_catalog()
        out = capsys.readouterr().out
        assert "my-custom" in out


# ---------------------------------------------------------------------------
# Git install — SHA ref detection
# ---------------------------------------------------------------------------


class TestGitInstallShaRef:
    def test_sha_ref_skips_branch_attempt(self, catalog_dir, monkeypatch, tmp_path):
        """When install.ref is a SHA-shaped hex string, _do_git_install
        skips the `git clone --branch <ref>` attempt (which would always fail
        noisily for SHAs) and goes straight to clone + checkout."""
        body = _basic_manifest(
            install={
                "type": "git",
                "url": "https://example.com/x.git",
                "ref": "abc1234567890abcdef1234567890abcdef12345",  # 40-char SHA
                "bootstrap": [],
            },
            transport={
                "type": "stdio",
                "command": "${INSTALL_DIR}/run.sh",
                "args": [],
            },
        )
        _write_manifest(catalog_dir, "demo", body)

        from intellect_cli import mcp_catalog
        from intellect_cli.mcp_catalog import _do_git_install

        calls = []

        class _FakeProc:
            def __init__(self, returncode):
                self.returncode = returncode

        def fake_run(argv, *args, **kwargs):
            calls.append(list(argv))
            # Make every command succeed
            return _FakeProc(returncode=0)

        monkeypatch.setattr(mcp_catalog.subprocess, "run", fake_run)
        monkeypatch.setattr(mcp_catalog.shutil, "which", lambda x: "/usr/bin/git")

        from intellect_cli.mcp_catalog import get_entry
        entry = get_entry("demo")
        assert entry is not None
        _do_git_install(entry)

        # Should have called clone (no --branch) then checkout — NOT clone --branch
        branch_attempts = [c for c in calls if "--branch" in c]
        assert branch_attempts == [], (
            "SHA refs must NOT trigger a --branch clone attempt — that would "
            "always fail noisily before falling back. Calls were: " + repr(calls)
        )
        # Confirm we DID do plain clone + checkout
        clone_calls = [c for c in calls if "clone" in c and "--branch" not in c]
        checkout_calls = [c for c in calls if "checkout" in c]
        assert len(clone_calls) == 1, calls
        assert len(checkout_calls) == 1, calls

    def test_branch_ref_uses_branch_clone(self, catalog_dir, monkeypatch):
        """When install.ref is a branch/tag (not SHA-shaped), the fast
        `git clone --depth 1 --branch <ref>` path is used."""
        body = _basic_manifest(
            install={
                "type": "git",
                "url": "https://example.com/x.git",
                "ref": "v1.0.0",  # Tag-shaped
                "bootstrap": [],
            },
            transport={
                "type": "stdio",
                "command": "${INSTALL_DIR}/run.sh",
                "args": [],
            },
        )
        _write_manifest(catalog_dir, "demo", body)

        from intellect_cli import mcp_catalog
        from intellect_cli.mcp_catalog import _do_git_install, get_entry

        calls = []

        class _FakeProc:
            def __init__(self, returncode):
                self.returncode = returncode

        def fake_run(argv, *args, **kwargs):
            calls.append(list(argv))
            return _FakeProc(returncode=0)

        monkeypatch.setattr(mcp_catalog.subprocess, "run", fake_run)
        monkeypatch.setattr(mcp_catalog.shutil, "which", lambda x: "/usr/bin/git")

        _do_git_install(get_entry("demo"))
        branch_attempts = [c for c in calls if "--branch" in c]
        assert len(branch_attempts) == 1, calls


# ---------------------------------------------------------------------------
# Existing tools_config converged to tools.include
# ---------------------------------------------------------------------------


class TestToolsConfigIncludeMode:
    def test_configure_mcp_writes_include_not_exclude(self, monkeypatch, tmp_path):
        """`_configure_mcp_tools_interactive` in tools_config.py must write
        `tools.include` (whitelist), matching the rest of the codebase. The
        old behavior wrote `tools.exclude`, which produced inconsistent
        on-disk shapes depending on which UI the user used last."""
        # Build a minimal mcp_servers config + mock probe + checklist
        cfg = {
            "_config_version": 23,
            "mcp_servers": {
                "demo": {
                    "command": "npx",
                    "args": ["-y", "demo-mcp"],
                    "enabled": True,
                }
            },
        }

        import intellect_cli.tools_config as tc
        # Mock the probe to return three tools
        monkeypatch.setattr(
            "tools.mcp_tool.probe_mcp_server_tools",
            lambda: {"demo": [("a", "desc"), ("b", "desc"), ("c", "desc")]},
        )
        # Mock the checklist to return just the first tool
        monkeypatch.setattr(
            "intellect_cli.curses_ui.curses_checklist",
            lambda title, labels, pre_selected, **kw: {0},
        )
        # Mock save_config so we can inspect the write
        saved = {}

        def fake_save(config):
            saved.update(config)

        monkeypatch.setattr(tc, "save_config", fake_save)

        tc._configure_mcp_tools_interactive(cfg)

        # Must have written include, not exclude
        srv = saved["mcp_servers"]["demo"]["tools"]
        assert srv.get("include") == ["a"], srv
        assert "exclude" not in srv, srv


class TestShippedCatalog:
    def test_all_shipped_manifests_parse(self, monkeypatch):
        """Every manifest in optional-mcps/ must parse cleanly.

        This is a contract test — CI will fail if a PR adds a malformed
        manifest. Intentionally NOT a snapshot of catalog names (those are
        expected to change as PRs land).
        """
        # Use the actual repo's optional-mcps directory (no INTELLECT_OPTIONAL_MCPS
        # override) so this test catches real manifests.
        monkeypatch.delenv("INTELLECT_OPTIONAL_MCPS", raising=False)
        from intellect_cli.mcp_catalog import _catalog_root, _parse_manifest

        root = _catalog_root()
        if not root.exists():
            pytest.skip("optional-mcps/ not present in this checkout")

        manifests = list(root.glob("*/manifest.yaml"))
        # Don't assert minimum count — change-detector test rule. Just parse
        # whatever exists.
        for m in manifests:
            entry = _parse_manifest(m)
            assert entry.name
            assert entry.description
            assert entry.transport.type in ("stdio", "http")
