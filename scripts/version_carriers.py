#!/usr/bin/env python3
"""Version-carrier registry for SemVer releases.

Single source of truth: ``pyproject.toml`` ``[project].version``.  Every other
file that must carry the same version is listed in ``CARRIERS`` below; the
whole table is mechanical — one entry per (file, anchor) with an expected
match count.

Used by:
  * ``scripts/release_semver.py``  (plan / apply subcommands)
  * ``tests/scripts/test_version_carriers.py`` (consistency + discovery gate)

Design rules (see docs/plans/2026-12-12-intellect-improvement-plan… RL-01):
  * Anchored kinds rewrite by locating the exact line/block — lockfiles are
    NEVER regenerated wholesale (third-party entries may share the version).
  * Each anchor records its expected match count; ``apply_bump`` fails loudly
    when reality disagrees, and is idempotent (a carrier already at the new
    version counts as applied).
  * ``discover_unknown_carriers`` scans the repo for the current version
    string outside the table so future carriers cannot be added without
    registering them.

Known limitation: anchored patterns use ``$`` line anchors, so a CRLF
checkout (Windows autocrlf) fails consistency/apply loudly. LF checkouts
(CI) are the authoritative environment; a CRLF failure is a false alarm,
not a drift.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


# ── Carrier table ────────────────────────────────────────────────────────
# kind "anchor": ``patterns`` is a list of (regex, expected_count); the regex
# carries an ``{old}`` placeholder instantiated with the escaped version for
# matching.  Lockfiles are anchored by package name so third-party entries
# that happen to share the version never match.
# kind "global": every occurrence of the exact version string counts; the
# consistency check requires the current version to appear at least once,
# and apply replaces all of them.


@dataclass(frozen=True)
class Carrier:
    path: str
    kind: str  # "anchor" | "global"
    patterns: tuple[tuple[str, int], ...] = field(default=())

    @property
    def flexible(self) -> bool:
        return self.kind == "global"


def _c(path: str, patterns: tuple[tuple[str, int], ...]) -> Carrier:
    return Carrier(path=path, kind="anchor", patterns=patterns)


def _g(path: str) -> Carrier:
    return Carrier(path=path, kind="global")


CARRIERS: tuple[Carrier, ...] = (
    # ── Python & Rust ────────────────────────────────────────────────
    _c("pyproject.toml", ((r'(?m)^version = "{old}"$', 1),)),
    _c("rust-core/Cargo.toml", ((r'(?m)^version = "{old}"$', 1),)),
    _c(
        "rust-core/Cargo.lock",
        ((r'(name = "intellect-community-core"\nversion = "){old}(")', 1),),
    ),
    _c(
        "uv.lock",
        ((r'(name = "intellect-agent"\nversion = "){old}(")', 1),),
    ),
    _c(
        "intellect_community_core/__init__.py",
        ((r'(_EXPECTED_RUST_CORE_VERSION = "){old}(")', 1),),
    ),
    _c(
        "acp_registry/agent.json",
        (
            (r'("version": "){old}(")', 1),
            (r'("package": "intellect-agent\[acp]==){old}(")', 1),
        ),
    ),
    # ── Node (name-anchored so third-party 0.7.4 deps never match) ──
    _c("package.json", ((r'(?m)^  "version": "{old}",$', 1),)),
    _c("ui-tui/package.json", ((r'(?m)^  "version": "{old}",$', 1),)),
    _c("website/package.json", ((r'(?m)^  "version": "{old}",$', 1),)),
    _c(
        "package-lock.json",
        (
            (r'("name": "intellect-agent",\n  "version": "){old}(")', 1),
            (r'("name": "intellect-agent",\n      "version": "){old}(")', 1),
        ),
    ),
    _c(
        "ui-tui/package-lock.json",
        (
            (r'("name": "intellect-tui",\n  "version": "){old}(")', 1),
            (r'("name": "intellect-tui",\n      "version": "){old}(")', 1),
        ),
    ),
    _c(
        "website/package-lock.json",
        (
            (r'("name": "website",\n  "version": "){old}(")', 1),
            (r'("name": "website",\n      "version": "){old}(")', 1),
        ),
    ),
    # ── Containers & deployment ─────────────────────────────────────
    _c("Dockerfile", ((r"(?m)^ARG INTELLECT_(?:RUST_)?VERSION={old}$", 2),)),
    _g("docker-compose.yml"),
    _g("packaging/docker/docker-compose.example.yml"),
    _g("deploy/k8s/intellect-agent-allinone.yaml"),
    _g("deploy/k8s/intellect-agent-lyf.yaml"),
    # ── Docs ─────────────────────────────────────────────────────────
    _g("docs/packaging/docker.md"),
    _g("docs/architecture/rust-python-interaction.md"),
)

CARRIER_PATHS: tuple[str, ...] = tuple(dict.fromkeys(c.path for c in CARRIERS))

# Files that legitimately contain the version string but are NOT carriers.
# ``discover_unknown_carriers`` skips these (and anything under DISCOVERY_SKIP_DIRS).
DISCOVERY_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "target",
    "build",
    ".ruff_cache",
    ".pytest_cache",
    "site-packages",
    "intellect_agent.egg-info",  # build artifact, regenerated from pyproject
    "docs/plans",  # internal planning prose, not release output
    "tests",  # test fixtures/prose, never release output
}
DISCOVERY_SKIP_FILES = {
    "webui/quartz/_quartz/package-lock.json",  # vendored upstream lock, own versioning
    "scripts/version_carriers.py",  # this registry (comments may cite versions)
    "scripts/release_semver.py",  # the release tool itself
    # Maintainer docs use the pending release as an example (e.g. v0.7.5).
    "AGENTS.md",
    "docs/release-chain-manual.md",
    # Historical gate-1 drill note cites v0.7.4.
    ".github/workflows/gitee-release.yml",
}

BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".so",
    ".whl",
    ".zip",
    ".tar",
    ".gz",
    ".ttf",
    ".woff",
    ".woff2",
    ".icns",
    ".pdf",
    ".sigstore",
}


# ── Helpers ──────────────────────────────────────────────────────────────


def read_pyproject_version(root: Path) -> str:
    """Read the canonical version from <root>/pyproject.toml."""
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    if not m:
        raise ValueError("pyproject.toml: no [project].version line found")
    return m.group(1)


def _carrier_text(root: Path, carrier: Carrier) -> str:
    path = root / carrier.path
    if not path.exists():
        raise FileNotFoundError(f"carrier file missing: {carrier.path}")
    return path.read_text(encoding="utf-8", errors="strict")


def check_consistency(root: Path, reader=None) -> list[str]:
    """Return a list of human-readable mismatches; empty means consistent.

    ``reader(rel_path) -> str`` overrides file reads, letting callers verify
    the tree of a specific commit (``git show <sha>:<path>``) instead of the
    working tree.
    """
    version = read_pyproject_version(root)
    problems: list[str] = []
    for carrier in CARRIERS:
        try:
            text = reader(carrier.path) if reader else _carrier_text(root, carrier)
        except FileNotFoundError as e:
            problems.append(str(e))
            continue
        if carrier.flexible:
            if version not in text:
                problems.append(f"{carrier.path}: does not contain version {version!r}")
            continue
        for pattern, expected in carrier.patterns:
            pat = pattern.format(old=re.escape(version))
            hits = len(re.findall(pat, text))
            if hits != expected:
                problems.append(
                    f"{carrier.path}: pattern {pattern!r} matches version "
                    f"{version} {hits} time(s), expected {expected}"
                )
    return problems


def plan_bump(root: Path, new_version: str) -> list[tuple[str, str, str]]:
    """Return (path, current_description, new_version) rows for printing."""
    version = read_pyproject_version(root)
    rows: list[tuple[str, str, str]] = []
    for carrier in CARRIERS:
        try:
            text = _carrier_text(root, carrier)
        except FileNotFoundError:
            rows.append((carrier.path, "<file missing>", new_version))
            continue
        if carrier.flexible:
            n = text.count(version)
            rows.append((carrier.path, f"{version} ×{n}", new_version))
            continue
        # Show the first anchored current value.
        first = carrier.patterns[0][0]
        cur = re.search(first.format(old=re.escape(version)), text)
        rows.append((
            carrier.path,
            cur.group(0) if cur else f"<{version} not found>",
            new_version,
        ))
    return rows


def apply_bump(root: Path, new_version: str) -> list[str]:
    """Rewrite every carrier to *new_version*; return a per-file report.

    Idempotent: a carrier already at *new_version* (old pattern 0 hits, new
    pattern at expected hits / global new present) is reported as "already".
    Raises ValueError with a per-carrier report when an anchored carrier
    cannot be satisfied — already-rewritten files stay on disk and a rerun
    completes the rest.
    """
    old_version = read_pyproject_version(root)
    if old_version == new_version:
        return [f"all carriers already at {new_version} — nothing to do"]
    if not SEMVER_RE.match(new_version):
        raise ValueError(f"target version {new_version!r} is not X.Y.Z")

    report: list[str] = []
    failures: list[str] = []
    for carrier in CARRIERS:
        path = root / carrier.path
        if not path.exists():
            failures.append(f"{carrier.path}: file missing")
            continue
        text = path.read_text(encoding="utf-8")
        if carrier.flexible:
            n_old = text.count(old_version)
            n_new = text.count(new_version)
            if n_old == 0:
                report.append(
                    f"{carrier.path}: already at {new_version} (×{n_new})"
                    if n_new
                    else f"{carrier.path}: neither {old_version} nor {new_version} present"
                )
                if n_new == 0:
                    failures.append(f"{carrier.path}: version string not found")
                continue
            path.write_text(text.replace(old_version, new_version), encoding="utf-8")
            report.append(f"{carrier.path}: {old_version} → {new_version} (×{n_old})")
            continue

        changed = 0
        for pattern, expected in carrier.patterns:
            old_pat = pattern.format(old=re.escape(old_version))
            old_hits = len(re.findall(old_pat, text))
            if old_hits == expected:
                # Rewrite the old version inside the matched span itself — the
                # span contains it by construction and the surrounding context
                # is fixed text, so this can never touch a neighbouring entry.
                text = re.sub(
                    old_pat,
                    lambda m: m.group(0).replace(old_version, new_version),
                    text,
                )
                changed += expected
                continue
            new_hits = len(re.findall(pattern.format(old=re.escape(new_version)), text))
            if old_hits == 0 and new_hits == expected:
                changed += 0  # already applied
                continue
            failures.append(
                f"{carrier.path}: pattern {pattern!r} — found {old_hits} × "
                f"{old_version} and {new_hits} × {new_version}, expected "
                f"old ×{expected} or already-applied new ×{expected}"
            )
        if not any(f.startswith(f"{carrier.path}:") for f in failures):
            if changed:
                path.write_text(text, encoding="utf-8")
                report.append(
                    f"{carrier.path}: {old_version} → {new_version} ({changed} anchor(s))"
                )
            else:
                report.append(f"{carrier.path}: already at {new_version}")
    if failures:
        raise ValueError("carrier bump failed:\n  " + "\n  ".join(failures))
    return report


def discover_unknown_carriers(root: Path, version: str | None = None) -> list[str]:
    """Repo files containing *version* that are neither carriers nor whitelisted."""
    if version is None:
        version = read_pyproject_version(root)
    carrier_paths = set(CARRIER_PATHS)
    unknown: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        parts = set(path.relative_to(root).parts)
        if parts & DISCOVERY_SKIP_DIRS or rel.startswith("docs/plans/"):
            continue
        if rel in carrier_paths or rel in DISCOVERY_SKIP_FILES:
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        if rel.startswith("tests/e2e-tests/"):
            continue
        try:
            if path.stat().st_size > 4 * 1024 * 1024:
                continue
            if version in path.read_text(encoding="utf-8", errors="ignore"):
                unknown.append(rel)
        except OSError:
            continue
    return unknown
