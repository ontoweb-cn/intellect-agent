"""
Tests for intellect_cli.mcp_config — ``intellect mcp`` subcommands.

These tests mock the MCP server connection layer so they run without
any actual MCP servers or API keys.
"""

import argparse
import json
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _isolate_config(tmp_path, monkeypatch):
    """Redirect all config I/O to a temp directory."""
    monkeypatch.setenv("INTELLECT_HOME", str(tmp_path))
    monkeypatch.setattr(
        "intellect_cli.config.get_intellect_home", lambda: tmp_path
    )
    config_path = tmp_path / "config.yaml"
    env_path = tmp_path / ".env"
    monkeypatch.setattr(
        "intellect_cli.config.get_config_path", lambda: config_path
    )
    monkeypatch.setattr(
        "intellect_cli.config.get_env_path", lambda: env_path
    )
    return tmp_path


def _make_args(**kwargs):
    """Build a minimal argparse.Namespace."""
    defaults = {
        "name": "test-server",
        "url": None,
        "mcp_command": None,
        "args": None,
        "auth": None,
        "preset": None,
        "env": None,
        "mcp_action": None,
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


def _seed_config(tmp_path: Path, mcp_servers: dict):
    """Write a config.yaml with the given mcp_servers."""
    import yaml

    config = {"mcp_servers": mcp_servers, "_config_version": 9}
    config_path = tmp_path / "config.yaml"
    with open(config_path, "w") as f:
        yaml.safe_dump(config, f)


def _write_oauth_token_file(
    tmp_path: Path,
    name: str = "srv",
    url: str | None = None,
    access_token: str = "tok",
) -> Path:
    """Create a (possibly URL-bound) MCP OAuth token file under tmp_path."""
    token_dir = tmp_path / "mcp-tokens"
    token_dir.mkdir(parents=True, exist_ok=True)
    payload = {"access_token": access_token, "token_type": "Bearer"}
    if url is not None:
        payload["intellect_resource"] = url
    path = token_dir / f"{name}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _read_token_resource(path: Path):
    return json.loads(path.read_text(encoding="utf-8")).get("intellect_resource")


class FakeOAuthManager:
    """Stand-in for the process-wide MCPOAuthManager in CLI tests."""

    def __init__(self, provider=True):
        self.provider = provider
        self.calls = []
        self.removed = []

    def get_or_build_provider(self, name, url, oauth_config=None):
        self.calls.append((name, url, oauth_config))
        return object() if self.provider else None

    def remove(self, name, **kwargs):
        self.removed.append(name)
        self.remove_kwargs = kwargs


class FakeTool:
    """Mimics an MCP tool object returned by the SDK."""

    def __init__(self, name: str, description: str = ""):
        self.name = name
        self.description = description


# ---------------------------------------------------------------------------
# Tests: cmd_mcp_list
# ---------------------------------------------------------------------------

class TestMcpList:
    def test_list_empty_config(self, tmp_path, capsys):
        from intellect_cli.mcp_config import cmd_mcp_list

        cmd_mcp_list()
        out = capsys.readouterr().out
        assert "No MCP servers configured" in out

    def test_list_with_servers(self, tmp_path, capsys):
        _seed_config(tmp_path, {
            "ink": {
                "url": "https://mcp.ml.ink/mcp",
                "enabled": True,
                "tools": {"include": ["create_service", "get_service"]},
            },
            "github": {
                "command": "npx",
                "args": ["@mcp/github"],
                "enabled": False,
            },
        })
        from intellect_cli.mcp_config import cmd_mcp_list

        cmd_mcp_list()
        out = capsys.readouterr().out
        assert "ink" in out
        assert "github" in out
        assert "2 selected" in out  # ink has 2 in include
        assert "disabled" in out  # github is disabled

    def test_list_enabled_default_true(self, tmp_path, capsys):
        """Server without explicit enabled key defaults to enabled."""
        _seed_config(tmp_path, {
            "myserver": {"url": "https://example.com/mcp"},
        })
        from intellect_cli.mcp_config import cmd_mcp_list

        cmd_mcp_list()
        out = capsys.readouterr().out
        assert "myserver" in out
        assert "enabled" in out


# ---------------------------------------------------------------------------
# Tests: cmd_mcp_remove
# ---------------------------------------------------------------------------

class TestMcpRemove:
    def test_remove_existing_server(self, tmp_path, capsys, monkeypatch):
        _seed_config(tmp_path, {
            "myserver": {"url": "https://example.com/mcp"},
        })
        monkeypatch.setattr("builtins.input", lambda _: "y")
        from intellect_cli.mcp_config import cmd_mcp_remove

        cmd_mcp_remove(_make_args(name="myserver"))

        out = capsys.readouterr().out
        assert "Removed" in out

        # Verify config updated
        from intellect_cli.config import load_config

        config = load_config()
        assert "myserver" not in config.get("mcp_servers", {})

    def test_remove_nonexistent(self, tmp_path, capsys):
        _seed_config(tmp_path, {})
        from intellect_cli.mcp_config import cmd_mcp_remove

        cmd_mcp_remove(_make_args(name="ghost"))
        out = capsys.readouterr().out
        assert "not found" in out

    def test_remove_cleans_oauth_tokens(self, tmp_path, capsys, monkeypatch):
        _seed_config(tmp_path, {
            "oauth-srv": {"url": "https://example.com/mcp", "auth": "oauth"},
        })
        monkeypatch.setattr("builtins.input", lambda _: "y")
        # Also patch get_intellect_home in the mcp_config module namespace
        monkeypatch.setattr(
            "intellect_cli.mcp_config.get_intellect_home", lambda: tmp_path
        )

        # Create a fake token file
        token_dir = tmp_path / "mcp-tokens"
        token_dir.mkdir()
        token_file = token_dir / "oauth-srv.json"
        token_file.write_text("{}")

        from intellect_cli.mcp_config import cmd_mcp_remove

        cmd_mcp_remove(_make_args(name="oauth-srv"))
        assert not token_file.exists()

    def test_remove_preserves_shared_token_file_on_name_collision(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "a.b": {"url": "https://a.example.com/mcp", "auth": "oauth"},
            "a_b": {"url": "https://b.example.com/mcp", "auth": "oauth"},
        })
        monkeypatch.setattr("builtins.input", lambda _: "y")
        token_dir = tmp_path / "mcp-tokens"
        token_dir.mkdir()
        shared = token_dir / "a_b.json"
        shared.write_text(
            json.dumps(
                {
                    "access_token": "b",
                    "intellect_resource": "https://b.example.com/mcp",
                }
            ),
            encoding="utf-8",
        )

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_remove

        cmd_mcp_remove(_make_args(name="a.b"))

        assert "a.b" not in load_config().get("mcp_servers", {})
        assert "a_b" in load_config().get("mcp_servers", {})
        assert shared.exists(), "shared credential file for colliding server was deleted"


# ---------------------------------------------------------------------------
# Tests: cmd_mcp_add
# ---------------------------------------------------------------------------

class TestMcpAdd:
    def test_add_no_transport(self, capsys):
        """Must specify --url or --command."""
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(name="bad"))
        out = capsys.readouterr().out
        assert "Must specify" in out

    def test_add_http_server_all_tools(self, tmp_path, capsys, monkeypatch):
        """Add an HTTP server, accept all tools."""
        fake_tools = [
            FakeTool("create_service", "Deploy from repo"),
            FakeTool("list_services", "List all services"),
        ]

        def mock_probe(name, config, **kw):
            return [(t.name, t.description) for t in fake_tools]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        # No auth, accept all tools
        inputs = iter(["n", ""])  # no auth needed, enable all
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(name="ink", url="https://mcp.ml.ink/mcp"))
        out = capsys.readouterr().out
        assert "Saved" in out
        assert "2/2 tools" in out

        # Verify config written
        from intellect_cli.config import load_config

        config = load_config()
        assert "ink" in config.get("mcp_servers", {})
        assert config["mcp_servers"]["ink"]["url"] == "https://mcp.ml.ink/mcp"

    def test_add_stdio_server(self, tmp_path, capsys, monkeypatch):
        """Add a stdio server."""
        fake_tools = [FakeTool("search", "Search repos")]

        def mock_probe(name, config, **kw):
            return [(t.name, t.description) for t in fake_tools]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        inputs = iter([""])  # accept all tools
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="github",
            mcp_command="npx",
            args=["@mcp/github"],
        ))
        out = capsys.readouterr().out
        assert "Saved" in out

        from intellect_cli.config import load_config

        config = load_config()
        srv = config["mcp_servers"]["github"]
        assert srv["command"] == "npx"
        assert srv["args"] == ["@mcp/github"]

    def test_add_connection_failure_save_disabled(
        self, tmp_path, capsys, monkeypatch
    ):
        """Failed connection → option to save as disabled."""

        def mock_probe_fail(name, config, **kw):
            raise ConnectionError("Connection refused")

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe_fail
        )
        inputs = iter(["n", "y"])  # no auth, yes save disabled
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(name="broken", url="https://bad.host/mcp"))
        out = capsys.readouterr().out
        assert "disabled" in out

        from intellect_cli.config import load_config

        config = load_config()
        assert config["mcp_servers"]["broken"]["enabled"] is False

    def test_add_stdio_server_with_env(self, tmp_path, capsys, monkeypatch):
        """Stdio servers can persist explicit environment variables."""
        fake_tools = [FakeTool("search", "Search repos")]

        def mock_probe(name, config, **kw):
            assert config["env"] == {
                "MY_API_KEY": "secret123",
                "DEBUG": "true",
            }
            return [(t.name, t.description) for t in fake_tools]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="github",
            mcp_command="npx",
            args=["@mcp/github"],
            env=["MY_API_KEY=secret123", "DEBUG=true"],
        ))
        out = capsys.readouterr().out
        assert "Saved" in out

        from intellect_cli.config import load_config

        config = load_config()
        srv = config["mcp_servers"]["github"]
        assert srv["env"] == {
            "MY_API_KEY": "secret123",
            "DEBUG": "true",
        }

    def test_add_stdio_server_rejects_invalid_env_name(self, capsys):
        """Invalid environment variable names are rejected up front."""
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="github",
            mcp_command="npx",
            args=["@mcp/github"],
            env=["BAD-NAME=value"],
        ))
        out = capsys.readouterr().out
        assert "Invalid --env variable name" in out

    def test_add_http_server_rejects_env_flag(self, capsys):
        """The --env flag is only valid for stdio transports."""
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="ink",
            url="https://mcp.ml.ink/mcp",
            env=["DEBUG=true"],
        ))
        out = capsys.readouterr().out
        assert "only supported for stdio MCP servers" in out

    def test_add_preset_fills_transport(self, tmp_path, capsys, monkeypatch):
        """A preset fills in command/args when no explicit transport given."""
        monkeypatch.setattr(
            "intellect_cli.mcp_config._MCP_PRESETS",
            {"testmcp": {"command": "npx", "args": ["-y", "test-mcp-server"], "display_name": "Test MCP"}},
        )
        fake_tools = [FakeTool("do_thing", "Does a thing")]

        def mock_probe(name, config, **kw):
            assert name == "myserver"
            assert config["command"] == "npx"
            assert config["args"] == ["-y", "test-mcp-server"]
            assert "env" not in config
            return [(t.name, t.description) for t in fake_tools]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.mcp_config import cmd_mcp_add
        from intellect_cli.config import read_raw_config

        cmd_mcp_add(_make_args(name="myserver", preset="testmcp"))
        out = capsys.readouterr().out
        assert "Saved" in out

        config = read_raw_config()
        srv = config["mcp_servers"]["myserver"]
        assert srv["command"] == "npx"
        assert srv["args"] == ["-y", "test-mcp-server"]
        assert "env" not in srv

    def test_preset_does_not_override_explicit_command(self, tmp_path, capsys, monkeypatch):
        """Explicit transports win over presets."""
        monkeypatch.setattr(
            "intellect_cli.mcp_config._MCP_PRESETS",
            {"testmcp": {"command": "npx", "args": ["-y", "test-mcp-server"], "display_name": "Test MCP"}},
        )
        fake_tools = [FakeTool("search", "Search repos")]

        def mock_probe(name, config, **kw):
            assert config["command"] == "uvx"
            assert config["args"] == ["custom-server"]
            assert "env" not in config
            return [(t.name, t.description) for t in fake_tools]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.mcp_config import cmd_mcp_add
        from intellect_cli.config import read_raw_config

        cmd_mcp_add(_make_args(
            name="custom",
            preset="testmcp",
            mcp_command="uvx",
            args=["custom-server"],
        ))
        out = capsys.readouterr().out
        assert "Saved" in out

        config = read_raw_config()
        srv = config["mcp_servers"]["custom"]
        assert srv["command"] == "uvx"
        assert srv["args"] == ["custom-server"]
        assert "env" not in srv

    def test_unknown_preset_rejected(self, capsys):
        """An unknown preset name is rejected with a clear error."""
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(name="foo", preset="nonexistent"))
        out = capsys.readouterr().out
        assert "Unknown MCP preset" in out


# ---------------------------------------------------------------------------
# Tests: cmd_mcp_add --auth oauth persists auth: oauth only after a token
# ---------------------------------------------------------------------------


class TestMcpAddOAuth:
    """OAuth config must not be persisted without an actual token on disk."""

    def test_add_oauth_without_token_does_not_save_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        """Probe succeeds anonymously → no token → auth: oauth not saved."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, config, **kw):
            probe_seen["auth"] = config.get("auth")
            return [("search", "Search")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        # The probe still ran with OAuth enabled so a real flow could run.
        assert probe_seen["auth"] == "oauth"
        assert fake.calls == [("srv", "https://mcp.example.com/mcp", None)]
        assert "auth: oauth was not saved" in out

        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv
        assert srv["enabled"] is True
        assert srv["url"] == "https://mcp.example.com/mcp"

    def test_add_oauth_with_matching_token_saves_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        """A token bound to the configured URL → auth: oauth is persisted."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, config, **kw):
            # Cosmetic URL differences must still match the stored binding.
            _write_oauth_token_file(
                tmp_path, name, "https://MCP.Example.com:443/mcp/"
            )
            return [("search", "Search")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert "auth: oauth was not saved" not in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["auth"] == "oauth"
        assert srv["enabled"] is True

    def test_add_oauth_with_token_for_other_url_does_not_save_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        """A token issued for a different URL cannot back auth: oauth."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, config, **kw):
            _write_oauth_token_file(
                tmp_path, name, "https://old.example.com/mcp"
            )
            return [("search", "Search")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://new.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert "auth: oauth was not saved" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv
        assert srv["enabled"] is True
        # The mismatched token file is preserved, not deleted.
        assert (tmp_path / "mcp-tokens" / "srv.json").exists()

    def test_add_oauth_probe_failure_without_token_strips_auth_when_saving(
        self, tmp_path, capsys, monkeypatch
    ):
        """Probe failed + user saves anyway → no token → auth: oauth dropped."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, config, **kw):
            probe_seen["auth"] = config.get("auth")
            raise ConnectionError("Connection refused")

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "y")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert probe_seen["auth"] == "oauth"
        assert "auth: oauth was not saved" in out
        assert "disabled" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["enabled"] is False
        assert "auth" not in srv

    def test_add_oauth_probe_failure_with_token_keeps_auth_when_saving(
        self, tmp_path, capsys, monkeypatch
    ):
        """Probe failed after auth, but a matching token exists → keep auth."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, config, **kw):
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            raise ConnectionError("tools/list failed after authorization")

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "y")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert "auth: oauth was not saved" not in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["enabled"] is False
        assert srv["auth"] == "oauth"

    def test_add_oauth_no_tools_without_token_strips_auth(
        self, tmp_path, capsys, monkeypatch
    ):
        """Probe connected but listed no tools and got no token → no auth."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: [],
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert "auth: oauth was not saved" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv

    def test_add_oauth_provider_unavailable_keeps_continue_without_auth(
        self, tmp_path, capsys, monkeypatch
    ):
        """Provider setup failure falls back to the existing non-OAuth path."""
        fake = FakeOAuthManager(provider=False)
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, config, **kw):
            probe_seen["auth"] = config.get("auth")
            return [("search", "Search")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out = capsys.readouterr().out

        assert "may not support OAuth" in out
        assert probe_seen["auth"] is None
        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv
        assert srv["enabled"] is True

    def test_add_without_token_then_login_restores_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        """mcp add strips auth → prompt to login → login restores the marker."""
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: [("a", "d")],
        )
        monkeypatch.setattr("builtins.input", lambda _: "")

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add, cmd_mcp_login

        cmd_mcp_add(_make_args(
            name="srv",
            url="https://mcp.example.com/mcp",
            auth="oauth",
        ))
        out_add = capsys.readouterr().out
        assert "auth: oauth was not saved" in out_add
        assert "auth" not in load_config()["mcp_servers"]["srv"]

        def login_probe(name, cfg):
            assert cfg.get("auth") == "oauth"
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", login_probe
        )
        cmd_mcp_login(_make_args(name="srv"))
        out_login = capsys.readouterr().out

        assert "Authenticated — 1 tool(s) available" in out_login
        assert "Saved auth: oauth for 'srv' in config." in out_login
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["auth"] == "oauth"
        assert srv["enabled"] is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://user:inline-secret@mcp.example.com/mcp",
            "https://mcp.example.com/mcp?api_key=inline-secret",
        ],
    )
    def test_add_oauth_rejects_url_with_embedded_credentials(
        self, tmp_path, capsys, monkeypatch, url
    ):
        called = []
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda *a, **kw: called.append(a) or [],
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_add

        cmd_mcp_add(_make_args(name="srv", url=url, auth="oauth"))
        out = capsys.readouterr().out

        assert called == []
        assert "embedded credentials" in out
        assert "inline-secret" not in out
        assert "srv" not in (load_config().get("mcp_servers") or {})


# ---------------------------------------------------------------------------
# Tests: cmd_mcp_test
# ---------------------------------------------------------------------------

class TestMcpTest:
    def test_test_not_found(self, tmp_path, capsys):
        _seed_config(tmp_path, {})
        from intellect_cli.mcp_config import cmd_mcp_test

        cmd_mcp_test(_make_args(name="ghost"))
        out = capsys.readouterr().out
        assert "not found" in out

    def test_test_success(self, tmp_path, capsys, monkeypatch):
        _seed_config(tmp_path, {
            "ink": {"url": "https://mcp.ml.ink/mcp"},
        })

        def mock_probe(name, config, **kw):
            return [("create_service", "Deploy"), ("list_services", "List all")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        from intellect_cli.mcp_config import cmd_mcp_test

        cmd_mcp_test(_make_args(name="ink"))
        out = capsys.readouterr().out
        assert "Connected" in out
        assert "Tools discovered: 2" in out


# ---------------------------------------------------------------------------
# Tests: env var interpolation
# ---------------------------------------------------------------------------

class TestEnvVarInterpolation:
    def test_interpolate_simple(self, monkeypatch):
        monkeypatch.setenv("MY_KEY", "secret123")
        from tools.mcp_tool import _interpolate_env_vars

        result = _interpolate_env_vars("Bearer ${MY_KEY}")
        assert result == "Bearer secret123"

    def test_interpolate_missing_var(self, monkeypatch):
        monkeypatch.delenv("MISSING_VAR", raising=False)
        from tools.mcp_tool import _interpolate_env_vars

        result = _interpolate_env_vars("Bearer ${MISSING_VAR}")
        assert result == "Bearer ${MISSING_VAR}"

    def test_interpolate_nested_dict(self, monkeypatch):
        monkeypatch.setenv("API_KEY", "abc")
        from tools.mcp_tool import _interpolate_env_vars

        result = _interpolate_env_vars({
            "url": "https://example.com",
            "headers": {"Authorization": "Bearer ${API_KEY}"},
        })
        assert result["headers"]["Authorization"] == "Bearer abc"
        assert result["url"] == "https://example.com"

    def test_interpolate_list(self, monkeypatch):
        monkeypatch.setenv("ARG1", "hello")
        from tools.mcp_tool import _interpolate_env_vars

        result = _interpolate_env_vars(["${ARG1}", "static"])
        assert result == ["hello", "static"]

    def test_interpolate_non_string(self):
        from tools.mcp_tool import _interpolate_env_vars

        assert _interpolate_env_vars(42) == 42
        assert _interpolate_env_vars(True) is True
        assert _interpolate_env_vars(None) is None


# ---------------------------------------------------------------------------
# Tests: config helpers
# ---------------------------------------------------------------------------

class TestConfigHelpers:
    def test_save_and_load_mcp_server(self, tmp_path):
        from intellect_cli.mcp_config import _save_mcp_server, _get_mcp_servers

        _save_mcp_server("mysvr", {"url": "https://example.com/mcp"})
        servers = _get_mcp_servers()
        assert "mysvr" in servers
        assert servers["mysvr"]["url"] == "https://example.com/mcp"

    def test_remove_mcp_server(self, tmp_path):
        from intellect_cli.mcp_config import (
            _save_mcp_server,
            _remove_mcp_server,
            _get_mcp_servers,
        )

        _save_mcp_server("s1", {"command": "test"})
        _save_mcp_server("s2", {"command": "test2"})
        result = _remove_mcp_server("s1")
        assert result is True
        assert "s1" not in _get_mcp_servers()
        assert "s2" in _get_mcp_servers()

    def test_remove_nonexistent(self, tmp_path):
        from intellect_cli.mcp_config import _remove_mcp_server

        assert _remove_mcp_server("ghost") is False

    def test_env_key_for_server(self):
        from intellect_cli.mcp_config import _env_key_for_server

        assert _env_key_for_server("ink") == "MCP_INK_API_KEY"
        assert _env_key_for_server("my-server") == "MCP_MY_SERVER_API_KEY"
        assert _env_key_for_server("my.server") == "MCP_MY_SERVER_API_KEY"
        assert _env_key_for_server("github/mcp") == "MCP_GITHUB_MCP_API_KEY"


# ---------------------------------------------------------------------------
# Tests: dispatcher
# ---------------------------------------------------------------------------

class TestDispatcher:
    def test_no_action_shows_list(self, tmp_path, capsys):
        from intellect_cli.mcp_config import mcp_command

        _seed_config(tmp_path, {})
        mcp_command(_make_args(mcp_action=None))
        out = capsys.readouterr().out
        assert "Commands:" in out or "No MCP servers" in out


# ---------------------------------------------------------------------------
# Tests: Task 7 consolidation — cmd_mcp_remove evicts manager cache,
# cmd_mcp_login forces re-auth
# ---------------------------------------------------------------------------


class TestMcpRemoveEvictsManager:
    def test_remove_evicts_in_memory_provider(self, tmp_path, capsys, monkeypatch):
        """After cmd_mcp_remove, the MCPOAuthManager no longer caches the provider."""
        _seed_config(tmp_path, {
            "oauth-srv": {"url": "https://example.com/mcp", "auth": "oauth"},
        })
        monkeypatch.setattr("builtins.input", lambda _: "y")
        monkeypatch.setattr(
            "intellect_cli.mcp_config.get_intellect_home", lambda: tmp_path
        )
        monkeypatch.setenv("INTELLECT_HOME", str(tmp_path))

        from tools.mcp_oauth_manager import get_manager, reset_manager_for_tests
        reset_manager_for_tests()

        mgr = get_manager()
        mgr.get_or_build_provider(
            "oauth-srv", "https://example.com/mcp", None,
        )
        assert "oauth-srv" in mgr._entries

        from intellect_cli.mcp_config import cmd_mcp_remove
        cmd_mcp_remove(_make_args(name="oauth-srv"))

        assert "oauth-srv" not in mgr._entries


class TestMcpLogin:
    def test_login_rejects_unknown_server(self, tmp_path, capsys):
        _seed_config(tmp_path, {})
        from intellect_cli.mcp_config import cmd_mcp_login
        cmd_mcp_login(_make_args(name="ghost"))
        out = capsys.readouterr().out
        assert "not found" in out

    def test_login_rejects_non_oauth_server(self, tmp_path, capsys):
        _seed_config(tmp_path, {
            "srv": {"url": "https://example.com/mcp", "auth": "header"},
        })
        from intellect_cli.mcp_config import cmd_mcp_login
        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out
        assert "not configured for OAuth" in out

    def test_login_rejects_stdio_server(self, tmp_path, capsys):
        _seed_config(tmp_path, {
            "srv": {"command": "npx", "args": ["some-server"]},
        })
        from intellect_cli.mcp_config import cmd_mcp_login
        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out
        assert "no URL" in out or "not an OAuth" in out

    def test_login_false_success_no_token(self, tmp_path, capsys, monkeypatch):
        """Probe lists tools without auth (Google Drive), but no token landed.

        The server allows tools/list without auth (DCR 400'd), so the probe
        succeeds yet no OAuth token exists. Login must NOT claim success — it
        should warn and point the user at pre-registered client_id config.
        """
        _seed_config(tmp_path, {
            "googledrive": {
                "url": "https://drivemcp.googleapis.com/mcp/v1",
                "auth": "oauth",
            },
        })
        # Probe returns tools even though auth never completed.
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: [("search_files", "d"), ("read_file_content", "d")],
        )
        # No token file is created → _oauth_tokens_present() returns False.
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="googledrive"))
        out = capsys.readouterr().out

        assert "no OAuth token was obtained" in out
        assert "Authenticated" not in out
        assert "client_id" in out

    def test_login_genuine_success_with_token(self, tmp_path, capsys, monkeypatch):
        """Probe lists tools AND a token exists → report real success."""
        _seed_config(tmp_path, {
            "realserver": {"url": "https://mcp.example.com/mcp", "auth": "oauth"},
        })
        token_dir = tmp_path / "mcp-tokens"

        # cmd_mcp_login wipes tokens before probing, then the real OAuth flow
        # writes a fresh token during the probe. Simulate that: the mocked
        # probe drops a token file, mirroring a successful authorization.
        def mock_probe(name, cfg):
            token_dir.mkdir(exist_ok=True)
            (token_dir / "realserver.json").write_text(
                '{"access_token": "x", "token_type": "Bearer", '
                '"intellect_resource": "https://mcp.example.com/mcp"}'
            )
            return [("a", "d"), ("b", "d"), ("c", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="realserver"))
        out = capsys.readouterr().out

        assert "Authenticated — 3 tool(s) available" in out
        assert "no OAuth token" not in out

    def test_login_mismatched_url_token_not_false_success(
        self, tmp_path, capsys, monkeypatch
    ):
        """A token bound to a different URL must not count as authenticated."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://new.example.com/mcp", "auth": "oauth"},
        })
        token_path = _write_oauth_token_file(
            tmp_path, "srv", "https://old.example.com/mcp"
        )
        before = token_path.read_text(encoding="utf-8")

        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        # Probe succeeds without writing a new token (e.g. server allows
        # anonymous initialize/tools-list).
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: [("search_files", "d")],
        )

        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert fake.removed == ["srv"]
        assert "no OAuth token was obtained" in out
        assert "Authenticated" not in out
        assert token_path.exists()
        assert token_path.read_text(encoding="utf-8") == before

    def test_login_matching_bound_token_reports_success(
        self, tmp_path, capsys, monkeypatch
    ):
        """A token bound to the configured URL (modulo normalization) counts."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp", "auth": "oauth"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, cfg):
            _write_oauth_token_file(
                tmp_path, name, "https://MCP.Example.com:443/mcp/"
            )
            return [("a", "d"), ("b", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "Authenticated — 2 tool(s) available" in out
        assert "no OAuth token" not in out

    def test_login_probe_writing_token_for_other_url_not_success(
        self, tmp_path, capsys, monkeypatch
    ):
        """TC-HRR-A5: probe writes URL1 token while config points at URL2."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://new.example.com/mcp", "auth": "oauth"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, cfg):
            _write_oauth_token_file(
                tmp_path, name, "https://old.example.com/mcp"
            )
            return [("search_files", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "no OAuth token was obtained" in out
        assert "Authenticated" not in out
        token_path = tmp_path / "mcp-tokens" / "srv.json"
        assert token_path.exists()
        assert _read_token_resource(token_path) == "https://old.example.com/mcp"

    def test_login_url_server_without_auth_marker_success_persists_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        """R-02 closure: a URL server without auth: oauth can complete login."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp", "enabled": True},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, cfg):
            probe_seen["auth"] = cfg.get("auth")
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return [("a", "d"), ("b", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert probe_seen["auth"] == "oauth"
        assert "Authenticated — 2 tool(s) available" in out
        assert "Saved auth: oauth for 'srv' in config." in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["auth"] == "oauth"
        assert srv["url"] == "https://mcp.example.com/mcp"
        assert srv["enabled"] is True

    def test_login_url_server_without_auth_marker_no_tools_persists_auth_oauth(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, cfg):
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return []

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "Authenticated (server reported no tools)" in out
        assert "Saved auth: oauth for 'srv' in config." in out
        assert load_config()["mcp_servers"]["srv"]["auth"] == "oauth"

    def test_login_url_server_without_auth_marker_no_token_does_not_persist(
        self, tmp_path, capsys, monkeypatch
    ):
        """False-success probe on a markerless URL server must not write auth."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp", "enabled": True},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, cfg):
            probe_seen["auth"] = cfg.get("auth")
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert probe_seen["auth"] == "oauth"
        assert "no OAuth token was obtained" in out
        assert "Authenticated" not in out
        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv

    def test_login_url_server_without_auth_marker_probe_error_does_not_persist(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        probe_seen = {}

        def mock_probe(name, cfg):
            probe_seen["auth"] = cfg.get("auth")
            raise ConnectionError("OAuth flow failed")

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )

        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert probe_seen["auth"] == "oauth"
        assert "Authentication failed" in out
        assert "Saved auth: oauth" not in out
        assert "auth" not in load_config()["mcp_servers"]["srv"]

    def test_login_rejects_url_server_with_header_auth(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {
                "url": "https://mcp.example.com/mcp",
                "headers": {"Authorization": "Bearer ${MCP_SRV_API_KEY}"},
            },
        })
        called = []
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: called.append(name) or [],
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert called == []
        assert "not configured for OAuth" in out
        assert "auth" not in load_config()["mcp_servers"]["srv"]

    def test_login_genuine_success_with_legacy_unbound_token_not_success(
        self, tmp_path, capsys, monkeypatch
    ):
        """P1-1: legacy unbound token cannot back a successful login for a URL."""
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp", "auth": "oauth"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def mock_probe(name, cfg):
            token_dir = tmp_path / "mcp-tokens"
            token_dir.mkdir(exist_ok=True)
            (token_dir / "srv.json").write_text(
                '{"access_token": "legacy", "token_type": "Bearer"}'
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", mock_probe
        )
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "no OAuth token was obtained" in out
        assert "Authenticated" not in out
        assert (tmp_path / "mcp-tokens" / "srv.json").exists()

    def test_login_rejects_url_with_userinfo_credentials(
        self, tmp_path, capsys, monkeypatch
    ):
        secret = "sup3r-secret-pass"
        _seed_config(tmp_path, {
            "srv": {
                "url": f"https://user:{secret}@mcp.example.com/mcp",
                "auth": "oauth",
            },
        })
        called = []
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: called.append(name) or [],
        )
        monkeypatch.setattr("builtins.input", lambda _: "y")
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert called == []
        assert "embedded credentials" in out
        assert secret not in out
        assert (tmp_path / "mcp-tokens" / "srv.json").exists() is False

    @pytest.mark.parametrize(
        "query",
        [
            "api_key=topsecret",
            "access_token=topsecret",
            "client_secret=topsecret",
            "X-API-Key=topsecret",
            "token=topsecret",
        ],
    )
    def test_login_rejects_url_with_sensitive_query_credentials(
        self, tmp_path, capsys, monkeypatch, query
    ):
        _seed_config(tmp_path, {
            "srv": {
                "url": f"https://mcp.example.com/mcp?{query}",
                "auth": "oauth",
            },
        })
        called = []
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: called.append(name) or [],
        )
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert called == []
        assert "embedded credentials" in out
        assert "topsecret" not in out

    def test_login_failure_prompt_redacts_url_credentials(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {
                "url": "https://mcp.example.com/mcp?tenant=tenant-secret",
                "auth": "oauth",
            },
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: [],
        )
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "no OAuth token was obtained" in out
        assert "url: https://mcp.example.com/mcp" in out
        assert "tenant-secret" not in out

    def test_login_error_text_redacts_url_query(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {
                "url": "https://mcp.example.com/mcp?tenant=tenant-secret",
                "auth": "oauth",
            },
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def failing_probe(name, cfg):
            raise ConnectionError(
                "connect failed for https://mcp.example.com/mcp?tenant=tenant-secret"
            )

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", failing_probe
        )
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "Authentication failed" in out
        assert "tenant-secret" not in out
        assert "https://mcp.example.com/mcp" in out

    def test_login_does_not_write_marker_if_url_changed_during_probe(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {
                "url": "https://old.example.com/mcp",
            },
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def probe_mutates_url(name, cfg):
            from intellect_cli.config import load_config, save_config

            live = load_config()
            live["mcp_servers"]["srv"]["url"] = "https://new.example.com/mcp"
            save_config(live)
            _write_oauth_token_file(
                tmp_path, name, "https://old.example.com/mcp"
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", probe_mutates_url
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "Authenticated — 1 tool(s) available" in out
        assert "auth: oauth was not written" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["url"] == "https://new.example.com/mcp"
        assert "auth" not in srv

    def test_login_does_not_write_marker_if_headers_added_during_probe(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def probe_adds_headers(name, cfg):
            from intellect_cli.config import load_config, save_config

            live = load_config()
            live["mcp_servers"]["srv"]["headers"] = {
                "Authorization": "Bearer ${MCP_SRV_API_KEY}"
            }
            save_config(live)
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", probe_adds_headers
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "Authenticated — 1 tool(s) available" in out
        assert "auth: oauth was not written" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert "auth" not in srv
        assert "headers" in srv

    def test_login_does_not_write_marker_if_auth_changed_during_probe(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def probe_changes_auth(name, cfg):
            from intellect_cli.config import load_config, save_config

            live = load_config()
            live["mcp_servers"]["srv"]["auth"] = "header"
            save_config(live)
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", probe_changes_auth
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "auth: oauth was not written" in out
        srv = load_config()["mcp_servers"]["srv"]
        assert srv["auth"] == "header"

    def test_login_does_not_write_marker_if_entry_removed_during_probe(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "srv": {"url": "https://mcp.example.com/mcp"},
        })
        fake = FakeOAuthManager()
        monkeypatch.setattr("tools.mcp_oauth_manager.get_manager", lambda: fake)

        def probe_removes_entry(name, cfg):
            from intellect_cli.config import load_config, save_config

            live = load_config()
            live["mcp_servers"].pop("srv", None)
            save_config(live)
            _write_oauth_token_file(
                tmp_path, name, "https://mcp.example.com/mcp"
            )
            return [("a", "d")]

        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server", probe_removes_entry
        )
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="srv"))
        out = capsys.readouterr().out

        assert "auth: oauth was not written" in out
        assert "srv" not in load_config().get("mcp_servers", {})

    def test_login_refuses_when_credential_filename_collides(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_config(tmp_path, {
            "a.b": {"url": "https://a.example.com/mcp", "auth": "oauth"},
            "a_b": {"url": "https://b.example.com/mcp", "auth": "oauth"},
        })
        called = []
        monkeypatch.setattr(
            "intellect_cli.mcp_config._probe_single_server",
            lambda name, cfg: called.append(name) or [],
        )
        token_dir = tmp_path / "mcp-tokens"
        token_dir.mkdir()
        token_file = token_dir / "a_b.json"
        token_file.write_text('{"access_token": "other"}', encoding="utf-8")

        from intellect_cli.mcp_config import cmd_mcp_login

        cmd_mcp_login(_make_args(name="a.b"))
        out = capsys.readouterr().out

        assert called == []
        assert "shares its local OAuth credential filename" in out
        assert token_file.exists()


# ---------------------------------------------------------------------------
# Tests: _oauth_tokens_present URL binding
# ---------------------------------------------------------------------------


class TestOAuthTokensPresent:
    def test_missing_token_file_is_absent(self, tmp_path):
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv", "https://mcp.example.com/mcp") is False

    def test_legacy_token_does_not_count_for_bound_url(self, tmp_path):
        """P1-1: legacy unbound files are not adopted; they cannot back auth."""
        _write_oauth_token_file(tmp_path, "srv")
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv", "https://mcp.example.com/mcp") is False
        assert (tmp_path / "mcp-tokens" / "srv.json").exists()

    def test_bound_token_matches_normalized_url(self, tmp_path):
        _write_oauth_token_file(
            tmp_path, "srv", "https://MCP.Example.com:443/mcp/"
        )
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv", "https://mcp.example.com/mcp") is True

    def test_bound_token_for_other_url_does_not_count(self, tmp_path):
        path = _write_oauth_token_file(
            tmp_path, "srv", "https://old.example.com/mcp"
        )
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv", "https://new.example.com/mcp") is False
        assert path.exists()

    def test_unbound_check_accepts_any_token(self, tmp_path):
        _write_oauth_token_file(tmp_path, "srv", "https://old.example.com/mcp")
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv") is True

    def test_non_object_token_file_does_not_count(self, tmp_path):
        token_dir = tmp_path / "mcp-tokens"
        token_dir.mkdir(parents=True, exist_ok=True)
        (token_dir / "srv.json").write_text("[]", encoding="utf-8")
        from intellect_cli.mcp_config import _oauth_tokens_present

        assert _oauth_tokens_present("srv", "https://mcp.example.com/mcp") is False

    def test_tokens_present_fails_closed_on_unexpected_error(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging
        import tools.mcp_oauth as mcp_oauth_mod

        def boom(*args, **kwargs):
            raise RuntimeError("storage broke")

        monkeypatch.setattr(mcp_oauth_mod, "intellectTokenStorage", boom)
        from intellect_cli.mcp_config import _oauth_tokens_present

        with caplog.at_level(logging.WARNING, logger="intellect_cli.mcp_config"):
            assert _oauth_tokens_present(
                "srv", "https://mcp.example.com/mcp"
            ) is False
        assert "treating as absent" in caplog.text

    @pytest.mark.parametrize("auth_value", ["oauth", "OAuth", " OAUTH ", "OAuth\t"])
    def test_drop_oauth_auth_normalizes_auth_value(self, tmp_path, auth_value):
        from intellect_cli.mcp_config import _drop_oauth_auth_without_token

        server_config = {"url": "https://mcp.example.com/mcp", "auth": auth_value}
        assert _drop_oauth_auth_without_token(
            "srv", "https://mcp.example.com/mcp", server_config
        ) is True
        assert "auth" not in server_config

    def test_drop_oauth_auth_ignores_other_auth_values(self, tmp_path):
        from intellect_cli.mcp_config import _drop_oauth_auth_without_token

        server_config = {"url": "https://mcp.example.com/mcp", "auth": "header"}
        assert _drop_oauth_auth_without_token(
            "srv", "https://mcp.example.com/mcp", server_config
        ) is False
        assert server_config["auth"] == "header"

    def test_drop_oauth_auth_keeps_matching_token(self, tmp_path):
        _write_oauth_token_file(
            tmp_path, "srv", "https://mcp.example.com/mcp"
        )
        from intellect_cli.mcp_config import _drop_oauth_auth_without_token

        server_config = {"url": "https://mcp.example.com/mcp", "auth": "OAuth"}
        assert _drop_oauth_auth_without_token(
            "srv", "https://mcp.example.com/mcp", server_config
        ) is False
        assert server_config["auth"] == "OAuth"

    def test_ensure_oauth_auth_marker_requires_expected_url_match(
        self, tmp_path, caplog
    ):
        import logging
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import _ensure_oauth_auth_marker

        _seed_config(tmp_path, {
            "srv": {"url": "https://new.example.com/mcp"},
        })
        with caplog.at_level(logging.WARNING, logger="intellect_cli.mcp_config"):
            assert _ensure_oauth_auth_marker(
                "srv", "https://old.example.com/mcp"
            ) is False
        assert "configured URL changed during login" in caplog.text
        assert "auth" not in load_config()["mcp_servers"]["srv"]

    def test_ensure_oauth_auth_marker_refuses_url_with_query_secret(
        self, tmp_path, caplog
    ):
        """Warnings must not leak query secrets from config URLs."""
        import logging
        from intellect_cli.config import load_config
        from intellect_cli.mcp_config import _ensure_oauth_auth_marker

        _seed_config(tmp_path, {
            "srv": {"url": "https://new.example.com/mcp?tenant=tenant-secret"},
        })
        with caplog.at_level(logging.WARNING, logger="intellect_cli.mcp_config"):
            assert _ensure_oauth_auth_marker(
                "srv", "https://old.example.com/mcp"
            ) is False
        assert "tenant-secret" not in caplog.text
        assert "auth" not in load_config()["mcp_servers"]["srv"]
