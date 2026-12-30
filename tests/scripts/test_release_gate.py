"""RL-02: rc claim gate — lifecycle, tag-glob safety, and workflow wiring.

Behaviour contract (docs/plans/2026-12-12-intellect-improvement-plan… RL-02):
  * claim validates four things (remote-main ancestry, carrier consistency,
    clean tree, nix-hash freshness) and creates exactly one open rc tag,
    pushed to the github remote only;
  * abandon marks and frees the version; re-claim increments N;
  * mirror refuses until gitee's main contains the commit and the final tag
    is annotated;
  * `rc.*-v*` tags match NO release pipeline trigger pattern;
  * release-gate.yml reuses tests.yml / gitee-release.yml and promotes only
    after all lanes succeed.

Git tests run real `git` against throwaway repos with local-path bare
"remotes" — no network anywhere.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import release_semver as rs  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

yaml = pytest.importorskip("yaml")


def _on(wf: dict) -> dict:
    """yaml parses the bare key `on:` as boolean True (YAML 1.1)."""
    return wf["on"] if "on" in wf else wf[True]


def expect_exit(capsys, fn, *args, **kwargs) -> str:
    """Assert fn dies (SystemExit) and return its printed message."""
    with pytest.raises(SystemExit):
        fn(*args, **kwargs)
    return capsys.readouterr().out


def _git(root: Path, *args: str, check: bool = True, env_extra: dict | None = None):
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "E2E",
        "GIT_AUTHOR_EMAIL": "e2e@example.invalid",
        "GIT_COMMITTER_NAME": "E2E",
        "GIT_COMMITTER_EMAIL": "e2e@example.invalid",
    })
    if env_extra:
        env.update(env_extra)
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=str(root), env=env
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def _bare_remote(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "--bare", "-b", "main")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    from conftest import make_release_repo  # tests/scripts/conftest.py

    return make_release_repo(root)


@pytest.fixture
def rs_repo(repo: Path) -> Path:
    return repo


# ── claim ────────────────────────────────────────────────────────────────


def test_claim_happy_path_pushes_rc_tag_to_github_only(repo: Path):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)

    assert rs.local_tags(repo, "rc.*-v*") == ["rc.1-v0.7.4"]
    assert _git(repo, "cat-file", "-t", "rc.1-v0.7.4").stdout.strip() == "tag"
    # pushed to github (the claim remote)…
    github_tags = _git(repo, "ls-remote", "github", "refs/tags/rc.1-v0.7.4").stdout
    assert "rc.1-v0.7.4" in github_tags
    # …and nowhere near the gitee mirror.
    gitee_tags = _git(repo, "ls-remote", "origin", "refs/tags/rc.*").stdout
    assert gitee_tags == ""
    # annotated tag message carries the claim metadata
    message = _git(repo, "tag", "-l", "rc.1-v0.7.4", "--format=%(contents)").stdout
    assert f"commit: {sha}" in message


def test_claim_rejects_commit_not_on_remote_main(repo: Path, capsys):
    _git(repo, "commit", "--allow-empty", "-m", "unpushed work")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    out = expect_exit(capsys, rs.claim, repo, sha, remote="github", assume_yes=True)
    assert "not reachable from github/main" in out
    assert rs.local_tags(repo, "rc.*-v*") == []


def test_claim_rejects_dirty_tree(repo: Path, capsys):
    (repo / "untracked.txt").write_text("dirty")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    out = expect_exit(capsys, rs.claim, repo, sha, remote="github", assume_yes=True)
    assert "not clean" in out
    assert rs.local_tags(repo, "rc.*-v*") == []


def test_claim_rejects_stale_nix_hash(repo: Path, capsys):
    # A commit that touches only the npm lockfile is newer than nix/tui.nix.
    lockfile = repo / "ui-tui" / "package-lock.json"
    lockfile.write_text(lockfile.read_text() + "\n")
    _git(repo, "add", "-A")
    # Commit dates are pinned: fixture commits and test commits can land in
    # the same wall-clock second, which would make the freshness rule a tie.
    _git(
        repo,
        "commit",
        "-m",
        "bump npm lock",
        env_extra={
            "GIT_AUTHOR_DATE": "2030-01-02T00:00:00Z",
            "GIT_COMMITTER_DATE": "2030-01-02T00:00:00Z",
        },
    )
    _git(repo, "push", "github", "main")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    out = expect_exit(capsys, rs.claim, repo, sha, remote="github", assume_yes=True)
    assert "nix hashes are stale" in out
    assert rs.local_tags(repo, "rc.*-v*") == []


def test_claim_accepts_fresh_nix_hash(repo: Path):
    # A later commit refreshing only nix/tui.nix restores the invariant.
    (repo / "nix" / "tui.nix").write_text(
        '{\n  npmDeps = {\n    hash = "sha256-refreshed";\n  };\n}\n'
    )
    _git(repo, "add", "-A")
    _git(
        repo,
        "commit",
        "-m",
        "fix(nix): refresh npm lockfile hashes",
        env_extra={
            "GIT_AUTHOR_DATE": "2030-01-03T00:00:00Z",
            "GIT_COMMITTER_DATE": "2030-01-03T00:00:00Z",
        },
    )
    _git(repo, "push", "github", "main")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    assert rs.local_tags(repo, "rc.*-v*") == ["rc.1-v0.7.4"]


def test_claim_rejects_second_open_claim(repo: Path, capsys):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    out = expect_exit(capsys, rs.claim, repo, sha, remote="github", assume_yes=True)
    assert "open claim already exists" in out


def test_claim_rejects_inconsistent_carriers(repo: Path, tmp_path: Path, capsys):
    # Build a dirty… no — a *committed* tree whose carriers disagree.
    broken = tmp_path / "broken-repo"
    from conftest import make_release_repo, write_carrier_tree

    make_release_repo(broken)
    write_carrier_tree(broken, "0.7.4")
    init = broken / "intellect_community_core" / "__init__.py"
    init.write_text('_EXPECTED_RUST_CORE_VERSION = "0.7.3"\n')
    _git(broken, "add", "-A")
    _git(broken, "commit", "-m", "tampered carrier")
    _git(broken, "push", "github", "main")
    sha = _git(broken, "rev-parse", "HEAD").stdout.strip()
    out = expect_exit(capsys, rs.claim, broken, sha, remote="github", assume_yes=True)
    assert "carriers inconsistent" in out


# ── abandon / status ─────────────────────────────────────────────────────


def test_abandon_frees_version_and_reclaim_increments(repo: Path):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    rs.abandon(repo, "rc.1-v0.7.4", remote="github")

    assert rs.local_tags(repo, "rc.*-v*") == []
    assert rs.local_tags(repo, "abandoned-rc.*-v*") == ["abandoned-rc.1-v0.7.4"]
    remote_tags = _git(repo, "ls-remote", "github", "refs/tags/*").stdout
    assert "abandoned-rc.1-v0.7.4" in remote_tags
    assert "refs/tags/rc.1-v0.7.4" not in remote_tags  # deleted remotely too

    rs.claim(repo, sha, remote="github", assume_yes=True)
    assert rs.local_tags(repo, "rc.*-v*") == ["rc.2-v0.7.4"]


def test_status_lists_open_claims(repo: Path, capsys):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    rs.status(repo)
    out = capsys.readouterr().out
    assert "rc.1-v0.7.4" in out
    rs.abandon(repo, "rc.1-v0.7.4", remote="github")
    rs.status(repo)
    assert "no open claims" in capsys.readouterr().out


# ── mirror ───────────────────────────────────────────────────────────────


def _promote(repo: Path, tag: str = "v0.7.4", push_main_to_gitee: bool = True) -> str:
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "tag", "-a", tag, "-m", f"Intellect Agent {tag}", sha)
    _git(repo, "push", "github", f"refs/tags/{tag}")
    if push_main_to_gitee:
        _git(repo, "push", "origin", "main")
    return sha


def test_mirror_happy_path(repo: Path):
    _promote(repo)
    rs.mirror(repo, "v0.7.4", github="github", gitee="origin", with_stable=False)
    remote_tags = _git(repo, "ls-remote", "origin", "refs/tags/v0.7.4").stdout
    assert "v0.7.4" in remote_tags


def test_mirror_refuses_until_gitee_main_has_commit(repo: Path, capsys):
    _git(repo, "push", "origin", "main")  # gitee has the initial commit…
    _git(repo, "commit", "--allow-empty", "-m", "release bump not yet mirrored")
    _promote(repo, push_main_to_gitee=False)  # …but the tag sits on a newer one
    out = expect_exit(capsys, rs.mirror, repo, "v0.7.4", "github", "origin", False)
    assert "does not contain" in out
    assert _git(repo, "ls-remote", "origin", "refs/tags/v0.7.4").stdout == ""


def test_mirror_refuses_lightweight_final_tag(repo: Path, capsys):
    _git(repo, "push", "origin", "main")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "tag", "v0.7.4", sha)  # lightweight
    _git(repo, "push", "github", "refs/tags/v0.7.4")
    out = expect_exit(capsys, rs.mirror, repo, "v0.7.4", "github", "origin", False)
    assert "not an annotated tag" in out


def test_mirror_with_stable_requires_promoted_branch(repo: Path, capsys):
    sha = _promote(repo)
    expect_exit(
        capsys, rs.mirror, repo, "v0.7.4", "github", "origin", True
    )  # stable absent
    _git(repo, "push", "github", f"{sha}:refs/heads/stable")
    rs.mirror(repo, "v0.7.4", github="github", gitee="origin", with_stable=True)
    stable = _git(repo, "ls-remote", "origin", "refs/heads/stable").stdout
    assert sha in stable


# ── verify-promotion (the workflow's re-check) ───────────────────────────


def test_verify_promotion_passes_on_a_valid_claim(repo: Path):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    rs.verify_promotion(repo, "rc.1-v0.7.4", remote="github")


def test_verify_promotion_rejects_version_mismatch(repo: Path, capsys):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "tag", "-a", "rc.1-v0.7.9", "-m", "forged tag", sha)
    _git(repo, "push", "github", "main")
    _git(repo, "push", "github", "refs/tags/rc.1-v0.7.9")
    out = expect_exit(capsys, rs.verify_promotion, repo, "rc.1-v0.7.9", "github")
    assert "tag says v0.7.9" in out


def test_verify_promotion_rejects_other_open_claim(repo: Path, capsys):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    _git(repo, "commit", "--allow-empty", "-m", "unrelated")
    sha2 = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "push", "github", "main")
    # claim() refuses a second open claim globally — craft rc.2 by hand.
    _git(repo, "tag", "-a", "rc.2-v0.7.4", "-m", "second claim", sha2)
    _git(repo, "push", "github", "refs/tags/rc.2-v0.7.4")
    out = expect_exit(capsys, rs.verify_promotion, repo, "rc.1-v0.7.4", "github")
    assert "other open claim" in out


# ── tag-glob safety (no release pipeline fires on rc tags) ───────────────

RELEASE_TRIGGER_PATTERNS = {
    "gitee-release.yml": ["v20*", "v[0-9]*.*"],
    "docker-publish.yml": ["v*"],
    "upload_to_pypi.yml": ["v20*"],
}


@pytest.mark.parametrize(
    "candidate", ["rc.1-v0.7.5", "rc.2-v1.0.0", "abandoned-rc.1-v0.7.5"]
)
def test_rc_tags_match_no_release_trigger(candidate):
    matched = [
        f"{w}:{p}"
        for w, pats in RELEASE_TRIGGER_PATTERNS.items()
        for p in pats
        if fnmatch.fnmatchcase(candidate, p)
    ]
    assert matched == [], f"{candidate} would accidentally trigger {matched}"


def test_final_tag_matches_expected_pipelines():
    matched = {
        w
        for w, pats in RELEASE_TRIGGER_PATTERNS.items()
        for p in pats
        if fnmatch.fnmatchcase("v0.7.5", p)
    }
    assert matched == {"gitee-release.yml", "docker-publish.yml"}


# ── workflow wiring (static) ─────────────────────────────────────────────


def _load_workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_release_gate_workflow_wiring():
    wf = _load_workflow("release-gate.yml")
    assert _on(wf)["push"]["tags"] == ["rc.*-v*"]
    jobs = wf["jobs"]
    # three gate lanes, one promotion job
    assert jobs["gate-tests"]["uses"] == "./.github/workflows/tests.yml"
    assert jobs["gate-artifacts"]["uses"] == "./.github/workflows/gitee-release.yml"
    assert jobs["gate-artifacts"]["with"]["publish"] == "false"
    # promote only after ALL lanes (a skipped lane therefore skips promotion)
    assert set(jobs["promote"]["needs"]) == {"gate-tests", "gate-nix", "gate-artifacts"}
    assert "if" not in jobs["promote"]  # default success() semantics
    text = (WORKFLOWS / "release-gate.yml").read_text(encoding="utf-8")
    # App-token pattern so the pushed tag can trigger downstream workflows
    assert "actions/create-github-app-token@" in text
    # promotion creates the final annotated tag and moves stable
    assert "git push" in text and "refs/heads/stable" in text
    # the nix lane must be a hard gate (no continue-on-error anywhere)
    assert "continue-on-error" not in text
    # verify-promotion re-checks the claim before promoting
    assert "verify-promotion" in text


def test_tests_workflow_is_reusable():
    wf = _load_workflow("tests.yml")
    assert "workflow_call" in _on(wf), (
        "tests.yml must be callable from release-gate.yml"
    )


def test_tests_workflow_fetches_tags_for_updater_surface():
    """The updater support-window test reads release tags via `git tag`; the
    test job must fetch them explicitly instead of relying on checkout
    defaults (shallow, no tags would make the coverage check vacuous)."""
    wf = _load_workflow("tests.yml")
    steps = wf["jobs"]["test"]["steps"]
    checkouts = [
        step for step in steps
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "tests.yml test job has no checkout step"
    with_ = checkouts[0].get("with", {}) or {}
    assert with_.get("fetch-tags") is True or with_.get("fetch-depth") == 0, (
        "tests.yml test checkout must fetch tags (fetch-tags: true or "
        "fetch-depth: 0) for tests/ci/test_updater_surface.py"
    )


def test_release_gate_promote_refreshes_updater_surface_fixture():
    """Promoting creates the final tag, which immediately enters the updater
    support window. The promote job must refresh the frozen surface on main so
    main's Tests gate does not turn red after every release."""
    wf = _load_workflow("release-gate.yml")
    steps = wf["jobs"]["promote"]["steps"]
    promote_runs = "\n".join(
        str(step.get("run", "")) for step in steps if isinstance(step, dict)
    )
    assert "audit_updater_surface.py --write" in promote_runs
    assert "tests/fixtures/updater_surface.json" in promote_runs
    assert "git push origin HEAD:main" in promote_runs


def test_gitee_release_workflow_is_reusable_and_publish_gated():
    wf = _load_workflow("gitee-release.yml")
    call = _on(wf)["workflow_call"]
    assert call["inputs"]["tag"]["required"] is True
    assert call["inputs"]["publish"]["type"] == "string"
    assert call["inputs"]["publish"]["default"] == "false"
    # existing tag-push behaviour unchanged
    assert _on(wf)["push"]["tags"] == ["v20*", "v[0-9]*.*"]
    jobs = wf["jobs"]
    # Strict string gate: event_name tests are unreliable inside a called
    # workflow's job-level `if` (it sees the CALLER's event), which is
    # exactly how the rc.4 drill attempt published an intermediate release.
    pub_if = jobs["publish-github-release"].get("if", "")
    assert "inputs.publish != 'false'" in pub_if
    assert "workflow_call" not in pub_if and "event_name" not in pub_if
    # release-download smoke only runs when the release was published
    assert "inputs.publish != 'false'" in jobs["smoke-test-release"].get("if", "")
    # artifact smoke runs for every event (gate lane), fed by the build jobs
    assert jobs["smoke-test"]["needs"] == [
        "build-python",
        "build-platform",
        "build-installers",
    ]


def test_gitee_release_publish_updates_in_place_without_moving_tag():
    """A re-dispatch must not delete/recreate the Release or its tag.

    The old delete+create flow could move an already-published vX.Y.Z tag to
    the current default-branch HEAD if tag cleanup succeeded. Re-runs should
    upload assets with --clobber against the existing tag; first publishes
    must use --verify-tag so no tag is created or moved implicitly.
    """
    wf = _load_workflow("gitee-release.yml")
    steps = wf["jobs"]["publish-github-release"]["steps"]
    runs = "\n".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))
    assert "gh release delete" not in runs
    assert "--cleanup-tag" not in runs
    assert "gh release upload" in runs and "--clobber" in runs
    assert "--verify-tag" in runs


def test_gitee_release_supports_smoke_only_dispatch():
    """Post-release smoke can be verified against existing assets without
    rebuilding the full matrix (useful when a hosted macOS runner is slow or
    unavailable); smoke_only must skip builds/publish but still run smoke."""
    wf = _load_workflow("gitee-release.yml")
    on_block = _on(wf)
    smoke_input = on_block["workflow_dispatch"]["inputs"]["smoke_only"]
    assert smoke_input["required"] is False
    assert smoke_input["type"] == "string"
    jobs = wf["jobs"]
    assert "smoke_only" in jobs["build-python"].get("if", "")
    assert "smoke_only" in jobs["publish-github-release"].get("if", "")
    smoke_if = jobs["smoke-test-release"].get("if", "")
    assert "smoke_only" in smoke_if
    assert "needs.publish-github-release.result" in smoke_if


def test_gitee_release_smoke_asset_patterns_match_published_names():
    """The post-release smoke grep patterns must match real asset filenames.

    Regression: the Rust wheel pattern required arch-before-linux, so
    ``intellect_community_core-...-manylinux_2_34_x86_64.whl`` never matched
    and the smoke job failed with "Could not find wheels in release assets".
    """
    import re

    wf = _load_workflow("gitee-release.yml")
    steps = wf["jobs"]["smoke-test-release"]["steps"]
    runs = "\n".join(
        str(step.get("run", "")) for step in steps if isinstance(step, dict)
    )
    py_pat = r"intellect_agent-.*-py3-none-any\.whl"
    rs_pat = r"intellect_community_core-.*(manylinux|linux).*(x86_64|amd64).*\.whl"
    assert py_pat in runs
    assert rs_pat in runs
    assets = [
        "intellect_agent-0.7.5-py3-none-any.whl",
        "intellect_community_core-0.7.5-cp312-cp312-manylinux_2_34_x86_64.whl",
        "intellect_community_core-0.7.5-cp312-cp312-manylinux_2_34_aarch64.whl",
        "intellect_community_core-0.7.5-cp312-cp312-macosx_10_12_universal2.macosx_10_12_x86_64.macosx_11_0_arm64.whl",
    ]
    assert [a for a in assets if re.search(py_pat, a)] == [assets[0]]
    assert [a for a in assets if re.search(rs_pat, a)] == [assets[1]]


def test_gitee_release_darwin_runner_fallbacks():
    """Arch-agnostic darwin jobs use macos-15-intel; the bundle build stays arm64.

    GitHub-hosted macOS arm64 capacity is frequently exhausted over long
    windows (queued jobs are cancelled after 15 minutes). The DMG installer
    only packages the prebuilt bundle with hdiutil, and wheel smoke on Intel
    covers the x86_64 slice while the arm64 slice is import-verified by
    build-platform's bundle venv. build-platform itself must stay on arm64
    because the standalone bundle's venv and Node runtime are arm64.
    """
    wf = _load_workflow("gitee-release.yml")
    jobs = wf["jobs"]

    def _darwin_runners(job: str) -> list[str]:
        include = jobs[job]["strategy"]["matrix"]["include"]
        return [row["runner"] for row in include if row.get("platform") == "darwin"]

    assert _darwin_runners("build-platform") == ["macos-15"]
    assert _darwin_runners("build-installers") == ["macos-15-intel"]
    assert _darwin_runners("smoke-test") == ["macos-15-intel"]


# ── review hardening (2026-12-12 findings Q-R-03/04/05) ─────────────────


def test_abandon_rejects_a_promoted_claim(repo: Path, capsys):
    """Q-R-04: a claim that a final tag already resolved must not get a
    "release attempt failed" tombstone."""
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rs.claim(repo, sha, remote="github", assume_yes=True)
    _git(repo, "tag", "-a", "v0.7.4", "-m", "Intellect Agent v0.7.4", sha)

    out = expect_exit(capsys, rs.abandon, repo, "rc.1-v0.7.4", "github")

    assert "already promoted" in out
    assert rs.local_tags(repo, "rc.*-v*") == ["rc.1-v0.7.4"]  # claim intact


def test_abandon_rolls_back_when_the_marker_push_conflicts(repo: Path, capsys):
    """Q-R-03: a stale remote tombstone (same name, different tag object)
    must leave the claim untouched instead of a half-transition."""
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "commit", "--allow-empty", "-m", "unrelated second commit")
    other = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "tag", "-a", "abandoned-rc.1-v0.7.4", "-m", "stale marker", other)
    _git(repo, "push", "github", "refs/tags/abandoned-rc.1-v0.7.4")
    _git(repo, "tag", "-d", "abandoned-rc.1-v0.7.4")
    _git(repo, "reset", "--hard", sha)  # back to the claimed commit
    rs.claim(repo, sha, remote="github", assume_yes=True)

    out = expect_exit(capsys, rs.abandon, repo, "rc.1-v0.7.4", "github")

    assert "left untouched" in out
    assert rs.local_tags(repo, "rc.*-v*") == ["rc.1-v0.7.4"]
    assert rs.local_tags(repo, "abandoned-rc.*-v*") == []


def test_mirror_distinguishes_a_local_clobber_from_a_missing_tag(repo: Path, capsys):
    """Q-R-05: a fetch refusal caused by a divergent local tag must not be
    reported as "tag not found"."""
    sha = _promote(repo)
    _git(repo, "tag", "-d", "v0.7.4")
    _git(repo, "tag", "-a", "v0.7.4", "-m", "local object differs", sha)

    out = expect_exit(capsys, rs.mirror, repo, "v0.7.4", "github", "origin", False)

    assert "differs from" in out
    assert "not found on" not in out


def test_release_gate_yaml_matches_glob_source_of_truth():
    """The workflow's trigger list must stay in sync with the fnmatch tests above."""
    wf = _load_workflow("release-gate.yml")
    for pattern in _on(wf)["push"]["tags"]:
        assert fnmatch.fnmatchcase("rc.1-v0.7.5", pattern)
        assert not fnmatch.fnmatchcase("v0.7.5", pattern)
