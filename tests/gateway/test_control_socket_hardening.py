"""Review P3 core-side control socket hardening tests.

Covers the per-connection total deadline (slow-loris cap), 0700 parent
directory tightening, symlink socket-path refusal and same-UID peer checks.
"""

from __future__ import annotations

import os
import socket as _socket
import stat
import threading
import time

from gateway import control_socket
from gateway.control_socket import ControlSocketServer, query_control_socket


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_start_tightens_parent_dir_to_0700(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    os.chmod(home, 0o755)
    assert _mode(home) == 0o755
    server = ControlSocketServer(path=home / "ctl.sock")
    assert server.start()
    try:
        assert _mode(home) == 0o700
        assert _mode(home / "ctl.sock") == 0o600
    finally:
        server.stop()


def test_symlink_socket_path_is_refused(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    link = tmp_path / "ctl.sock"
    link.symlink_to(victim)
    server = ControlSocketServer(path=link)
    assert server.start() is False
    assert victim.read_text(encoding="utf-8") == "keep"
    assert link.is_symlink()
    assert query_control_socket("identify", timeout=0.3, path=link) is None


def test_connection_total_deadline_caps_slow_loris(tmp_path, monkeypatch):
    monkeypatch.setattr(control_socket, "_CONNECTION_TOTAL_TIMEOUT_S", 0.2)
    monkeypatch.setattr(control_socket, "_REQUEST_TIMEOUT_S", 2.0)
    server = ControlSocketServer(path=tmp_path / "ctl.sock")
    assert server.start()
    stop_sender = threading.Event()

    def trickle():
        # A slow client that sends a tiny chunk every 50ms: the per-recv
        # timeout never fires, but the total connection deadline must.
        try:
            raw = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            raw.settimeout(2.0)
            raw.connect(str(server.path))
            for _ in range(40):
                if stop_sender.is_set():
                    break
                raw.sendall(b" ")
                time.sleep(0.05)
            raw.close()
        except OSError:
            pass

    sender = threading.Thread(target=trickle, daemon=True)
    sender.start()
    try:
        client = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        client.settimeout(1.5)
        client.connect(str(server.path))
        started = time.monotonic()
        # Server should close the connection once the total deadline expires.
        data = client.recv(4096)
        elapsed = time.monotonic() - started
        client.close()
        assert data == b""
        assert elapsed < 0.9, f"connection held for {elapsed:.2f}s past total deadline"
    finally:
        stop_sender.set()
        sender.join(timeout=1.0)
        server.stop()


def test_peer_uid_mismatch_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(
        control_socket, "_peer_uid", lambda _conn: os.getuid() + 1000
    )
    server = ControlSocketServer(path=tmp_path / "reject.sock")
    assert server.start()
    try:
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as sock:
            sock.settimeout(1.5)
            sock.connect(str(server.path))
            try:
                sock.sendall(b'{"op": "identify"}\n')
                data = sock.recv(4096)
            except (ConnectionResetError, BrokenPipeError):
                # Linux returns RST when the server closes a connection with
                # unread request bytes still queued; macOS returns EOF.
                data = b""
            assert data == b""
    finally:
        server.stop()

    # Same-UID peer (the normal local CLI/updater case) is served.
    monkeypatch.setattr(
        control_socket, "_peer_uid", lambda _conn: os.getuid()
    )
    server2 = ControlSocketServer(path=tmp_path / "allow.sock")
    assert server2.start()
    try:
        resp = query_control_socket("identify", timeout=1.5, path=server2.path)
        assert resp is not None and resp["ok"] is True
    finally:
        server2.stop()


def test_peer_uid_unavailable_still_serves(tmp_path, monkeypatch):
    monkeypatch.setattr(control_socket, "_peer_uid", lambda _conn: None)
    server = ControlSocketServer(path=tmp_path / "unknown.sock")
    assert server.start()
    try:
        resp = query_control_socket("identify", timeout=1.5, path=server.path)
        assert resp is not None and resp["ok"] is True
    finally:
        server.stop()


def test_peer_allowed_when_getuid_unavailable_is_fail_open(monkeypatch):
    """Windows has no os.getuid; an unverifiable peer must stay allowed."""
    monkeypatch.setattr(control_socket, "_peer_uid", lambda _conn: 12345)
    monkeypatch.delattr(os, "getuid", raising=False)
    assert control_socket._peer_allowed(object()) is True


def test_peer_allowed_when_getuid_raises_is_fail_open(monkeypatch):
    """A failing os.getuid() lookup must not turn an unverifiable peer into a
    crash or a rejection; the helper stays fail-open."""
    monkeypatch.setattr(control_socket, "_peer_uid", lambda _conn: 12345)

    def _boom():
        raise OSError("getuid unavailable")

    monkeypatch.setattr(os, "getuid", _boom)
    assert control_socket._peer_allowed(object()) is True
