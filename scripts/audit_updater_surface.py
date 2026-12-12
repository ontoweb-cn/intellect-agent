#!/usr/bin/env python3
"""Freeze the updater's lazy-import surface (RL-03).

An already-running old ``intellect update`` process lazy-imports from the NEW
tree after the checkout is replaced mid-update. Renaming a module or function
on that path breaks every old updater at a half-new tree. This script walks a
support window of release tags, collects the imports made inside the update
entry functions and their transitive same-file call closure (every
module-level function reachable from the entries by plain ``name(...)`` calls;
methods and attributes are out of scope), and freezes the union into
``tests/fixtures/updater_surface.json``.

Support window (ruling 2026-12-12, #10): every SemVer tag created within the
last 12 months; if fewer than --min-tags exist, the most recent --min-tags.

Usage:
    python scripts/audit_updater_surface.py            # print summary
    python scripts/audit_updater_surface.py --write    # rewrite the fixture

Known limitation: dynamic imports (``importlib.import_module(...)``) inside
old updaters are invisible to a static AST walk — the runbook (AGENTS.md
release section) documents that renames must additionally grep for dynamic
imports.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "updater_surface.json"

ENTRY_FUNCTIONS = (
    "cmd_update",
    "_cmd_update_impl",
    "_cmd_update_check",
    "_cmd_update_pip",
    "_update_via_zip",
)
ENTRY_FILES = ("intellect_cli/main.py", "cli.py")

SEMVER_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
DEFAULT_WINDOW_MONTHS = 12
DEFAULT_MIN_TAGS = 3


# ── tag window ───────────────────────────────────────────────────────────


def semver_tags(repo: Path = REPO_ROOT) -> list[tuple[int, str]]:
    """(creator_unix_ts, tag) pairs, newest first, SemVer tags only."""
    out = subprocess.run(
        [
            "git",
            "tag",
            "--sort=-creatordate",
            "--format=%(creatordate:unix) %(refname:short)",
        ],
        capture_output=True,
        text=True,
        cwd=str(repo),
        check=True,
    ).stdout
    tags: list[tuple[int, str]] = []
    for line in out.split("\n"):
        if not line.strip():
            continue
        ts, tag = line.split(" ", 1)
        if SEMVER_TAG_RE.match(tag):
            tags.append((int(ts), tag))
    return tags


def support_window(
    repo: Path = REPO_ROOT,
    window_months: int = DEFAULT_WINDOW_MONTHS,
    min_tags: int = DEFAULT_MIN_TAGS,
) -> list[str]:
    """Every SemVer tag created within the window; widened to the newest
    *min_tags* when the window holds fewer."""
    tags = semver_tags(repo)
    cutoff = int((datetime.now() - timedelta(days=30.44 * window_months)).timestamp())
    in_window = [tag for ts, tag in tags if ts >= cutoff]
    if len(in_window) < min_tags:
        in_window = [tag for _, tag in tags[:min_tags]]
    return sorted(in_window)


# ── AST collection ───────────────────────────────────────────────────────


def _imports_in(node: ast.AST) -> tuple[set[str], set[tuple[str, str]]]:
    """(plain modules, (module, name) pairs) imported anywhere inside *node*."""
    plain: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Import):
            for alias in n.names:
                plain.add(alias.name)
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            for alias in n.names:
                pairs.add((n.module, alias.name))
    return plain, pairs


def surface_at_tag(repo: Path, tag: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Imports made inside the entry functions at *tag*, plus one call-graph
    level into same-file functions they call.  Returns (plain modules,
    (module, name) from-import pairs)."""
    src = None
    for path in ENTRY_FILES:
        result = subprocess.run(
            ["git", "show", f"{tag}:{path}"],
            capture_output=True,
            text=True,
            cwd=str(repo),
        )
        if result.returncode == 0:
            src = result.stdout
            break
    if src is None:
        raise RuntimeError(f"{tag}: none of {ENTRY_FILES} exists at this tag")

    tree = ast.parse(src)
    functions = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    plain: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    visited: set[str] = set()
    frontier = [name for name in ENTRY_FUNCTIONS if name in functions]
    if not frontier:
        raise RuntimeError(
            f"{tag}: no update entry functions found ({ENTRY_FUNCTIONS})"
        )

    while frontier:
        name = frontier.pop()
        if name in visited:
            continue
        visited.add(name)
        fn = functions[name]
        fn_plain, fn_pairs = _imports_in(fn)
        plain |= fn_plain
        pairs |= fn_pairs
        # Transitive same-file closure: a callee's own plain-name calls are
        # followed too (methods/attributes are out of scope for this freeze).
        # This is deliberately stricter than the original "one level" design —
        # a missed import breaks old updaters, an extra checked import does not.
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                callee = n.func.id
                if callee in functions and callee not in visited:
                    frontier.append(callee)
    return plain, pairs


# ── fixture ──────────────────────────────────────────────────────────────


def build_surface(
    repo: Path = REPO_ROOT,
    window_months: int = DEFAULT_WINDOW_MONTHS,
    min_tags: int = DEFAULT_MIN_TAGS,
) -> dict:
    tags = support_window(repo, window_months, min_tags)
    per_tag: dict[str, tuple[set[str], set[tuple[str, str]]]] = {}
    union_plain: set[str] = set()
    union_pairs: set[tuple[str, str]] = set()
    for tag in tags:
        plain, pairs = surface_at_tag(repo, tag)
        per_tag[tag] = (plain, pairs)
        union_plain |= plain
        union_pairs |= pairs
    # ``name`` is null for plain ``import module`` statements — the frozen
    # promise is only that the module imports.
    entries = [
        {
            "module": m,
            "name": None,
            "found_in": sorted(t for t, (pl, _) in per_tag.items() if m in pl),
        }
        for m in sorted(union_plain)
    ]
    entries += [
        {
            "module": module,
            "name": name,
            "found_in": sorted(
                t for t, (_, ps) in per_tag.items() if (module, name) in ps
            ),
        }
        for module, name in sorted(union_pairs)
    ]
    return {
        "rule": {
            "window_months": window_months,
            "min_tags": min_tags,
            "entry_functions": list(ENTRY_FUNCTIONS),
            "call_graph": "transitive same-file closure (plain Name calls only)",
        },
        "tags": tags,
        "entries": entries,
    }


def load_surface(path: Path = FIXTURE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def check_entries(entries: list[dict], repo_root: Path | None = None) -> list[str]:
    """Import every frozen entry; return human-readable failures.

    ``name: null`` entries only promise the module imports; named entries
    additionally promise the attribute exists.  Alias shims satisfy both
    (they make the module importable under its old name).

    Platform-conditional imports (see PLATFORM_ONLY_IMPORTS) are skipped on
    platforms where they cannot import — old updaters reach them behind a
    ``sys.platform`` guard, so their absence elsewhere is not breakage.
    """
    if repo_root is not None and str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    failures: list[str] = []
    for entry in entries:
        module_name, attr = entry["module"], entry.get("name")
        if (module_name, attr) in PLATFORM_ONLY_IMPORTS and sys.platform not in (
            "win32",
        ):
            continue
        try:
            module = __import__(module_name, fromlist=[attr] if attr else [])
        except Exception as e:  # noqa: BLE001 — any import failure breaks old updaters
            failures.append(
                f"{module_name}:{attr or '<module>'} — import failed "
                f"({type(e).__name__}: {e})"
            )
            continue
        if attr and not hasattr(module, attr):
            failures.append(f"{module_name}:{attr} — attribute missing")
    return failures


# (module, attribute) pairs that only import on Windows; updaters guard them
# with sys.platform checks, so they cannot be validated elsewhere.
PLATFORM_ONLY_IMPORTS = {
    ("ctypes", "wintypes"),
    ("winreg", None),
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Audit the updater lazy-import surface"
    )
    parser.add_argument("--window-months", type=int, default=DEFAULT_WINDOW_MONTHS)
    parser.add_argument("--min-tags", type=int, default=DEFAULT_MIN_TAGS)
    parser.add_argument(
        "--write",
        action="store_true",
        help=f"Write the fixture to {FIXTURE_PATH.relative_to(REPO_ROOT)}",
    )
    args = parser.parse_args(argv)

    surface = build_surface(REPO_ROOT, args.window_months, args.min_tags)
    print(
        f"support window ({surface['rule']['window_months']}mo, "
        f"min {surface['rule']['min_tags']}): {', '.join(surface['tags'])}"
    )
    print(f"frozen (module, name) pairs: {len(surface['entries'])}")
    for entry in surface["entries"]:
        print(f"  {entry['module']}:{entry['name']}  ({', '.join(entry['found_in'])})")

    if args.write:
        FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE_PATH.write_text(json.dumps(surface, indent=2) + "\n", encoding="utf-8")
        print(f"✓ wrote {FIXTURE_PATH.relative_to(REPO_ROOT)}")

    failures = check_entries(surface["entries"], repo_root=REPO_ROOT)
    if failures:
        print("\ncurrent-tree check (informational):")
        for f in failures:
            print(f"  ✗ {f}")
        if not args.write:
            sys.exit(1)
    else:
        print("current-tree check: all frozen names import cleanly")


if __name__ == "__main__":
    main()
