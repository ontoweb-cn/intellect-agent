"""RL-03: the updater lazy-import surface stays importable.

An old ``intellect update`` process lazy-imports from the NEW tree after the
checkout is replaced mid-update (see scripts/audit_updater_surface.py).  The
fixture freezes every (module, name) the entry functions imported across the
support window of release tags.  This file enforces the freeze:

  * every frozen module still imports and every frozen attribute exists
    (alias shims count — that is exactly what the runbook asks for);
  * the fixture's tag set still covers the support window the rule computes
    today, so the window cannot shrink silently;
  * the checker itself detects a broken name (rename test on synthetic data).

This is a behaviour contract, not a data snapshot: ADDING lazy imports never
fails this file; only removing/renaming a frozen name does.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = REPO_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import audit_updater_surface as audit  # noqa: E402

FIXTURE = audit.load_surface()


def test_fixture_exists_and_is_non_empty():
    assert FIXTURE["tags"], "surface fixture has no tags"
    assert FIXTURE["entries"], "surface fixture has no frozen entries"


def test_frozen_names_import_on_the_current_tree():
    failures = audit.check_entries(FIXTURE["entries"], repo_root=REPO_ROOT)
    # All-skipped must fail loudly: every entry failing means the surface is
    # unvalidatable, not fine.
    assert len(failures) != len(FIXTURE["entries"]) or not FIXTURE["entries"], (
        "every frozen entry failed to import — surface cannot be validated:\n"
        + "\n".join(failures[:20])
    )
    assert failures == [], (
        "frozen updater names broke on the current tree "
        "(keep a shim, or shrink the support window deliberately and "
        "regenerate the fixture):\n" + "\n".join(failures)
    )


def test_fixture_covers_the_support_window():
    expected = set(
        audit.support_window(
            REPO_ROOT,
            window_months=FIXTURE["rule"]["window_months"],
            min_tags=FIXTURE["rule"]["min_tags"],
        )
    )
    assert expected, (
        "support window is empty — no SemVer tags are visible to git; "
        "the test checkout must fetch tags (fetch-tags: true)"
    )
    recent = {
        tag
        for _, tag in audit.semver_tags(REPO_ROOT)[: FIXTURE["rule"]["min_tags"]]
    }
    assert recent <= expected, (
        "support window omitted the most recent release tags: "
        f"{sorted(recent - expected)}"
    )
    recorded = set(FIXTURE["tags"])
    missing = expected - recorded
    assert not missing, (
        "release tags entered the support window but are not in the frozen "
        f"surface — regenerate via scripts/audit_updater_surface.py --write: {sorted(missing)}"
    )


def test_check_entries_detects_a_broken_name():
    entries = [
        {"module": "json", "name": "loads"},
        {"module": "json", "name": "definitely_not_an_attribute"},
        {"module": "json", "name": None},
    ]
    failures = audit.check_entries(entries)
    assert len(failures) == 1
    assert "definitely_not_an_attribute" in failures[0]


def test_check_entries_detects_a_broken_module():
    entries = [{"module": "no_such_module_for_e2e_probe", "name": None}]
    failures = audit.check_entries(entries)
    assert len(failures) == 1
    assert "import failed" in failures[0]


def test_check_entries_tolerates_windows_only_import_off_windows():
    if sys.platform == "win32":
        pytest.skip("platform-specific check runs off-Windows")
    entries = [{"module": "ctypes", "name": "wintypes"}]
    assert audit.check_entries(entries) == []


def test_support_window_rule_pins_the_contract():
    """The window rule itself: SemVer tags only, window + min-tags honoured."""
    tags = audit.semver_tags(REPO_ROOT)
    assert tags, "no SemVer tags in this repo"
    import re

    for _, tag in tags:
        assert re.fullmatch(r"v\d+\.\d+\.\d+", tag)
    window = audit.support_window(REPO_ROOT, window_months=0, min_tags=3)
    assert len(window) == 3, "a zero-month window must still return min_tags newest"
