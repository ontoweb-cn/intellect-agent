#!/usr/bin/env python3
"""SemVer release tool: bump version carriers, claim a gated release, mirror tags.

Complements ``scripts/release.py`` (the CalVer/Gitee flow).  SemVer flow:

    python scripts/release_semver.py plan  --bump patch     # preview carriers
    python scripts/release_semver.py apply --bump patch     # rewrite carriers
    #   … review, commit the bump, push to main …
    python scripts/release_semver.py claim --commit <sha>   # create rc.N-vX.Y.Z tag
    #   … GitHub Actions release-gate.yml runs; on full green it promotes …
    python scripts/release_semver.py mirror --tag vX.Y.Z    # push final tag to gitee

The rc tag triggers ``release-gate.yml``; promotion (the final ``vX.Y.Z`` tag
and the ``stable`` branch) happens ONLY in CI after all gate lanes succeed.
Gate failures are never waivable — fix on main, ``abandon``, re-claim.

Every command operates on an explicit ``repo`` path (default: this checkout)
so the whole flow is exercisable against throwaway clones in tests.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import version_carriers as vc  # noqa: E402

RC_TAG_RE = re.compile(r"^rc\.(\d+)-v(\d+\.\d+\.\d+)$")
ABANDONED_TAG_RE = re.compile(r"^abandoned-rc\.(\d+)-v(\d+\.\d+\.\d+)$")
FINAL_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")

LOCKFILE = "ui-tui/package-lock.json"
NIX_HASH_FILE = "nix/tui.nix"


# ── git helpers (same style as scripts/release.py) ──────────────────────


def git(*args: str, cwd: Path, check: bool = False) -> str:
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def git_ok(*args: str, cwd: Path) -> bool:
    return (
        subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            cwd=str(cwd),
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        ).returncode
        == 0
    )


def die(msg: str) -> None:
    print(f"✗ {msg}")
    sys.exit(1)


# ── tag namespace helpers ────────────────────────────────────────────────


def _commit_sha(repo: Path, tag: str) -> str | None:
    out = git("rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}", cwd=repo)
    return out or None


def _tag_type(repo: Path, tag: str) -> str:
    return git("cat-file", "-t", tag, cwd=repo)


def parse_rc(tag: str) -> tuple[int, str] | None:
    m = RC_TAG_RE.match(tag)
    return (int(m.group(1)), m.group(2)) if m else None


def local_tags(repo: Path, pattern: str) -> list[str]:
    out = git("tag", "--list", pattern, cwd=repo)
    return [t for t in out.split("\n") if t]


def resolve_version_at(repo: Path, commit: str) -> str:
    out = git("show", f"{commit}:pyproject.toml", cwd=repo)
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', out)
    if not m:
        raise ValueError(f"commit {commit}: pyproject.toml has no [project].version")
    return m.group(1)


def open_rcs(repo: Path) -> list[tuple[str, str, str]]:
    """Unresolved rc tags as (tag, commit, version).  An rc is resolved when a
    final annotated tag of the same version points at the same commit, or its
    abandoned-rc marker exists."""
    abandoned = set(local_tags(repo, "abandoned-rc.*-v*"))
    finals: dict[str, set[str]] = {}
    for t in local_tags(repo, "v*"):
        m = FINAL_TAG_RE.match(t)
        if m and _tag_type(repo, t) == "tag":
            sha = _commit_sha(repo, t)
            if sha:
                finals.setdefault(m.group(1), set()).add(sha)
    out: list[tuple[str, str, str]] = []
    for tag in sorted(local_tags(repo, "rc.*-v*")):
        parsed = parse_rc(tag)
        if not parsed:
            continue
        _, version = parsed
        sha = _commit_sha(repo, tag)
        if not sha or f"abandoned-rc.{tag[3:]}" in abandoned:
            continue
        if sha in finals.get(version, set()):
            continue
        out.append((tag, sha, version))
    return out


def _resolved_by_final(repo: Path, version: str, sha: str) -> bool:
    """True when an annotated final tag of *version* points at *sha* — i.e.
    the claim was already promoted."""
    for t in local_tags(repo, "v*"):
        m = FINAL_TAG_RE.match(t)
        if not m or m.group(1) != version or _tag_type(repo, t) != "tag":
            continue
        if _commit_sha(repo, t) == sha:
            return True
    return False


def next_rc_number(repo: Path, version: str) -> int:
    nums = [0]
    for tag in local_tags(repo, "rc.*-v*") + local_tags(repo, "abandoned-rc.*-v*"):
        for regex in (RC_TAG_RE, ABANDONED_TAG_RE):
            m = regex.match(tag)
            if m and m.group(2) == version:
                nums.append(int(m.group(1)))
    return max(nums) + 1


def carrier_problems_at(repo: Path, commit: str) -> list[str]:
    """Run the consistency check against the tree of *commit*, not the worktree."""
    return vc.check_consistency(
        repo, reader=lambda rel: git("show", f"{commit}:{rel}", cwd=repo)
    )


# ── claim / status / abandon ─────────────────────────────────────────────


def claim(repo: Path, commit: str, remote: str, assume_yes: bool) -> None:
    sha = git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", cwd=repo)
    if not sha:
        die(f"unknown commit {commit!r}")

    if not git_ok("merge-base", "--is-ancestor", sha, f"{remote}/main", cwd=repo):
        die(
            f"commit {sha[:12]} is not reachable from {remote}/main — push the "
            f"bump commit to main first (git fetch {remote} if the ref is stale)"
        )

    problems = carrier_problems_at(repo, sha)
    if problems:
        die("version carriers inconsistent at this commit:\n  " + "\n  ".join(problems))

    dirty = git("status", "--porcelain", cwd=repo)
    if dirty:
        die("working tree is not clean:\n" + "\n".join(dirty.split("\n")[:10]))

    ts_lock = git("log", "-1", "--format=%at", sha, "--", LOCKFILE, cwd=repo) or "0"
    ts_nix = git("log", "-1", "--format=%at", sha, "--", NIX_HASH_FILE, cwd=repo) or "0"
    if ts_nix == "0" and ts_lock != "0":
        die(
            f"{NIX_HASH_FILE} has no commit history before this commit while "
            f"{LOCKFILE} does — nix hashes were never refreshed; run "
            f"`nix run .#fix-lockfiles -- --apply` on a machine with nix"
        )
    if int(ts_lock) > int(ts_nix):
        die(
            f"{LOCKFILE} was committed more recently than {NIX_HASH_FILE} at this "
            f"commit — the nix hashes are stale. Wait for the lockfile-fix bot, "
            f"or refresh the hash and amend the bump commit."
        )

    try:
        version = resolve_version_at(repo, sha)
    except ValueError as e:
        die(str(e))
    pending = open_rcs(repo)
    if pending:
        listing = ", ".join(t for t, _, _ in pending)
        die(
            f"an open claim already exists: {listing} — resolve it (promote or abandon) first"
        )
    n = next_rc_number(repo, version)
    tag = f"rc.{n}-v{version}"

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    who = git("config", "user.name", cwd=repo) or "unknown"
    email = git("config", "user.email", cwd=repo) or "unknown"
    message = (
        f"Claim release {version} (attempt {n})\n\n"
        f"commit: {sha}\n"
        f"claimed_at: {now}\n"
        f"claimed_by: {who} <{email}>\n\n"
        f"Triggers release-gate.yml. Promotion creates v{version}; gate\n"
        f"failures are not waivable — abandon this tag and re-claim after fixes."
    )
    if not assume_yes:
        print("claim summary:")
        print(f"  commit : {sha}")
        print(f"  version: {version}")
        print(f"  tag    : {tag} (annotated, pushed to {remote} only)")
        if input("proceed? [y/N] ").strip().lower() not in {"y", "yes"}:
            die("aborted by user")

    if not git_ok("tag", "-a", tag, "-m", message, sha, cwd=repo):
        die(f"failed to create tag {tag}")
    if not git_ok("push", remote, f"refs/tags/{tag}", cwd=repo):
        git("tag", "-d", tag, cwd=repo)
        die(f"failed to push {tag} to {remote} — local tag deleted, nothing claimed")
    print(f"✓ claimed {tag} at {sha[:12]} (pushed to {remote})")
    print(f"  monitor: release-gate.yml — promotion creates v{version} on success")


def status(repo: Path) -> None:
    pending = open_rcs(repo)
    if not pending:
        print("no open claims")
        return
    print(f"{len(pending)} open claim(s):")
    for tag, sha, version in pending:
        print(f"  {tag}  @ {sha[:12]}  (v{version})")


def abandon(repo: Path, tag: str, remote: str) -> None:
    parsed = parse_rc(tag)
    if not parsed:
        die(f"{tag!r} is not an rc claim tag (expected rc.<N>-vX.Y.Z)")
    n, version = parsed
    sha = _commit_sha(repo, tag)
    if not sha:
        die(f"cannot resolve {tag} to a commit")
    if f"abandoned-rc.{tag[3:]}" in set(local_tags(repo, "abandoned-rc.*-v*")):
        die(f"{tag} is already abandoned")
    if _resolved_by_final(repo, version, sha):
        die(
            f"{tag} was already promoted to v{version} (same commit) — abandon "
            f"is only for failed claims"
        )
    marker = f"abandoned-rc.{n}-v{version}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    message = (
        f"Abandoned claim {tag}\n\ncommit: {sha}\nabandoned_at: {now}\n\n"
        f"The release attempt failed its gate or was superseded. The rc tag\n"
        f"is deleted; re-claiming restarts numbering after this marker."
    )
    if not git_ok("tag", "-a", marker, "-m", message, sha, cwd=repo):
        die(f"failed to create {marker}")
    # Push the tombstone BEFORE touching the rc tag: if this fails (e.g. a
    # stale remote marker of the same name with a different tag object), roll
    # back to the pre-abandon state instead of leaving a half-transition.
    if not git_ok("push", remote, f"refs/tags/{marker}", cwd=repo):
        git("tag", "-d", marker, cwd=repo)
        die(
            f"failed to push {marker} to {remote} — local marker deleted, "
            f"{tag} left untouched"
        )
    if not git_ok("push", remote, f":refs/tags/{tag}", cwd=repo):
        print(
            f"⚠ could not delete remote {tag} on {remote} — it is inert while "
            f"{marker} exists; delete it manually"
        )
    if not git_ok("tag", "-d", tag, cwd=repo):
        die(f"failed to delete local {tag}")
    print(
        f"✓ abandoned {tag} (marked as {marker}); version {version} may be re-claimed"
    )


# ── mirror ───────────────────────────────────────────────────────────────


def mirror(repo: Path, tag: str, github: str, gitee: str, with_stable: bool) -> None:
    if not FINAL_TAG_RE.match(tag):
        die(f"{tag!r} is not a final version tag (expected vX.Y.Z)")
    if not git_ok(
        "fetch", github, f"refs/tags/{tag}:refs/tags/{tag}", "--no-tags", cwd=repo
    ):
        if git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}", cwd=repo):
            die(
                f"local {tag} differs from {github}'s (fetch refused to clobber "
                f"it) — inspect both with `git show {tag}` and delete or rename "
                f"the local one first"
            )
        die(f"tag {tag} not found on {github}")
    if _tag_type(repo, tag) != "tag":
        die(
            f"{tag} on {github} is not an annotated tag — promotion always creates "
            f"annotated tags; investigate before mirroring"
        )
    sha = _commit_sha(repo, tag)
    if not sha:
        die(f"cannot resolve {tag} to a commit")

    if not git_ok("fetch", gitee, "main", cwd=repo):
        die(f"cannot fetch main from {gitee}")
    if not git_ok("merge-base", "--is-ancestor", sha, "FETCH_HEAD", cwd=repo):
        die(
            f"{gitee}/main does not contain {sha[:12]} — push main to {gitee} first "
            f"(git push {gitee} HEAD:main), then re-run mirror"
        )
    if not git_ok("push", gitee, f"refs/tags/{tag}", cwd=repo):
        die(f"failed to push {tag} to {gitee}")
    print(f"✓ mirrored {tag} → {gitee}")

    if with_stable:
        ls = git("ls-remote", github, "refs/heads/stable", cwd=repo)
        remote_stable = ls.split()[0] if ls else ""
        if remote_stable != sha:
            die(
                f"{github}/stable is at {remote_stable[:12] or '(absent)'}, not this "
                f"commit — run promotion first"
            )
        if not git_ok("push", gitee, f"{sha}:refs/heads/stable", cwd=repo):
            die(
                f"failed to mirror stable to {gitee} (non-fast-forward? use "
                f"git push --force-with-lease {gitee} {sha}:refs/heads/stable after review)"
            )
        print(f"✓ mirrored stable → {gitee}")


# ── verify-promotion (run inside release-gate.yml's promote job) ─────────


def verify_promotion(repo: Path, tag: str, remote: str) -> None:
    parsed = parse_rc(tag)
    if not parsed:
        die(f"{tag!r} is not an rc claim tag")
    _, version = parsed

    res = subprocess.run(
        ["git", "fetch", remote, "main", "--force", "--no-tags"],
        capture_output=True,
        text=True,
        cwd=str(repo),
    )
    if res.returncode != 0:
        die(f"cannot fetch main from {remote}: {res.stderr.strip()}")
    res2 = subprocess.run(
        [
            "git",
            "fetch",
            remote,
            "--force",
            "refs/tags/rc*:refs/tags/rc*",
            "refs/tags/abandoned-rc*:refs/tags/abandoned-rc*",
            "refs/tags/v*:refs/tags/v*",
        ],
        capture_output=True,
        text=True,
        cwd=str(repo),
    )
    if res2.returncode != 0:
        die(f"cannot fetch tags from {remote}: {res2.stderr.strip()}")

    sha = _commit_sha(repo, tag)
    if not sha:
        die(f"cannot resolve {tag} to a commit")

    # 1. the claimed commit is part of remote main's history
    if not git_ok("merge-base", "--is-ancestor", sha, f"{remote}/main", cwd=repo):
        die(f"re-verification failed: {sha[:12]} is not reachable from {remote}/main")

    # 2. the tag's version matches the commit's pyproject version
    try:
        at_commit = resolve_version_at(repo, sha)
    except ValueError as e:
        die(str(e))
    if at_commit != version:
        die(
            f"re-verification failed: tag says v{version}, commit {sha[:12]} says v{at_commit}"
        )

    # 3. no other open claim anywhere
    others = [t for t, _, _ in open_rcs(repo) if t != tag]
    if others:
        die(f"re-verification failed: other open claim(s): {', '.join(others)}")

    print(
        f"✓ promotion re-verification passed for {tag} (commit {sha[:12]}, v{version})"
    )


# ── plan / apply ─────────────────────────────────────────────────────────


def plan(repo: Path, new_version: str) -> None:
    rows = vc.plan_bump(repo, new_version)
    print(f"{'carrier':<48} current → new")
    print("-" * 96)
    for path, current, new in rows:
        shown = " ".join(current.split())[:38]  # collapse multiline anchors
        print(f"{path:<48} {shown:<40} {new}")
    problems = vc.check_consistency(repo)
    if problems:
        print("\n⚠ consistency problems in the current tree:")
        for p in problems:
            print(f"  {p}")
    print(
        f"\ndry run only — run `apply --bump` to rewrite "
        f"({len(vc.CARRIERS)} carriers across {len(vc.CARRIER_PATHS)} files)"
    )


def apply(repo: Path, new_version: str, skip_nix: bool) -> None:
    try:
        report = vc.apply_bump(repo, new_version)
    except ValueError as e:
        die(str(e))
    for line in report:
        print(f"  {line}")
    if skip_nix:
        print(
            "⚠ --skip-nix: nix hash refresh skipped; release-gate claim will "
            "reject this commit until nix/tui.nix is refreshed"
        )
    elif _has_nix():
        print("→ refreshing nix lockfile hashes (nix run .#fix-lockfiles -- --apply)…")
        result = subprocess.run(
            ["nix", "run", ".#fix-lockfiles", "--", "--apply"],
            capture_output=True,
            text=True,
            cwd=str(repo),
        )
        if result.returncode == 0:
            changed = git("diff", "--name-only", "--", NIX_HASH_FILE, cwd=repo)
            print(
                f"✓ nix hashes {'refreshed (' + changed + ')' if changed else 'already current'}"
            )
        else:
            print(
                f"⚠ nix hash refresh failed (non-fatal): {result.stderr.strip()[:200]}"
            )
    else:
        print(
            "⚠ nix not installed on this machine — hash refresh skipped; "
            "release-gate claim will reject until the lockfile-fix bot runs"
        )
    print("✓ done — review the diff and commit as the release bump commit")


def _has_nix() -> bool:
    import shutil

    return shutil.which("nix") is not None


def bump_version(current: str, part: str) -> str:
    major, minor, patch = (int(x) for x in current.split("."))
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    else:
        raise ValueError(part)
    return f"{major}.{minor}.{patch}"


# ── CLI ──────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Intellect Agent SemVer release tool")
    parser.add_argument(
        "--repo",
        default=str(REPO_ROOT),
        help="Repository path (default: this checkout)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="Preview the carrier rewrite (dry run)")
    p.add_argument(
        "--bump",
        choices=["major", "minor", "patch"],
        help="Bump relative to the current pyproject version",
    )
    p.add_argument(
        "--to",
        dest="to_version",
        metavar="X.Y.Z",
        help="Absolute target version (overrides --bump; rerunning apply "
        "with the same --to is a safe no-op)",
    )

    p = sub.add_parser("apply", help="Rewrite every version carrier")
    p.add_argument(
        "--bump",
        choices=["major", "minor", "patch"],
        help="Bump relative to the current pyproject version",
    )
    p.add_argument(
        "--to",
        dest="to_version",
        metavar="X.Y.Z",
        help="Absolute target version (overrides --bump; rerunning apply "
        "with the same --to is a safe no-op)",
    )
    p.add_argument(
        "--skip-nix",
        action="store_true",
        help="Do not attempt the nix lockfile-hash refresh",
    )

    p = sub.add_parser("claim", help="Claim a release: create + push rc.<N>-vX.Y.Z")
    p.add_argument(
        "--commit", required=True, help="Commit to claim (usually the bump commit)"
    )
    p.add_argument("--remote", default="github", help="Remote to push the rc tag to")
    p.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")

    sub.add_parser("status", help="List open release claims")

    p = sub.add_parser("abandon", help="Abandon an open claim")
    p.add_argument("--tag", required=True, help="rc tag to abandon")
    p.add_argument("--remote", default="github")

    p = sub.add_parser("mirror", help="Mirror the final version tag to gitee")
    p.add_argument("--tag", required=True, help="Final tag, vX.Y.Z")
    p.add_argument("--github", default="github", help="Remote holding the promoted tag")
    p.add_argument("--gitee", default="origin", help="Remote to mirror to")
    p.add_argument(
        "--with-stable",
        action="store_true",
        help="Also mirror the stable branch (after RL-04)",
    )

    p = sub.add_parser(
        "verify-promotion", help="Re-verify a claim (used by release-gate.yml)"
    )
    p.add_argument("--tag", required=True, help="rc tag being promoted")
    p.add_argument("--remote", default="origin", help="Remote to verify against")

    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    def _target() -> str:
        current = vc.read_pyproject_version(repo)
        if args.to_version:
            return args.to_version
        if not args.bump:
            parser.error(
                "plan/apply need either --bump {major,minor,patch} or --to X.Y.Z"
            )
        return bump_version(current, args.bump)

    if args.cmd == "plan":
        plan(repo, _target())
    elif args.cmd == "apply":
        apply(repo, _target(), skip_nix=args.skip_nix)
    elif args.cmd == "claim":
        claim(repo, args.commit, args.remote, assume_yes=args.yes)
    elif args.cmd == "status":
        status(repo)
    elif args.cmd == "abandon":
        abandon(repo, args.tag, args.remote)
    elif args.cmd == "mirror":
        mirror(repo, args.tag, args.github, args.gitee, with_stable=args.with_stable)
    elif args.cmd == "verify-promotion":
        verify_promotion(repo, args.tag, args.remote)


if __name__ == "__main__":
    main()
