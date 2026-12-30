"""Tests for the external-drain CLI and update wiring (R-06 residuals).

Covers:
- ``intellect gateway drain`` / ``drain-cancel`` (and aliases) via control
  socket and marker fallback, including --json, validation errors, and
  requiring ``draining=true`` for success;
- ``intellect gateway status`` external-drain rendering, ANSI/control-char
  sanitization, and corrupt-marker resilience;
- ``intellect update`` drain helpers: conditional create/cancel ownership,
  concurrent updater/user interleavings, superseded-marker preservation,
  legacy-socket fallback, ``gateway_mode`` current-home exclusion + other
  profile draining, supervisor skip, failure tolerance, and the
  ``_cmd_update_impl`` try/finally wiring.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import intellect_cli.gateway as gateway_cli
import intellect_cli.main as intellect_main
from gateway.control_socket import ControlSocketServer
from gateway.drain_control import (
    DrainControl,
    current_owner_identity,
    drain_request_path,
    drain_requested,
    drain_status,
    read_drain_request,
    write_drain_request,
)


@pytest.fixture
def short_home(tmp_path, monkeypatch):
    """Use tmp_path directly as the drain home so AF_UNIX paths stay short."""
    monkeypatch.setattr(gateway_cli, "get_intellect_home", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def drain_server(short_home):
    server = ControlSocketServer(
        path=short_home / "gateway.control.sock",
        drain_control=DrainControl(home=short_home),
    )
    assert server.start()
    try:
        yield server
    finally:
        server.stop()


def _drain_args(**overrides):
    values = {
        "gateway_command": "drain",
        "principal": "cli",
        "reason": "",
        "json_output": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _cancel_args(**overrides):
    values = {
        "gateway_command": "drain-cancel",
        "principal": "cli",
        "json_output": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    return proc.pid


# ── helper + CLI roundtrips ──────────────────────────────────────────────


def test_drain_socket_roundtrip(short_home, drain_server):
    res = gateway_cli.request_gateway_drain(principal="cli", reason="maintenance")
    assert res["ok"] is True
    assert res["via"] == "control-socket"
    assert res["socket_available"] is True
    assert res["already_draining"] is False
    assert res["principal"] == "cli"
    assert res["reason"] == "maintenance"
    assert drain_requested(home=short_home) is True

    again = gateway_cli.request_gateway_drain(principal="cli", reason="maintenance")
    assert again["ok"] is True
    assert again["already_draining"] is True

    cancel = gateway_cli.cancel_gateway_drain(principal="cli")
    assert cancel["ok"] is True
    assert cancel["via"] == "control-socket"
    assert cancel["was_draining"] is True
    assert cancel["draining"] is False
    assert drain_requested(home=short_home) is False
    assert not drain_request_path(home=short_home).exists()


def test_cli_drain_socket_commands(short_home, drain_server, capsys):
    gateway_cli.gateway_command(_drain_args(reason="maint"))
    out = capsys.readouterr().out
    assert "Gateway drain requested" in out
    assert "principal: cli" in out
    assert "maint" in out
    assert drain_requested(home=short_home) is True

    gateway_cli.gateway_command(_cancel_args())
    out = capsys.readouterr().out
    assert "External drain cancelled" in out
    assert drain_requested(home=short_home) is False


def test_cli_drain_fallback_aliases(short_home, capsys):
    gateway_cli.gateway_command(
        _drain_args(gateway_command="drain-request", reason="fallback")
    )
    out = capsys.readouterr().out
    assert "No live gateway control socket" in out
    assert "Marker:" in out
    assert "No gateway may be running" in out
    assert drain_requested(home=short_home) is True
    marker = json.loads(drain_request_path(home=short_home).read_text())
    assert marker["principal"] == "cli"
    assert marker["reason"] == "fallback"

    gateway_cli.gateway_command(
        _cancel_args(gateway_command="cancel-drain")
    )
    out = capsys.readouterr().out
    assert "cleared the home drain marker" in out
    assert drain_requested(home=short_home) is False


def test_cli_drain_json_output(short_home, drain_server, capsys):
    gateway_cli.gateway_command(_drain_args(reason="json", json_output=True))
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["via"] == "control-socket"
    assert payload["reason"] == "json"

    gateway_cli.gateway_command(_cancel_args(json_output=True))
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["was_draining"] is True


def test_cli_drain_rejects_invalid_reason(short_home, capsys):
    with pytest.raises(SystemExit) as exc:
        gateway_cli.gateway_command(_drain_args(reason="x" * 300))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Drain request failed" in out
    assert "reason" in out
    assert not drain_request_path(home=short_home).exists()

    with pytest.raises(SystemExit) as exc:
        gateway_cli.gateway_command(_drain_args(reason="x" * 300, json_output=True))
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "reason" in payload["error"]
    assert not drain_request_path(home=short_home).exists()


def test_drain_socket_error_returns_nonzero(short_home, monkeypatch, capsys):
    monkeypatch.setattr(
        "gateway.control_socket.query_control_socket",
        lambda *a, **kw: {
            "ok": False,
            "op": "drain-request",
            "error": "marker write failed",
        },
    )
    rc = gateway_cli._run_gateway_drain_cli(
        SimpleNamespace(principal="cli", reason="", json_output=False)
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "Drain request failed" in out
    assert "marker write failed" in out
    assert not drain_request_path(home=short_home).exists()


def test_drain_malformed_socket_falls_back(short_home, monkeypatch, capsys):
    monkeypatch.setattr(
        "gateway.control_socket.query_control_socket",
        lambda *a, **kw: ["not", "a", "dict"],
    )
    rc = gateway_cli._run_gateway_drain_cli(
        SimpleNamespace(principal="cli", reason="fallback", json_output=False)
    )
    assert rc == 0
    assert "No live gateway control socket" in capsys.readouterr().out
    assert drain_requested(home=short_home) is True


def test_cli_drain_requires_ok_and_draining_true(short_home, monkeypatch, capsys):
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: {
            "ok": True,
            "action": "drain",
            "draining": False,
            "drain_requested": False,
            "principal": "cli",
            "error": "owner process is not alive",
        },
    )
    rc = gateway_cli._run_gateway_drain_cli(
        SimpleNamespace(principal="cli", reason="", json_output=False)
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "Drain request failed" in out
    assert "owner process is not alive" in out
    assert "Gateway drain requested" not in out
    assert not drain_request_path(home=short_home).exists()


def test_cli_drain_json_exit_code_requires_draining(
    short_home, monkeypatch, capsys
):
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: {
            "ok": True,
            "action": "drain",
            "draining": False,
            "principal": "cli",
            "reason": "",
        },
    )
    rc = gateway_cli._run_gateway_drain_cli(
        SimpleNamespace(principal="cli", reason="", json_output=True)
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["draining"] is False
    assert "draining=false" in payload["error"]


def test_cli_drain_ok_without_draining_prints_explicit_error(
    short_home, monkeypatch, capsys
):
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: {"ok": True, "draining": False},
    )
    rc = gateway_cli._run_gateway_drain_cli(
        SimpleNamespace(principal="cli", reason="", json_output=False)
    )
    assert rc == 1
    assert "draining=false" in capsys.readouterr().out


# ── gateway status rendering ─────────────────────────────────────────────


def _patch_status_environment(monkeypatch, gateway_cli_module=gateway_cli):
    monkeypatch.setattr(gateway_cli_module, "supports_systemd_services", lambda: False)
    monkeypatch.setattr(gateway_cli_module, "is_macos", lambda: False)
    monkeypatch.setattr(gateway_cli_module, "is_windows", lambda: False)
    monkeypatch.setattr(gateway_cli_module, "is_termux", lambda: False)
    monkeypatch.setattr(gateway_cli_module, "is_wsl", lambda: False)
    monkeypatch.setattr(
        gateway_cli_module,
        "get_gateway_runtime_snapshot",
        lambda system=False: gateway_cli_module.GatewayRuntimeSnapshot(
            manager="manual", gateway_pids=()
        ),
    )
    monkeypatch.setattr(gateway_cli_module, "_runtime_health_lines", lambda: [])
    monkeypatch.setattr(
        gateway_cli_module, "_print_other_profiles_gateway_status", lambda: None
    )


def test_gateway_status_shows_drain(short_home, monkeypatch, capsys):
    write_drain_request(
        principal="updater", reason="update restart", home=short_home
    )
    _patch_status_environment(monkeypatch)

    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "External drain:" in out
    assert "External drain active (source: drain marker)" in out
    assert "Principal: updater" in out
    assert "Reason: update restart" in out
    assert "Requested:" in out
    assert "Expires:" in out


def test_gateway_status_no_drain_section_when_inactive(
    short_home, monkeypatch, capsys
):
    _patch_status_environment(monkeypatch)
    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "External drain:" not in out


def test_gateway_status_uses_socket_drain_status(short_home, capsys):
    # Marker lives in the server's own home (not short_home): status must
    # still surface the external drain reported by the live control socket.
    server_home = short_home / "srv"
    server_home.mkdir()
    server = ControlSocketServer(
        path=short_home / "gateway.control.sock",
        drain_control=DrainControl(home=server_home),
    )
    assert server.start()
    try:
        write_drain_request(
            principal="ops", reason="socket drain", home=server_home
        )
        gateway_cli._print_external_drain_status()
        out = capsys.readouterr().out
        assert "External drain active (source: control socket)" in out
        assert "Principal: ops" in out
        assert "Reason: socket drain" in out
        assert "Expires:" in out
    finally:
        server.stop()


def test_gateway_status_shows_owner_and_background_tasks(
    short_home, monkeypatch, capsys
):
    owner = current_owner_identity()
    write_drain_request(
        principal="updater", reason="update", home=short_home, **owner
    )
    server = ControlSocketServer(
        path=short_home / "gateway.control.sock",
        drain_control=DrainControl(home=short_home),
        status_provider=lambda: {"active_background_tasks": 2},
    )
    assert server.start()
    try:
        _patch_status_environment(monkeypatch)
        gateway_cli.gateway_command(
            SimpleNamespace(
                gateway_command="status", deep=False, full=False, system=False
            )
        )
        out = capsys.readouterr().out
        assert "External drain:" in out
        assert f"Owner PID: {owner['owner_pid']}" in out
        assert "Active background tasks: 2" in out
    finally:
        server.stop()


def test_gateway_status_sanitizes_marker_fields(
    short_home, monkeypatch, capsys
):
    owner = current_owner_identity()
    principal = "ops\x1b[31mRED\x1b[0m\nInjected" + "P" * 200
    reason = "maint\x1b]0;pwn\x07\nSecond" + "R" * 300
    marker_path = drain_request_path(home=short_home)
    write_drain_request(principal="ops", reason="maint", home=short_home, **owner)
    # Simulate a synced/hand-edited marker with hostile content: the writer
    # validates input, but the reader/status renderer must still defend.
    payload = json.loads(marker_path.read_text(encoding="utf-8"))
    payload["principal"] = principal
    payload["reason"] = reason
    marker_path.write_text(json.dumps(payload), encoding="utf-8")
    _patch_status_environment(monkeypatch)
    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "\nInjected" not in out
    assert "Principal: opsRED Injected" in out
    assert "Reason: maint Second" in out
    principal_line = next(
        line for line in out.splitlines() if "Principal:" in line
    )
    reason_line = next(line for line in out.splitlines() if "Reason:" in line)
    assert len(principal_line) <= len("    Principal: ") + 128
    assert len(reason_line) <= len("    Reason: ") + 256


def test_external_drain_lines_sanitize_control_chars_and_truncate():
    info = {
        "active": True,
        "source": "marker",
        "local": {
            "draining": True,
            "principal": "ops\x1b[31mRED\x1b[0m\nInjected",
            "reason": "line1\nline2\x1b[2J" + "R" * 300,
            "requested_at": "2026-01-01T00:00:00+00:00\x1b[31m\nINJECT",
            "expires_at": "2026-01-01T01:00:00+00:00\x07" + "E" * 100,
        },
        "socket_status": {},
    }
    lines = gateway_cli._external_drain_status_lines(info)
    joined = "\n".join(lines)
    assert "\x1b" not in joined
    assert "\x07" not in joined
    assert "Principal: opsRED Injected" in joined
    assert "Reason: line1 line2" in joined
    requested_line = next(line for line in lines if "Requested:" in line)
    expires_line = next(line for line in lines if "Expires:" in line)
    assert "INJECT" in requested_line
    assert len(requested_line) <= len("  Requested: ") + 64
    assert len(expires_line) <= len("  Expires: ") + 64


def test_external_drain_lines_sanitize_profile_names():
    bad_name = "prof\x1b[31m\nInjected" + "X" * 100
    info = {
        "active": True,
        "source": "control-socket",
        "local": {"draining": False},
        "socket_status": {
            "ok": True,
            "drain_requested": True,
            "drain": {
                "draining": True,
                "profiles": {
                    bad_name: {
                        "draining": True,
                        "principal": "ops\x1b[0m",
                        "reason": "maint\nsecond",
                    }
                },
            },
        },
    }
    lines = gateway_cli._external_drain_status_lines(info)
    joined = "\n".join(lines)
    assert "\x1b" not in joined
    assert any("• prof Injected" in line for line in lines)
    assert any("Principal: ops" in line for line in lines)
    assert any("Reason: maint second" in line for line in lines)


def test_gateway_drain_status_handles_corrupt_marker(short_home, capsys):
    marker = drain_request_path(home=short_home)
    marker.write_bytes(b"\xff\xfe{\"action\":\"drain\"}")
    info = gateway_cli.gateway_drain_status()
    assert isinstance(info, dict)
    assert isinstance(info.get("local"), dict)
    # An existing but unreadable marker must be surfaced fail-safe, never
    # crash the status command.
    assert info["active"] is True
    assert "invalid_encoding" in info["error"]
    gateway_cli._print_external_drain_status()
    out = capsys.readouterr().out
    assert "Traceback" not in out
    assert "\x1b" not in out
    assert "External drain" in out
    assert "drain marker unreadable" in out


def test_cli_drain_and_cancel_recover_corrupt_marker(short_home, capsys):
    marker_path = drain_request_path(home=short_home)
    marker_path.write_bytes(b"\xff\xfe{\"action\":\"drain\"}")
    gateway_cli.gateway_command(_drain_args(reason="recover"))
    out = capsys.readouterr().out
    assert "No live gateway control socket" in out
    assert "already draining" not in out.lower()
    assert "Reason: recover" in out
    assert drain_requested(home=short_home) is True
    marker = read_drain_request(home=short_home)
    assert marker["reason"] == "recover"
    assert marker["principal"] == "cli"

    gateway_cli.gateway_command(_cancel_args())
    out = capsys.readouterr().out
    assert "External drain cancelled" in out
    assert drain_requested(home=short_home) is False


def test_gateway_status_command_survives_corrupt_marker(
    short_home, monkeypatch, capsys
):
    drain_request_path(home=short_home).write_bytes(b"\xff\xfe{")
    _patch_status_environment(monkeypatch)
    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "Traceback" not in out
    assert "External drain" in out


def test_gateway_status_handles_future_requested_at(
    short_home, monkeypatch, capsys
):
    write_drain_request(principal="ops", reason="future", home=short_home)
    marker_path = drain_request_path(home=short_home)
    payload = json.loads(marker_path.read_text(encoding="utf-8"))
    payload["requested_at"] = "9999-12-31T23:59:59+00:00"
    marker_path.write_text(json.dumps(payload), encoding="utf-8")
    info = gateway_cli.gateway_drain_status()
    assert isinstance(info, dict)
    _patch_status_environment(monkeypatch)
    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "Traceback" not in out
    assert "External drain" in out


def test_cli_drain_cancel_error_is_explicit_and_sanitized(
    short_home, monkeypatch, capsys
):
    monkeypatch.setattr(
        gateway_cli,
        "cancel_gateway_drain",
        lambda **kwargs: {"ok": False, "error": "remove failed \x1b[31mboom"},
    )
    rc = gateway_cli._run_gateway_drain_cancel_cli(_cancel_args())
    assert rc == 1
    out = capsys.readouterr().out
    assert "Drain cancel failed" in out
    assert "remove failed" in out
    assert "\x1b" not in out


def test_gateway_drain_status_error_structure_on_marker_exception(
    short_home, monkeypatch, capsys
):
    import gateway.drain_control as drain_control

    write_drain_request(principal="ops", reason="maint", home=short_home)

    def boom(**kwargs):
        raise RuntimeError("marker read exploded \x1b[31mboom")

    monkeypatch.setattr(drain_control, "drain_status", boom)
    info = gateway_cli.gateway_drain_status()
    assert info["active"] is True
    assert info["source"] == "marker"
    assert "marker read exploded" in info["error"]
    assert "marker read exploded" in info["local"]["error"]
    gateway_cli._print_external_drain_status()
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "Traceback" not in out
    assert "External drain active" in out


def test_gateway_drain_status_error_without_marker_does_not_crash(
    short_home, monkeypatch, capsys
):
    import gateway.drain_control as drain_control

    def boom(**kwargs):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(drain_control, "drain_status", boom)
    info = gateway_cli.gateway_drain_status()
    assert info["active"] is False
    assert info["error"]
    gateway_cli._print_external_drain_status()
    out = capsys.readouterr().out
    assert "Could not read external drain status" in out
    assert "Traceback" not in out


def test_gateway_drain_status_ignores_dead_owner(short_home):
    dead = _dead_pid()
    write_drain_request(
        principal="updater", reason="updater SIGKILL", home=short_home, owner_pid=dead
    )
    info = gateway_cli.gateway_drain_status()
    assert info["active"] is False
    assert not drain_request_path(home=short_home).exists()


def test_gateway_status_ignores_dead_owner_marker(
    short_home, monkeypatch, capsys
):
    dead = _dead_pid()
    write_drain_request(
        principal="updater", reason="updater SIGKILL", home=short_home, owner_pid=dead
    )
    _patch_status_environment(monkeypatch)
    gateway_cli.gateway_command(
        SimpleNamespace(
            gateway_command="status", deep=False, full=False, system=False
        )
    )
    out = capsys.readouterr().out
    assert "External drain:" not in out
    assert not drain_request_path(home=short_home).exists()


def test_cli_drain_overwrites_dead_owner_marker(short_home, capsys):
    dead = _dead_pid()
    write_drain_request(
        principal="updater", reason="old", home=short_home, owner_pid=dead
    )
    gateway_cli.gateway_command(_drain_args(reason="manual recovery"))
    out = capsys.readouterr().out
    assert "No live gateway control socket" in out
    assert "already draining" not in out.lower()
    marker = read_drain_request(home=short_home)
    assert marker["principal"] == "cli"
    assert marker["reason"] == "manual recovery"
    assert "owner_pid" not in marker
    assert drain_requested(home=short_home) is True


def test_request_gateway_drain_owner_validation():
    bad_pid = gateway_cli.request_gateway_drain(owner_pid=0)
    assert bad_pid["ok"] is False
    assert "owner_pid" in bad_pid["error"]
    bad_start = gateway_cli.request_gateway_drain(
        owner_pid=os.getpid(), owner_start_time="soon"
    )
    assert bad_start["ok"] is False
    assert "owner_start_time" in bad_start["error"]


def test_external_drain_lines_use_socket_and_profiles():
    info = {
        "active": True,
        "source": "control-socket",
        "local": {"draining": False},
        "socket_status": {
            "ok": True,
            "drain_requested": True,
            "drain": {
                "draining": True,
                "profiles": {
                    "a": {
                        "draining": True,
                        "principal": "ops",
                        "reason": "maint",
                        "expires_at": "2099-01-01T00:00:00+00:00",
                    },
                    "b": {"draining": False},
                },
            },
        },
    }
    lines = gateway_cli._external_drain_status_lines(info)
    assert lines[0] == "⏳ External drain active (source: control socket)"
    assert any("• a:" in line for line in lines)
    assert any("Principal: ops" in line for line in lines)
    assert not any("• b:" in line for line in lines)


# ── update drain helpers ─────────────────────────────────────────────────


def test_update_drain_marker_roundtrip(short_home, capsys):
    owner = current_owner_identity()
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None
    assert token["owner_pid"] == owner["owner_pid"]
    assert token["owner_start_time"] == owner["owner_start_time"]
    assert [entry["profile"] for entry in token["owned"]] == ["default"]
    assert token["already_draining"] == []
    assert token["owned"][0]["via"] == "marker-fallback"
    assert token["owned"][0]["owner_pid"] == owner["owner_pid"]
    marker = read_drain_request(home=short_home)
    assert marker["owner_pid"] == owner["owner_pid"]
    assert marker["owner_start_time"] == owner["owner_start_time"]
    state = drain_status(home=short_home)
    assert state["draining"] is True
    assert state["owner_alive"] is True
    assert drain_requested(home=short_home) is True
    out = capsys.readouterr().out
    assert "Draining gateway(s) before restart: default" in out

    gateway_cli.end_update_gateway_drain(token)
    assert drain_requested(home=short_home) is False
    assert not drain_request_path(home=short_home).exists()
    # Idempotent cleanup.
    gateway_cli.end_update_gateway_drain(token)
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_socket_roundtrip_and_cleanup_after_gateway_gone(
    short_home,
):
    server = ControlSocketServer(
        path=short_home / "gateway.control.sock",
        drain_control=DrainControl(home=short_home),
    )
    assert server.start()
    try:
        owner = current_owner_identity()
        token = gateway_cli.begin_update_gateway_drain(
            targets=[("default", short_home)]
        )
        assert token is not None
        entry = token["owned"][0]
        assert entry["via"] == "control-socket"
        assert entry["requested_at"]
        assert entry["owner_pid"] == owner["owner_pid"]
        marker = read_drain_request(home=short_home)
        assert marker["owner_pid"] == owner["owner_pid"]
        assert marker["owner_start_time"] == owner["owner_start_time"]
        assert drain_requested(home=short_home) is True
    finally:
        # Gateway went away mid-restart: cleanup must fall back to the marker.
        server.stop()
    gateway_cli.end_update_gateway_drain(token)
    assert drain_requested(home=short_home) is False
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_multiple_profiles(short_home):
    homes = {"default": short_home, "coder": short_home / "coder"}
    homes["coder"].mkdir()
    servers = []
    for home in homes.values():
        server = ControlSocketServer(
            path=home / "gateway.control.sock",
            drain_control=DrainControl(home=home),
        )
        assert server.start()
        servers.append(server)
    try:
        token = gateway_cli.begin_update_gateway_drain(
            targets=list(homes.items())
        )
        assert token is not None
        assert {entry["profile"] for entry in token["owned"]} == {
            "default",
            "coder",
        }
        assert all(drain_requested(home=home) for home in homes.values())
    finally:
        for server in servers:
            server.stop()
    gateway_cli.end_update_gateway_drain(token)
    assert not any(drain_requested(home=home) for home in homes.values())


def test_update_drain_target_discovery(short_home, monkeypatch):
    class _Proc:
        profile = "coder"
        path = short_home / "coder"
        pid = 222

    monkeypatch.setattr(gateway_cli, "find_gateway_pids", lambda *a, **kw: [111])
    monkeypatch.setattr(
        gateway_cli, "find_profile_gateway_processes", lambda *a, **kw: [_Proc()]
    )
    targets = gateway_cli._running_gateway_drain_targets()
    homes = {path.resolve() for _, path in targets}
    assert short_home.resolve() in homes
    assert (short_home / "coder").resolve() in homes
    assert len(targets) == 2


def test_update_drain_gateway_mode_excludes_current_home(
    short_home, monkeypatch, caplog
):
    called = []
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: called.append(kwargs),
    )
    token = gateway_cli.begin_update_gateway_drain(
        gateway_mode=True, targets=[("default", short_home)]
    )
    assert token is None
    assert called == []
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_gateway_mode_drains_other_profiles(short_home):
    other_home = short_home / "coder"
    other_home.mkdir()
    token = gateway_cli.begin_update_gateway_drain(
        gateway_mode=True,
        targets=[("default", short_home), ("coder", other_home)],
    )
    assert token is not None
    assert [entry["profile"] for entry in token["owned"]] == ["coder"]
    assert token["already_draining"] == []
    # The invoking gateway's home is left to the in-process SIGUSR1 drain.
    assert not drain_request_path(home=short_home).exists()
    assert drain_requested(home=other_home) is True
    marker = read_drain_request(home=other_home)
    assert marker["principal"] == "updater"

    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["released"] == ["coder"]
    assert not drain_request_path(home=other_home).exists()


def test_update_drain_gateway_mode_skips_current_discovered_target(
    short_home, monkeypatch
):
    class _Proc:
        profile = "coder"
        path = short_home / "coder"
        pid = 222

    monkeypatch.setattr(gateway_cli, "find_gateway_pids", lambda *a, **kw: [111])
    monkeypatch.setattr(
        gateway_cli, "find_profile_gateway_processes", lambda *a, **kw: [_Proc()]
    )

    def fake_query(op, *a, **kw):
        if op == "identify":
            path = str(kw.get("path") or "")
            if "coder" in path:
                return {"ok": True, "op": "identify", "pid": 222, "role": "gateway"}
            return {"ok": True, "op": "identify", "pid": 111, "role": "gateway"}
        raise AssertionError(f"unexpected op {op}")

    monkeypatch.setattr(
        "gateway.control_socket.query_control_socket", fake_query
    )
    token = gateway_cli.begin_update_gateway_drain(gateway_mode=True)
    assert token is not None
    assert [entry["profile"] for entry in token["owned"]] == ["coder"]
    assert not drain_request_path(home=short_home).exists()
    assert drain_requested(home=short_home / "coder") is True
    gateway_cli.end_update_gateway_drain(token)
    assert not drain_request_path(home=short_home / "coder").exists()


def test_update_drain_gateway_mode_conservative_when_current_home_unknown(
    short_home, monkeypatch, caplog
):
    called = []
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: called.append(kwargs),
    )

    def boom():
        raise RuntimeError("home resolution failed")

    monkeypatch.setattr(gateway_cli, "get_intellect_home", boom)
    with caplog.at_level("WARNING"):
        token = gateway_cli.begin_update_gateway_drain(
            gateway_mode=True, targets=[("coder", short_home)]
        )
    assert token is None
    assert called == []
    assert not drain_request_path(home=short_home).exists()
    assert "cannot determine current INTELLECT_HOME" in caplog.text


def test_update_drain_no_running_gateway(short_home, monkeypatch):
    monkeypatch.setattr(gateway_cli, "find_gateway_pids", lambda *a, **kw: [])
    monkeypatch.setattr(
        gateway_cli, "find_profile_gateway_processes", lambda *a, **kw: []
    )
    assert gateway_cli.begin_update_gateway_drain() is None
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_preserves_existing(short_home, capsys):
    existing = write_drain_request(
        principal="operator", reason="manual maintenance", home=short_home
    )
    token = gateway_cli.begin_update_gateway_drain(
        principal="updater",
        reason="update restart",
        targets=[("default", short_home)],
    )
    assert token is not None
    assert token["owned"] == []
    assert token["already_draining"][0]["principal"] == "operator"
    out = capsys.readouterr().out
    assert "already externally drained" in out
    assert "leaving existing drain untouched" in out
    # The user's marker must not be overwritten by the updater.
    marker = json.loads(drain_request_path(home=short_home).read_text())
    assert marker["principal"] == "operator"
    assert marker["reason"] == "manual maintenance"
    assert marker["requested_at"] == existing["requested_at"]

    gateway_cli.end_update_gateway_drain(token)
    assert drain_requested(home=short_home) is True
    assert json.loads(drain_request_path(home=short_home).read_text())[
        "principal"
    ] == "operator"


def test_update_drain_replaces_dead_owner_marker(short_home, capsys):
    dead = _dead_pid()
    write_drain_request(
        principal="updater", reason="previous SIGKILLed updater",
        home=short_home, owner_pid=dead,
    )
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None
    assert len(token["owned"]) == 1
    assert token["already_draining"] == []
    marker = read_drain_request(home=short_home)
    assert marker["owner_pid"] == os.getpid()
    assert marker["reason"] == "intellect update gateway restart"
    out = capsys.readouterr().out
    assert "Draining gateway(s) before restart: default" in out
    assert "already externally drained" not in out

    gateway_cli.end_update_gateway_drain(token)
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_preserves_live_owner_marker(short_home):
    owner = current_owner_identity()
    write_drain_request(
        principal="operator", reason="ops drain", home=short_home, **owner
    )
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None
    assert token["owned"] == []
    assert token["already_draining"][0]["profile"] == "default"
    assert read_drain_request(home=short_home)["principal"] == "operator"

    gateway_cli.end_update_gateway_drain(token)
    assert drain_requested(home=short_home) is True
    assert read_drain_request(home=short_home)["principal"] == "operator"


def test_update_drain_already_response_not_cancelled(short_home, monkeypatch):
    # Simulate a race: pre-check says not draining, but the request returns
    # already_draining after another caller wrote the marker.
    calls = []

    def fake_request(**kwargs):
        calls.append(kwargs)
        write_drain_request(
            principal="operator", reason="pre-existing", home=short_home
        )
        return {
            "ok": True,
            "action": "drain",
            "already_draining": True,
            "via": "control-socket",
            "principal": "operator",
            "reason": "pre-existing",
            "requested_at": "t-other",
        }

    monkeypatch.setattr(gateway_cli, "request_gateway_drain", fake_request)
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None
    assert calls and calls[0]["only_if_inactive"] is True
    assert token["owned"] == []
    assert token["already_draining"][0]["already_draining"] is True

    gateway_cli.end_update_gateway_drain(token)
    assert drain_requested(home=short_home) is True


def test_update_drain_release_skips_superseded_marker(short_home, capsys):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None and token["owned"]
    marker_path = drain_request_path(home=short_home)
    payload = json.loads(marker_path.read_text())
    payload["requested_at"] = "2099-01-01T00:00:00+00:00"
    payload["principal"] = "operator"
    marker_path.write_text(json.dumps(payload), encoding="utf-8")

    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["superseded"] == ["default"]
    assert summary["released"] == []
    out = capsys.readouterr().out
    assert "superseded by another request" in out
    assert drain_requested(home=short_home) is True
    assert json.loads(marker_path.read_text())["principal"] == "operator"


def test_begin_update_drain_conditional_create_no_precheck(short_home, monkeypatch):
    calls = []

    def fake_request(**kwargs):
        calls.append(kwargs)
        return {
            "ok": True,
            "action": "drain",
            "draining": True,
            "already_draining": False,
            "via": "marker-fallback",
            "principal": "updater",
            "reason": "intellect update gateway restart",
            "requested_at": "t-updater",
            "owner_pid": os.getpid(),
        }

    import gateway.drain_control as drain_control

    def forbidden_status(**kwargs):
        raise AssertionError("begin must not pre-check drain_status")

    monkeypatch.setattr(drain_control, "drain_status", forbidden_status)
    monkeypatch.setattr(gateway_cli, "request_gateway_drain", fake_request)
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None
    assert calls[0]["only_if_inactive"] is True
    assert token["owned"][0]["requested_at"] == "t-updater"
    assert token["already_draining"] == []


def test_begin_update_drain_rejects_ack_without_draining(
    short_home, monkeypatch, capsys
):
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: {
            "ok": True,
            "draining": False,
            "already_draining": False,
            "via": "control-socket",
        },
    )
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is None
    out = capsys.readouterr().out
    assert "Could not drain gateway 'default'" in out
    assert "draining=false" in out


def test_end_update_drain_refuses_unfingerprinted_cleanup(short_home, capsys):
    write_drain_request(
        principal="operator", reason="manual maintenance", home=short_home
    )
    token = {
        "principal": "updater",
        "owned": [{"profile": "default", "home": str(short_home)}],
        "already_draining": [],
    }
    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["failed"] == ["default"]
    assert summary["released"] == []
    assert drain_requested(home=short_home) is True
    assert read_drain_request(home=short_home)["principal"] == "operator"


def test_request_drain_only_if_inactive_preserves_active_marker(short_home):
    existing = write_drain_request(
        principal="operator", reason="manual maintenance", home=short_home
    )
    res = gateway_cli.request_gateway_drain(
        principal="updater",
        reason="update restart",
        home=short_home,
        only_if_inactive=True,
    )
    assert res["ok"] is True
    assert res["draining"] is True
    assert res["already_draining"] is True
    assert res["principal"] == "operator"
    assert res["reason"] == "manual maintenance"
    assert res["requested_at"] == existing["requested_at"]
    marker = read_drain_request(home=short_home)
    assert marker["principal"] == "operator"
    assert marker["requested_at"] == existing["requested_at"]


def test_request_drain_only_if_inactive_replaces_dead_owner_marker(short_home):
    dead = _dead_pid()
    write_drain_request(
        principal="updater",
        reason="previous SIGKILLed updater",
        home=short_home,
        owner_pid=dead,
    )
    owner = current_owner_identity()
    res = gateway_cli.request_gateway_drain(
        principal="updater",
        reason="update restart",
        home=short_home,
        only_if_inactive=True,
        owner_pid=owner["owner_pid"],
        owner_start_time=owner["owner_start_time"],
    )
    assert res["ok"] is True
    assert res["draining"] is True
    assert res["already_draining"] is False
    marker = read_drain_request(home=short_home)
    assert marker["owner_pid"] == owner["owner_pid"]
    assert marker["requested_at"] == res["requested_at"]


def test_update_drain_release_preserves_new_user_drain(short_home, capsys):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None and token["owned"]
    time.sleep(0.01)
    user = gateway_cli.request_gateway_drain(
        principal="operator", reason="manual maintenance", home=short_home
    )
    assert user["ok"] is True and user["draining"] is True
    user_marker = read_drain_request(home=short_home)
    assert user_marker["principal"] == "operator"
    assert user_marker["requested_at"] != token["owned"][0]["requested_at"]

    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["released"] == []
    assert summary["superseded"] == ["default"]
    out = capsys.readouterr().out
    assert "superseded by another request" in out
    assert drain_requested(home=short_home) is True
    after = read_drain_request(home=short_home)
    assert after["principal"] == "operator"
    assert after["reason"] == "manual maintenance"
    assert after["requested_at"] == user_marker["requested_at"]


def test_update_drain_exception_cleanup_preserves_new_user_drain(
    short_home, monkeypatch
):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None and token["owned"]
    time.sleep(0.01)
    user = gateway_cli.request_gateway_drain(
        principal="operator", reason="manual maintenance", home=short_home
    )
    assert user["draining"] is True
    user_marker = read_drain_request(home=short_home)

    def explode(**kwargs):
        raise RuntimeError("control socket failure")

    monkeypatch.setattr(gateway_cli, "cancel_gateway_drain", explode)
    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["released"] == []
    assert summary["superseded"] == ["default"]
    assert drain_requested(home=short_home) is True
    assert read_drain_request(home=short_home)["principal"] == "operator"
    assert (
        read_drain_request(home=short_home)["requested_at"]
        == user_marker["requested_at"]
    )


def test_update_drain_exception_cleanup_removes_owned_marker(
    short_home, monkeypatch
):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is not None and token["owned"]

    def explode(**kwargs):
        raise RuntimeError("control socket failure")

    monkeypatch.setattr(gateway_cli, "cancel_gateway_drain", explode)
    summary = gateway_cli.end_update_gateway_drain(token)
    assert summary["released"] == ["default"]
    assert not drain_request_path(home=short_home).exists()


def test_cancel_gateway_drain_conditional_removes_owned_marker(short_home):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    entry = token["owned"][0]
    res = gateway_cli.cancel_gateway_drain(
        principal="updater",
        home=short_home,
        expected_requested_at=entry["requested_at"],
        expected_owner_pid=entry["owner_pid"],
    )
    assert res["ok"] is True
    assert res["removed"] is True
    assert res["superseded"] is False
    assert not drain_request_path(home=short_home).exists()


def test_cancel_gateway_drain_conditional_preserves_superseded_marker(
    short_home, capsys
):
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    entry = token["owned"][0]
    time.sleep(0.01)
    user = gateway_cli.request_gateway_drain(
        principal="operator", reason="manual maintenance", home=short_home
    )
    assert user["draining"] is True
    res = gateway_cli.cancel_gateway_drain(
        principal="updater",
        home=short_home,
        expected_requested_at=entry["requested_at"],
        expected_owner_pid=entry["owner_pid"],
    )
    assert res["ok"] is True
    assert res["removed"] is False
    assert res["superseded"] is True
    assert res["draining"] is True
    after = read_drain_request(home=short_home)
    assert after["principal"] == "operator"
    assert after["requested_at"] == user["requested_at"]


def test_update_drain_two_updaters_do_not_overwrite_each_other(short_home, capsys):
    barrier = threading.Barrier(2)
    results = [None, None]

    def _begin(index):
        barrier.wait(timeout=5)
        results[index] = gateway_cli.begin_update_gateway_drain(
            targets=[("default", short_home)]
        )

    threads = [
        threading.Thread(target=_begin, args=(index,), daemon=True)
        for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    tokens = [token for token in results if token]
    owners = [token for token in tokens if token["owned"]]
    alreadies = [token for token in tokens if token["already_draining"]]
    assert len(owners) == 1
    assert len(alreadies) == 1
    owned_entry = owners[0]["owned"][0]
    already_entry = alreadies[0]["already_draining"][0]
    assert owned_entry["requested_at"] == already_entry["requested_at"]
    marker = read_drain_request(home=short_home)
    assert marker["requested_at"] == owned_entry["requested_at"]
    assert marker["principal"] == "updater"
    assert drain_requested(home=short_home) is True

    for token in tokens:
        gateway_cli.end_update_gateway_drain(token)
    assert not drain_request_path(home=short_home).exists()


def test_request_drain_only_if_inactive_falls_back_for_old_socket(
    short_home, monkeypatch
):
    def fake_query(op, *a, **kw):
        if op == "drain-request":
            params = kw.get("params") or {}
            if "only_if_inactive" in params:
                return {
                    "ok": False,
                    "op": op,
                    "error": (
                        "unexpected drain-request parameter(s): "
                        "only_if_inactive"
                    ),
                }
            raise AssertionError("old socket must not be called again")
        return None

    monkeypatch.setattr(
        "gateway.control_socket.query_control_socket", fake_query
    )
    res = gateway_cli.request_gateway_drain(
        principal="updater",
        reason="update restart",
        home=short_home,
        only_if_inactive=True,
    )
    assert res["ok"] is True
    assert res["draining"] is True
    assert res["already_draining"] is False
    assert res["via"] == "marker-fallback"
    assert drain_requested(home=short_home) is True


def test_cancel_drain_expected_fields_fall_back_for_old_socket(
    short_home, monkeypatch
):
    owner = current_owner_identity()
    marker = write_drain_request(
        principal="updater",
        reason="update restart",
        home=short_home,
        **owner,
    )

    def fake_query(op, *a, **kw):
        if op == "drain-cancel":
            return {
                "ok": False,
                "op": op,
                "error": (
                    "unexpected drain-cancel parameter(s): "
                    "expected_requested_at, expected_owner_pid"
                ),
            }
        return None

    monkeypatch.setattr(
        "gateway.control_socket.query_control_socket", fake_query
    )
    res = gateway_cli.cancel_gateway_drain(
        principal="updater",
        home=short_home,
        expected_requested_at=marker["requested_at"],
        expected_owner_pid=owner["owner_pid"],
    )
    assert res["ok"] is True
    assert res["removed"] is True
    assert res["via"] == "marker-fallback"
    assert not drain_request_path(home=short_home).exists()


def test_cancel_socket_conditional_preserves_superseded_marker(
    short_home, drain_server
):
    owner = current_owner_identity()
    marker = write_drain_request(
        principal="updater",
        reason="update restart",
        home=short_home,
        **owner,
    )
    time.sleep(0.01)
    user = gateway_cli.request_gateway_drain(
        principal="operator", reason="manual maintenance", home=short_home
    )
    assert user["draining"] is True
    res = gateway_cli.cancel_gateway_drain(
        principal="updater",
        home=short_home,
        expected_requested_at=marker["requested_at"],
        expected_owner_pid=owner["owner_pid"],
    )
    assert res["via"] == "control-socket"
    assert res["ok"] is True
    assert res["removed"] is False
    assert res["superseded"] is True
    assert res["draining"] is True
    after = read_drain_request(home=short_home)
    assert after["principal"] == "operator"
    assert after["requested_at"] == user["requested_at"]


def test_update_drain_skips_supervisor_socket(short_home, monkeypatch):
    import gateway.control_socket as control_socket

    def fake_query(op, *a, **kw):
        if op == "identify":
            return {"ok": True, "op": "identify", "role": "supervisor"}
        raise AssertionError(f"unexpected op {op}")

    monkeypatch.setattr(control_socket, "query_control_socket", fake_query)
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is None
    assert not drain_request_path(home=short_home).exists()


def test_update_drain_failure_does_not_block(short_home, monkeypatch, capsys):
    monkeypatch.setattr(
        gateway_cli,
        "request_gateway_drain",
        lambda **kwargs: {"ok": False, "error": "disk full"},
    )
    token = gateway_cli.begin_update_gateway_drain(
        targets=[("default", short_home)]
    )
    assert token is None
    out = capsys.readouterr().out
    assert "Could not drain gateway 'default'" in out
    assert "disk full" in out


# ── parser wiring ────────────────────────────────────────────────────────


def test_drain_subparser_help_exposes_flags():
    for sub in ("drain", "drain-request", "drain-cancel", "cancel-drain"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "intellect_cli.main",
                "gateway",
                sub,
                "--help",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(gateway_cli.PROJECT_ROOT),
        )
        assert result.returncode == 0, result.stderr
        assert "--principal" in result.stdout
        assert "--json" in result.stdout
        if sub in ("drain", "drain-request"):
            assert "--reason" in result.stdout


# ── intellect update integration ─────────────────────────────────────────


class _NoSleepTime:
    """Delegate to the stdlib time module but make sleep() instant."""

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, *args, **kwargs):
        return None


def _setup_update_mocks(monkeypatch, tmp_path):
    import intellect_cli.config as intellect_config

    (tmp_path / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(intellect_main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        intellect_main, "_stash_local_changes_if_needed", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        intellect_main, "_restore_stashed_changes", lambda *a, **kw: True
    )
    monkeypatch.setattr(
        intellect_config, "get_missing_env_vars", lambda required_only=True: []
    )
    monkeypatch.setattr(intellect_config, "get_missing_config_fields", lambda: [])
    monkeypatch.setattr(intellect_config, "check_config_version", lambda: (5, 5))
    monkeypatch.setattr(
        intellect_config,
        "migrate_config",
        lambda **kw: {"env_added": [], "config_added": []},
    )
    monkeypatch.setattr(
        intellect_main, "_refresh_active_lazy_features", lambda: None
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    monkeypatch.setattr(intellect_main, "_is_termux_env", lambda env=None: False)
    monkeypatch.setattr(intellect_main, "_time", _NoSleepTime())


def _install_fake_update_subprocess(monkeypatch):
    def fake_run(cmd, **kwargs):
        if cmd == ["git", "fetch", "origin"]:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return SimpleNamespace(stdout="main\n", stderr="", returncode=0)
        if cmd == ["git", "rev-list", "HEAD..origin/main", "--count"]:
            return SimpleNamespace(stdout="1\n", stderr="", returncode=0)
        if cmd == ["git", "pull", "--ff-only", "origin", "main"]:
            return SimpleNamespace(stdout="Updating\n", stderr="", returncode=0)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(intellect_main.subprocess, "run", fake_run)


def _isolate_update_gateway_restart(monkeypatch):
    monkeypatch.setattr(gateway_cli, "supports_systemd_services", lambda: False)
    monkeypatch.setattr(gateway_cli, "is_macos", lambda: False)
    monkeypatch.setattr(gateway_cli, "is_windows", lambda: False)
    monkeypatch.setattr(gateway_cli, "find_gateway_pids", lambda *a, **kw: [])
    monkeypatch.setattr(
        gateway_cli, "find_profile_gateway_processes", lambda *a, **kw: []
    )
    monkeypatch.setattr(gateway_cli, "_get_service_pids", lambda: set())


def test_cmd_update_wires_drain_begin_and_end(monkeypatch, tmp_path):
    _setup_update_mocks(monkeypatch, tmp_path)
    _install_fake_update_subprocess(monkeypatch)
    _isolate_update_gateway_restart(monkeypatch)

    events = []
    token = {
        "principal": "updater",
        "owned": [{"profile": "default", "home": str(tmp_path)}],
        "already_draining": [],
    }

    def fake_begin(*, gateway_mode=False, **kwargs):
        events.append(("begin", gateway_mode))
        return None if gateway_mode else token

    def fake_end(tok):
        events.append(("end", tok))

    monkeypatch.setattr(gateway_cli, "begin_update_gateway_drain", fake_begin)
    monkeypatch.setattr(gateway_cli, "end_update_gateway_drain", fake_end)

    intellect_main.cmd_update(SimpleNamespace())

    assert ("begin", False) in events
    assert ("end", token) in events
    assert events.index(("begin", False)) < events.index(("end", token))


def test_cmd_update_releases_drain_on_restart_error(monkeypatch, tmp_path):
    _setup_update_mocks(monkeypatch, tmp_path)
    _install_fake_update_subprocess(monkeypatch)
    _isolate_update_gateway_restart(monkeypatch)

    events = []
    token = {
        "principal": "updater",
        "owned": [{"profile": "default", "home": str(tmp_path)}],
        "already_draining": [],
    }

    def fake_begin(*, gateway_mode=False, **kwargs):
        events.append(("begin", gateway_mode))
        return token

    def fake_end(tok):
        events.append(("end", tok))

    def explode(*args, **kwargs):
        raise RuntimeError("process scan failed")

    monkeypatch.setattr(gateway_cli, "begin_update_gateway_drain", fake_begin)
    monkeypatch.setattr(gateway_cli, "end_update_gateway_drain", fake_end)
    # find_gateway_pids is called by the manual-restart stage after begin().
    monkeypatch.setattr(gateway_cli, "find_gateway_pids", explode)

    intellect_main.cmd_update(SimpleNamespace())

    assert ("begin", False) in events
    assert ("end", token) in events


def test_cmd_update_gateway_mode_still_drains_and_releases_other_gateways(
    monkeypatch, tmp_path
):
    _setup_update_mocks(monkeypatch, tmp_path)
    _install_fake_update_subprocess(monkeypatch)
    _isolate_update_gateway_restart(monkeypatch)

    events = []
    token = {
        "principal": "updater",
        "owned": [
            {
                "profile": "coder",
                "home": str(tmp_path / "coder"),
                "requested_at": "t-coder",
                "owner_pid": os.getpid(),
            }
        ],
        "already_draining": [],
    }

    def fake_begin(*, gateway_mode=False, **kwargs):
        events.append(("begin", gateway_mode))
        return token

    def fake_end(tok):
        events.append(("end", tok))

    monkeypatch.setattr(gateway_cli, "begin_update_gateway_drain", fake_begin)
    monkeypatch.setattr(gateway_cli, "end_update_gateway_drain", fake_end)

    intellect_main.cmd_update(SimpleNamespace(gateway=True))

    assert ("begin", True) in events
    assert ("end", token) in events
    assert events.index(("begin", True)) < events.index(("end", token))
