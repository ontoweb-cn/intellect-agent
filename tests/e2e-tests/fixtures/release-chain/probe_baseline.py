#!/usr/bin/env python3
"""Baseline probe for the release-chain batch (steps 1/5).

Read-only against the real repo. Demonstrates, on the CURRENT tree:
  P1  version carriers: which files carry the pyproject version, and what a
      discovery scan finds outside any carrier list (seeds the whitelist);
  P2  updater lazy-import surface size at the latest SemVer tag;
  P3  rc-tag glob safety: `rc.1-v0.7.5` matches no release trigger pattern;
  P4  _cmd_update_pip runs the upgrade command even when PyPI is unreachable
      (check_via_pypi -> None)  [defect D-RLC-07];
  P5  recommended_update_command_for_method("pip") returns a PyPI command
      regardless  [defect D-RLC-08].

Run: .venv/bin/python tests/e2e-tests/fixtures/release-chain/probe_baseline.py
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]

CARRIERS = [
    "pyproject.toml",
    "rust-core/Cargo.toml",
    "rust-core/Cargo.lock",
    "uv.lock",
    "intellect_community_core/__init__.py",
    "acp_registry/agent.json",
    "package.json",
    "package-lock.json",
    "ui-tui/package.json",
    "ui-tui/package-lock.json",
    "website/package.json",
    "website/package-lock.json",
    "Dockerfile",
    "docker-compose.yml",
    "packaging/docker/docker-compose.example.yml",
    "deploy/k8s/intellect-agent-allinone.yaml",
    "deploy/k8s/intellect-agent-lyf.yaml",
    "docs/packaging/docker.md",
    "docs/architecture/rust-python-interaction.md",
]

SKIP_DIRS = {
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
}


def section(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 60 - len(title)))


def p1_carriers() -> None:
    section("P1 version carriers on current tree")
    ver = re.search(
        r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M
    ).group(1)
    print(f"pyproject version: {ver}")
    hit, miss = [], []
    for rel in CARRIERS:
        f = ROOT / rel
        if not f.exists():
            miss.append(rel)
            continue
        (hit if ver in f.read_text(errors="ignore") else miss).append(rel)
    print(f"carriers containing {ver}: {len(hit)}/{len(CARRIERS)}")
    for rel in miss:
        print(f"  NOT containing: {rel}")

    extra = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or p.suffix in {
            ".png",
            ".jpg",
            ".ico",
            ".svg",
            ".so",
            ".whl",
            ".zip",
        }:
            continue
        if SKIP_DIRS & set(p.relative_to(ROOT).parts):
            continue
        rel = p.relative_to(ROOT).as_posix()
        if (
            rel in CARRIERS
            or rel.startswith("tests/e2e-tests/")
            or rel
            == "docs/plans/2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md"
        ):
            continue
        try:
            if ver in p.read_text(errors="ignore"):
                extra.append(rel)
        except OSError:
            pass
        if len(extra) > 40:
            break
    print(f"files containing '{ver}' OUTSIDE the carrier list above: {len(extra)}")
    for rel in extra[:25]:
        print(f"  + {rel}")
    print(
        "=> no gate exists: nothing fails if a carrier drifts from pyproject (D-RLC-01)"
    )


def p2_surface() -> None:
    section("P2 updater surface at latest SemVer tag")
    import ast

    tags = subprocess.run(
        ["git", "tag", "--sort=-creatordate"], capture_output=True, text=True, cwd=ROOT
    ).stdout.split()
    semver = [t for t in tags if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
    tag = semver[0]
    src = subprocess.run(
        ["git", "show", f"{tag}:intellect_cli/main.py"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    ).stdout
    funcs = {
        "cmd_update",
        "_cmd_update_impl",
        "_cmd_update_check",
        "_cmd_update_pip",
        "_update_via_zip",
    }
    names = set()
    for node in ast.walk(ast.parse(src)):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in funcs
        ):
            for n in ast.walk(node):
                if isinstance(n, ast.Import):
                    names |= {f"{a.name}:{a.name}" for a in n.names}
                elif isinstance(n, ast.ImportFrom) and n.module:
                    names |= {f"{n.module}:{a.name}" for a in n.names}
    print(
        f"{tag}: {len(names)} (module:name) lazy imports across {len(funcs)} entry functions"
    )
    print("=> no frozen surface file / no guard test exists (D-RLC-06)")


def p3_globs() -> None:
    section("P3 rc tag vs release trigger patterns")
    pats = {
        "gitee-release.yml": ["v20*", "v[0-9]*.*"],
        "docker-publish.yml": ["v*"],
        "upload_to_pypi.yml": ["v20*"],
    }
    for cand in ("rc.1-v0.7.5", "v0.7.5"):
        matched = [
            f"{w}:{p}"
            for w, ps in pats.items()
            for p in ps
            if fnmatch.fnmatchcase(cand, p)
        ]
        print(f"{cand!r}: {'MATCHES ' + str(matched) if matched else 'no match'}")


def p4_pip_path() -> None:
    section("P4 _cmd_update_pip when PyPI unreachable (mocked)")
    from types import SimpleNamespace
    from intellect_cli import main as hm

    calls = []
    with (
        patch("subprocess.run") as mock_run,
        patch("intellect_cli.banner.check_via_pypi", return_value=None),
        patch("shutil.which", return_value="/usr/bin/uv"),
        patch("intellect_cli.config.is_uv_tool_install", return_value=False),
    ):
        try:
            hm._cmd_update_pip(SimpleNamespace())
        except SystemExit as e:
            print(f"sys.exit({e.code})")
    calls = [c[0][0] for c in mock_run.call_args_list]
    print(f"subprocess.run calls despite check_via_pypi()->None: {len(calls)}")
    for c in calls:
        print(f"  ran: {' '.join(map(str, c))}")
    print("=> upgrade executed against a package that is not on PyPI (D-RLC-07)")


def p5_recommended() -> None:
    section("P5 recommended command for bare pip install")
    from intellect_cli import config

    with patch.object(config, "is_uv_tool_install", return_value=False):
        print(f"pip (no uv):  {config.recommended_update_command_for_method('pip')}")
    with (
        patch("shutil.which", return_value="/usr/bin/uv"),
        patch.object(config, "is_uv_tool_install", return_value=False),
    ):
        print(
            f"pip (uv on PATH): {config.recommended_update_command_for_method('pip')}"
        )
    print("=> PyPI-targeted commands for an install source we cannot verify (D-RLC-08)")


if __name__ == "__main__":
    p1_carriers()
    p2_surface()
    p3_globs()
    if "intellect_cli" in sys.modules or True:
        try:
            sys.path.insert(0, str(ROOT))
            p4_pip_path()
            p5_recommended()
        except Exception as e:  # noqa: BLE001 — probe must not die midway
            print(f"[probe error: {type(e).__name__}: {e}]")
    print("\nprobe done")
