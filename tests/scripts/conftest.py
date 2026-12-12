"""Shared builders for the release-chain tests (RL-01/RL-02).

``write_carrier_tree`` lays down minimal versions of all 19 version-carrier
files so ``scripts/version_carriers.py`` and ``scripts/release_semver.py``
can run against a throwaway tree.  ``release_repo`` wraps it in a real git
repository with two bare "remotes" (local paths, no network): ``github``
(the promotion/tag remote) and ``origin`` (the gitee mirror).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

TEMPLATES: dict[str, str] = {
    "pyproject.toml": '[project]\nname = "intellect-agent"\nversion = "{v}"\n',
    "rust-core/Cargo.toml": '[package]\nname = "intellect-community-core"\nversion = "{v}"\n',
    "rust-core/Cargo.lock": (
        '[[package]]\nname = "some-other-crate"\nversion = "1.0.0"\n\n'
        '[[package]]\nname = "intellect-community-core"\nversion = "{v}"\n'
        "dependencies = []\n"
    ),
    "uv.lock": '[[package]]\nname = "intellect-agent"\nversion = "{v}"\nsource = {{ editable = "." }}\n',
    "intellect_community_core/__init__.py": '_EXPECTED_RUST_CORE_VERSION = "{v}"\n',
    "acp_registry/agent.json": "",  # written as JSON below
    "package.json": '{{\n  "name": "intellect-agent",\n  "version": "{v}",\n  "private": true\n}}\n',
    "ui-tui/package.json": '{{\n  "name": "intellect-tui",\n  "version": "{v}",\n  "private": true\n}}\n',
    "website/package.json": '{{\n  "name": "website",\n  "version": "{v}",\n  "private": true\n}}\n',
    "package-lock.json": (
        '{{\n  "name": "intellect-agent",\n  "version": "{v}",\n  "lockfileVersion": 3,\n'
        '  "packages": {{\n    "": {{\n      "name": "intellect-agent",\n      "version": "{v}"\n    }}\n  }}\n}}\n'
    ),
    "ui-tui/package-lock.json": (
        '{{\n  "name": "intellect-tui",\n  "version": "{v}",\n  "lockfileVersion": 3,\n'
        '  "packages": {{\n    "": {{\n      "name": "intellect-tui",\n      "version": "{v}"\n    }}\n  }}\n}}\n'
    ),
    "website/package-lock.json": (
        '{{\n  "name": "website",\n  "version": "{v}",\n  "lockfileVersion": 3,\n'
        '  "packages": {{\n    "": {{\n      "name": "website",\n      "version": "{v}"\n    }}\n  }}\n}}\n'
    ),
    "Dockerfile": "FROM scratch\nARG INTELLECT_VERSION={v}\nARG INTELLECT_RUST_VERSION={v}\n",
    "docker-compose.yml": "services:\n  app:\n    image: ontoweb/intellect-agent:{v}\n",
    "packaging/docker/docker-compose.example.yml": "services:\n  app:\n    image: ontoweb/intellect-agent:{v}\n",
    "deploy/k8s/intellect-agent-allinone.yaml": "spec:\n  containers:\n    - image: hub.example/intellect/intellect-agent:{v}\n",
    "deploy/k8s/intellect-agent-lyf.yaml": "spec:\n  containers:\n    - image: hub.example/intellect/intellect-agent:{v}\n",
    "docs/packaging/docker.md": "# Docker\n\nPull `ontoweb/intellect-agent:{v}` today; version {v} is current.\n",
    "docs/architecture/rust-python-interaction.md": "# Rust bridge\n\nThe handshake expects {v} on both sides.\n",
    # Claim-freshness inputs (not carriers themselves)
    "nix/tui.nix": '{{\n  npmDeps = {{\n    hash = "sha256-e2e-fixture";\n  }};\n}}\n',
}


def write_carrier_tree(root: Path, version: str) -> None:
    for rel, template in TEMPLATES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel == "acp_registry/agent.json":
            manifest = {
                "id": "intellect-agent",
                "name": "Intellect Agent",
                "version": version,
                "description": "fixture",
                "distribution": {
                    "uvx": {
                        "package": f"intellect-agent[acp]=={version}",
                        "args": ["intellect-acp"],
                    }
                },
            }
            path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        else:
            path.write_text(template.format(v=version), encoding="utf-8")


def _git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=str(root)
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def make_release_repo(root: Path, version: str = "0.7.4") -> Path:
    """A git repo with the carrier tree committed and two bare path-remotes."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "E2E Release Bot")
    _git(root, "config", "user.email", "release-e2e@example.invalid")
    write_carrier_tree(root, version)
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "initial carrier tree")
    for name in ("github", "origin"):
        bare = root.parent / f"{root.name}-{name}.git"
        bare.mkdir(exist_ok=True)
        _git(bare, "init", "--bare", "-b", "main")
        _git(root, "remote", "add", name, str(bare))
    _git(root, "push", "github", "main")
    return root


@pytest.fixture
def carrier_tree(tmp_path: Path):
    """Factory: write the minimal carrier tree at *version* into a directory."""

    def _make(dirname: str = "repo", version: str = "0.7.4") -> Path:
        root = tmp_path / dirname
        root.mkdir(parents=True)
        write_carrier_tree(root, version)
        return root

    return _make


@pytest.fixture
def release_repo(tmp_path: Path):
    """Factory: a committed git repo with local-path bare remotes github/origin."""

    def _make(version: str = "0.7.4") -> Path:
        return make_release_repo(
            tmp_path / f"repo-{abs(hash(tmp_path)) % 10000}-{version.replace('.', '')}",
            version,
        )

    return _make
