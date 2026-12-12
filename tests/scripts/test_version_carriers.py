"""RL-01: version-carrier consistency and discovery gate.

Behaviour contract (see docs/plans/2026-12-12-intellect-improvement-plan… RL-01):
  * every carrier in scripts/version_carriers.py records the pyproject version;
  * the discovery scan finds no unregistered file carrying the version string;
  * apply_bump rewrites all carriers, is idempotent, and fails loudly on a
    tampered carrier.

The real-tree tests run read-only against this checkout; the temp-tree tests
use the minimal fixture from tests/scripts/conftest.py.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import version_carriers as vc  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


# ── real checkout (read-only) ────────────────────────────────────────────


def test_all_carrier_files_exist():
    missing = [c.path for c in vc.CARRIERS if not (REPO_ROOT / c.path).exists()]
    assert missing == [], f"carrier table lists missing files: {missing}"


def test_real_tree_is_consistent():
    problems = vc.check_consistency(REPO_ROOT)
    assert problems == [], f"version carriers drifted from pyproject: {problems}"


def test_discovery_finds_no_unknown_carriers():
    unknown = vc.discover_unknown_carriers(REPO_ROOT)
    assert unknown == [], (
        "files carry the current version but are not in the carrier table "
        f"(register them or whitelist them): {unknown}"
    )


# ── apply_bump on the minimal fixture tree ───────────────────────────────


def test_apply_bump_rewrites_all_carriers(carrier_tree):
    root = carrier_tree(version="0.7.4")
    report = vc.apply_bump(root, "0.7.5")
    assert vc.read_pyproject_version(root) == "0.7.5"
    assert vc.check_consistency(root) == []
    assert len(report) == len(vc.CARRIERS)
    # A name-anchored lockfile entry moved; the third-party entry did not.
    cargo_lock = (root / "rust-core/Cargo.lock").read_text()
    assert 'name = "some-other-crate"\nversion = "1.0.0"' in cargo_lock
    assert 'name = "intellect-community-core"\nversion = "0.7.5"' in cargo_lock
    # ACP manifest keeps version and uvx pin in lockstep.
    import json

    manifest = json.loads((root / "acp_registry/agent.json").read_text())
    assert manifest["version"] == "0.7.5"
    assert manifest["distribution"]["uvx"]["package"] == "intellect-agent[acp]==0.7.5"


def test_plan_bump_reports_missing_carriers_instead_of_crashing(carrier_tree):
    """Q-R-08: a missing carrier file is a report row, not a traceback."""
    import shutil

    root = carrier_tree(version="0.7.4")
    shutil.rmtree(root / "rust-core")
    rows = vc.plan_bump(root, "0.7.5")
    missing = {path for path, current, _ in rows if current == "<file missing>"}
    assert missing == {"rust-core/Cargo.toml", "rust-core/Cargo.lock"}
    assert len(rows) == len(vc.CARRIERS)


def test_apply_bump_is_idempotent(carrier_tree):
    root = carrier_tree(version="0.7.4")
    vc.apply_bump(root, "0.7.5")
    report = vc.apply_bump(root, "0.7.5")
    assert report == ["all carriers already at 0.7.5 — nothing to do"]


def test_apply_bump_rejects_non_semver_target(carrier_tree):
    root = carrier_tree(version="0.7.4")
    with pytest.raises(ValueError, match="not X.Y.Z"):
        vc.apply_bump(root, "0.8")


def test_apply_bump_fails_loudly_on_tampered_carrier(carrier_tree):
    root = carrier_tree(version="0.7.4")
    compose = root / "docker-compose.yml"
    compose.write_text(compose.read_text().replace("0.7.4", "0.7.3"))
    with pytest.raises(ValueError, match="docker-compose.yml"):
        vc.apply_bump(root, "0.7.5")


def test_consistency_detects_drift_in_anchored_carrier(carrier_tree):
    root = carrier_tree(version="0.7.4")
    init = root / "intellect_community_core/__init__.py"
    init.write_text('_EXPECTED_RUST_CORE_VERSION = "0.7.3"\n')
    problems = vc.check_consistency(root)
    assert any("intellect_community_core/__init__.py" in p for p in problems)


# ── discovery on a fixture tree ──────────────────────────────────────────


def test_discovery_flags_unregistered_file(carrier_tree):
    root = carrier_tree(version="0.7.4")
    (root / "some_new_thing.txt").write_text("references version 0.7.4 here\n")
    unknown = vc.discover_unknown_carriers(root)
    assert unknown == ["some_new_thing.txt"]


def test_discovery_respects_whitelist(carrier_tree):
    root = carrier_tree(version="0.7.4")
    (root / "some_new_thing.txt").write_text("references version 0.7.4 here\n")
    (root / "docs/plans").mkdir(parents=True)
    (root / "docs/plans/note.md").write_text("mentions 0.7.4 in prose\n")
    (root / "webui/quartz/_quartz").mkdir(parents=True)
    (root / "webui/quartz/_quartz/package-lock.json").write_text('{"version": "0.7.4"}')
    unknown = vc.discover_unknown_carriers(root)
    assert unknown == ["some_new_thing.txt"]


# ── release_semver.bump_version (pure) ───────────────────────────────────


def _load_semver_module():
    spec = importlib.util.spec_from_file_location(
        "_release_semver_under_test", _SCRIPTS / "release_semver.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("part", "expected"),
    [("patch", "0.7.5"), ("minor", "0.8.0"), ("major", "1.0.0")],
)
def test_bump_version(part, expected):
    module = _load_semver_module()
    assert module.bump_version("0.7.4", part) == expected


def test_tag_regexes():
    module = _load_semver_module()
    assert module.parse_rc("rc.1-v0.7.4") == (1, "0.7.4")
    assert module.parse_rc("rc.12-v1.2.3") == (12, "1.2.3")
    assert module.parse_rc("v0.7.4") is None
    assert module.parse_rc("abandoned-rc.1-v0.7.4") is None
    assert module.FINAL_TAG_RE.match("v0.7.4")
    assert not module.FINAL_TAG_RE.match("rc.1-v0.7.4")
