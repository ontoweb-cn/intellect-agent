"""AR-02: the approval denial breaker (smart mode).

Contract (plan §二 2.3, rulings #7/#22):
  * the Nth consecutive smart denial in a session carries a hard
    stop-escalating addendum (default threshold 3, config key
    ``approvals.denial_breaker_threshold``, 0 disables);
  * EVERY smart denial logs a structured event with the consecutive count —
    the data that later decides whether a hard stop is worth building;
  * any approval resets the tally; manual user denials never count;
  * the tally table is bounded (LRU eviction) for long-lived gateways;
  * the breaker is TEXT-ONLY — the guardian LLM is still consulted.

Driving helper: check_all_command_guards with the smart phase forced
(dangerous pattern → not approved → mode=smart → reviewer denies).
"""

import inspect
import logging

import pytest

from tools import approval

COMMAND = "rm -rf /tmp/e2e-breaker"


@pytest.fixture(autouse=True)
def _isolated_tally():
    approval._denial_tally.clear()
    yield
    approval._denial_tally.clear()


def _smart_env(monkeypatch, session_key="sess-breaker"):
    """Force the smart phase to a reviewer DENY for COMMAND.

    ``intellect_INTERACTIVE=1`` keeps the command out of the
    non-interactive auto-approve shortcut and out of the gateway prompt
    branch, so it reaches the smart phase — the breaker's real habitat.
    """
    monkeypatch.setenv("intellect_INTERACTIVE", "1")
    monkeypatch.setattr(approval, "get_current_session_key",
                        lambda default="default": session_key)
    monkeypatch.setattr(approval, "is_approved", lambda *a, **k: False)
    monkeypatch.setattr(approval, "_get_approval_mode", lambda: "smart")
    monkeypatch.setattr(approval, "_smart_approve", lambda c, d: "deny")


def _check(monkeypatch, session_key="sess-breaker"):
    _smart_env(monkeypatch, session_key)
    return approval.check_all_command_guards(COMMAND, env_type="local")


class TestDenialBreaker:
    def test_threshold_reached_adds_breaker_text(self, monkeypatch):
        first = _check(monkeypatch)
        assert "DENIAL BREAKER" not in first["message"]
        third = _check(monkeypatch)
        assert "DENIAL BREAKER" not in third["message"]
        fourth = _check(monkeypatch)
        assert fourth["approved"] is False
        assert "DENIAL BREAKER" in fourth["message"]
        assert "3 consecutive denials" in fourth["message"]

    def test_every_denial_logs_structured_event(self, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING, logger="tools.approval"):
            _check(monkeypatch)
            _check(monkeypatch)
        events = [r for r in caplog.records
                  if "approval_denial_breaker" in r.getMessage()]
        assert len(events) == 2
        assert "consecutive=1" in events[0].getMessage()
        assert "consecutive=2" in events[1].getMessage()

    def test_approval_resets_the_tally(self, monkeypatch):
        _check(monkeypatch)
        _check(monkeypatch)
        approval.approve_session("sess-breaker", "some-pattern")
        assert approval._denial_tally.get("sess-breaker") is None
        fresh = _check(monkeypatch)
        assert "DENIAL BREAKER" not in fresh["message"]

    def test_manual_path_never_records(self, monkeypatch):
        """mode=manual never reaches the smart tally: the reviewer deny
        helper (_record_denial) is only reachable from the smart phase."""
        src = inspect.getsource(approval)
        # _record_denial is referenced exactly twice: its def and the single
        # call site inside _finalize_smart_denial (the smart-deny path).
        # Anywhere else would put manual flows inside the tally's blast radius.
        assert src.count("_record_denial(") == 2
        assert "_record_denial(" in inspect.getsource(approval._finalize_smart_denial)
        # approve_session carries the RESET, never a record:
        approve_src = inspect.getsource(approval.approve_session)
        assert "_reset_denials" in approve_src
        assert "_record_denial" not in approve_src
        for other in ("check_dangerous_command", "prompt_dangerous_approval",
                      "check_all_command_guards"):
            assert "_record_denial(" not in inspect.getsource(getattr(approval, other))

        # and behaviourally: a manual-mode run records nothing
        monkeypatch.setenv("intellect_INTERACTIVE", "1")
        monkeypatch.setattr(approval, "get_current_session_key",
                            lambda default="default": "sess-manual")
        monkeypatch.setattr(approval, "is_approved", lambda *a, **k: False)
        monkeypatch.setattr(approval, "_get_approval_mode", lambda: "manual")
        monkeypatch.setattr(approval, "prompt_dangerous_approval",
                            lambda *a, **k: {"approved": False,
                                             "message": "manual deny"})
        approval.check_all_command_guards(COMMAND, env_type="local")
        assert approval._denial_tally.get("sess-manual") is None

    def test_threshold_zero_disables_breaker(self, monkeypatch):
        monkeypatch.setattr(approval, "_get_denial_breaker_threshold",
                            lambda: 0)
        message = ""
        for _ in range(5):
            message = _check(monkeypatch)["message"]
        assert "DENIAL BREAKER" not in message

    def test_tally_table_is_bounded(self):
        for i in range(approval._DENIAL_TALLY_MAX_SESSIONS + 10):
            approval._record_denial(f"sess-{i}")
        assert len(approval._denial_tally) == approval._DENIAL_TALLY_MAX_SESSIONS
        # the LEAST recently denied sessions were evicted
        assert "sess-0" not in approval._denial_tally
        assert "sess-9" not in approval._denial_tally
        assert f"sess-{approval._DENIAL_TALLY_MAX_SESSIONS + 9}" in approval._denial_tally

    def test_breaker_is_text_only_guardian_still_consulted(self, monkeypatch):
        """Ruling #22: no hard stop — the reviewer must still be called on
        a post-threshold request."""
        calls = []

        def _deny(c, d):
            calls.append(1)
            return "deny"

        monkeypatch.setenv("intellect_INTERACTIVE", "1")
        monkeypatch.setattr(approval, "get_current_session_key",
                            lambda default="default": "sess-breaker")
        monkeypatch.setattr(approval, "is_approved", lambda *a, **k: False)
        monkeypatch.setattr(approval, "_get_approval_mode", lambda: "smart")
        monkeypatch.setattr(approval, "_smart_approve", _deny)
        for _ in range(4):
            approval.check_all_command_guards(COMMAND, env_type="local")
        assert len(calls) == 4


class TestResetPoints:
    def test_approve_permanent_has_no_orphan_reset(self):
        """approve_permanent takes no session key; its tally reset is the
        paired approve_session call (documented in the source)."""
        src = inspect.getsource(approval.approve_permanent)
        assert "_reset_denials" not in src

    def test_approve_session_resets(self):
        approval._record_denial("sess-reset")
        approval.approve_session("sess-reset", "pattern")
        assert approval._denial_tally.get("sess-reset") is None

    def test_clear_session_resets_tally(self):
        """Q-AR2-01: /new (clear_session) must not leave a stale denial
        streak on a reused session key."""
        approval._record_denial("sess-clear")
        assert approval._denial_tally.get("sess-clear") == 1
        approval.clear_session("sess-clear")
        assert approval._denial_tally.get("sess-clear") is None
