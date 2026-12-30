#!/usr/bin/env python3
"""
Memory Tool Module - Persistent Curated Memory

Provides bounded, file-backed memory that persists across sessions. Two stores:
  - MEMORY.md: agent's personal notes and observations (environment facts, project
    conventions, tool quirks, things learned)
  - USER.md: what the agent knows about the user (preferences, communication style,
    expectations, workflow habits)

Both are injected into the system prompt as a frozen snapshot at session start.
Mid-session writes update files on disk immediately (durable) but do NOT change
the system prompt -- this preserves the prefix cache for the entire session.
The snapshot refreshes on the next session start.

Entry delimiter: § (section sign). Entries can be multiline.
Character limits (not tokens) because char counts are model-independent.

Design:
- Single `memory` tool with action parameter: add, replace, remove, read
- replace/remove use short unique substring matching (not full text or IDs)
- Behavioral guidance lives in the tool schema description
- Frozen snapshot pattern: system prompt is stable, tool responses show live state
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from intellect_constants import get_intellect_home
from typing import Callable, Dict, Any, List, Optional

from utils import atomic_replace

# fcntl is Unix-only; on Windows use msvcrt for file locking
msvcrt = None
try:
    import fcntl
except ImportError:
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        pass

logger = logging.getLogger(__name__)

MAX_BATCH_OPERATIONS = 64
_UNCHANGED_ADD_MESSAGE = "Entry already exists (no duplicate added)."
_UNCHANGED_REPLACE_MESSAGE = "Entry already matches the requested content (unchanged)."

# Where memory files live — resolved dynamically so profile overrides
# (INTELLECT_HOME env var changes) are always respected.  The old module-level
# constant was cached at import time and could go stale if a profile switch
# happened after the first import.
def get_memory_dir() -> Path:
    """Return the memories directory.

    When ``members.memory_scope`` is ``member``, returns the per-member
    directory ``members/<id>/memories/`` resolved from the CLI session file
    or the single default member.  Otherwise returns the profile-level
    ``~/.intellect/memories/``.
    """
    home = get_intellect_home()
    # Check if member scope is enabled
    try:
        from intellect_cli.config import load_config
        config = load_config()
        scope = config.get("members", {}).get("memory_scope", "profile") if config else "profile"
        if scope == "member":
            member_id = _resolve_current_member_id()
            if member_id:
                member_dir = home / "members" / member_id / "memories"
                member_dir.mkdir(parents=True, exist_ok=True)
                return member_dir
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    return home / "memories"


def _resolve_current_member_id() -> str | None:
    """Get the current member ID from runtime env, CLI session file, or sole member."""
    env_mid = (os.environ.get("INTELLECT_MEMBER_ID") or "").strip()
    if env_mid:
        return env_mid
    home = get_intellect_home()
    try:
        session_file = home / ".cli-session.json"
        if session_file.exists():
            import json
            data = json.loads(session_file.read_text())
            mid = data.get("member_id")
            if mid:
                return mid
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    # (single-user: no multi-user membership DB)
    return None

ENTRY_DELIMITER = "\n§\n"


# ---------------------------------------------------------------------------
# Memory content scanning — lightweight check for injection/exfiltration
# in content that gets injected into the system prompt.
#
# Patterns live in ``tools/threat_patterns.py`` — the single source of truth
# shared with the context-file scanner and the tool-result delimiter system.
# Memory uses the "strict" scope (broadest pattern set) because:
#  - memory entries are user-curated; the user can rewrite a flagged entry
#  - memory enters the system prompt as a FROZEN snapshot, so a poisoned
#    entry persists for the entire session and across sessions until
#    explicitly removed.
# ---------------------------------------------------------------------------

from tools.threat_patterns import first_threat_message as _first_threat_message


def _scan_memory_content(content: str) -> Optional[str]:
    """Scan memory content for injection/exfil patterns. Returns error string if blocked."""
    return _first_threat_message(content, scope="strict")


def _drift_error(path: "Path", bak_path: str) -> Dict[str, Any]:
    """Build the error dict returned when external drift is detected.

    The on-disk memory file contains content that wouldn't round-trip
    through the tool's parser/serializer — flushing would discard the
    appended/edited content from a patch tool, shell append, manual edit,
    or sister-session write. We refuse the mutation, point the operator at
    the .bak.<ts> snapshot we took, and tell them what to do next.
    """
    return {
        "success": False,
        "error": (
            f"Refusing to write {path.name}: file on disk has content that "
            f"wouldn't round-trip through the memory tool (likely added by "
            f"the patch tool, a shell append, a manual edit, or a "
            f"concurrent session). A snapshot was saved to {bak_path}. "
            f"Resolve the drift first — either rewrite the file as a clean "
            f"§-delimited list of entries, or move the extra content out — "
            f"then retry. This guard exists to prevent silent data loss "
            f"(issue #26045)."
        ),
        "drift_backup": bak_path,
        "remediation": (
            "Open the .bak file, integrate the missing entries into the "
            "memory tool one at a time via memory(action=add, content=...), "
            "then remove or rewrite the original file to a clean state."
        ),
    }


class MemoryStore:
    """
    Bounded curated memory with file persistence. One instance per AIAgent.

    Maintains two parallel states:
      - _system_prompt_snapshot: frozen at load time, used for system prompt injection.
        Never mutated mid-session. Keeps prefix cache stable.
      - memory_entries / user_entries: live state, mutated by tool calls, persisted to disk.
        Tool responses always reflect this live state.
    """

    def __init__(self, memory_char_limit: int = 2200, user_char_limit: int = 1375):
        self.memory_entries: List[str] = []
        self.user_entries: List[str] = []
        self.memory_char_limit = memory_char_limit
        self.user_char_limit = user_char_limit
        # Guards in-memory entry state across commit/rollback. Lock order is
        # file lock -> state lock; committed_version only ever takes the state
        # lock, so readers never observe an uncommitted intermediate state.
        self._state_lock = threading.RLock()
        # Pre-compute mem_dir once to avoid repeated load_config() calls
        self._mem_dir: Path = get_memory_dir()
        # Frozen snapshot for system prompt -- set once at load_from_disk()
        self._system_prompt_snapshot: Dict[str, str] = {"memory": "", "user": ""}

    def load_from_disk(self):
        """Load entries from MEMORY.md and USER.md, capture system prompt snapshot.

        The frozen snapshot is what enters the system prompt. We scan each
        entry for injection/promptware patterns at snapshot-build time —
        ANY hit replaces the entry text in the snapshot with a placeholder
        like ``[BLOCKED: …]``, so a poisoned-on-disk memory file (supply
        chain, compromised tool, sister-session write) cannot inject into
        the system prompt.

        The live ``memory_entries`` / ``user_entries`` lists keep the
        original text so the user can still SEE poisoned entries via
        ``memory(action=read)`` and remove them — silently dropping them
        would hide the attack from the user.

        Scanning is deterministic from disk bytes, so the snapshot remains
        stable for the entire session (prefix-cache invariant holds).
        """
        self._mem_dir.mkdir(parents=True, exist_ok=True)
        # Deduplicate entries (preserves order, keeps first occurrence)
        memory_entries = list(
            dict.fromkeys(self._read_file(self._mem_dir / "MEMORY.md"))
        )
        user_entries = list(dict.fromkeys(self._read_file(self._mem_dir / "USER.md")))

        # Sanitize entries for the system-prompt snapshot only.  Live state
        # (memory_entries / user_entries) keeps the raw text so the user
        # can see + remove poisoned entries via the memory tool.
        sanitized_memory = self._sanitize_entries_for_snapshot(memory_entries, "MEMORY.md")
        sanitized_user = self._sanitize_entries_for_snapshot(user_entries, "USER.md")

        # Capture frozen snapshot for system prompt injection
        snapshot = {
            "memory": self._render_block("memory", sanitized_memory),
            "user": self._render_block("user", sanitized_user),
        }
        with self._state_lock:
            self.memory_entries = memory_entries
            self.user_entries = user_entries
            self._system_prompt_snapshot = snapshot

    @staticmethod
    def _sanitize_entries_for_snapshot(entries: List[str], filename: str) -> List[str]:
        """Return ``entries`` with any threat-matching entry replaced by a placeholder.

        Each entry is scanned with the shared threat-pattern library at the
        ``"strict"`` scope (same as memory writes).  On match, the entry is
        replaced in the returned list with ``"[BLOCKED: <filename> entry
        contained threat pattern: <ids>. Removed from system prompt.]"`` —
        the placeholder enters the snapshot, the original entry stays in
        live state for the user to inspect and delete.

        Empty or already-block-marker entries pass through unchanged.
        """
        from tools.threat_patterns import scan_for_threats

        sanitized: List[str] = []
        for entry in entries:
            if not entry or entry.startswith("[BLOCKED:"):
                sanitized.append(entry)
                continue
            findings = scan_for_threats(entry, scope="strict")
            if findings:
                logger.warning(
                    "Memory entry from %s blocked at load time: %s",
                    filename, ", ".join(findings),
                )
                sanitized.append(
                    f"[BLOCKED: {filename} entry contained threat pattern(s): "
                    f"{', '.join(findings)}. Removed from system prompt; "
                    f"use memory(action=read) to inspect and memory(action=remove) "
                    f"to delete the original.]"
                )
            else:
                sanitized.append(entry)
        return sanitized

    @staticmethod
    @contextmanager
    def _file_lock(path: Path):
        """Acquire an exclusive file lock for read-modify-write safety.

        Uses a separate .lock file so the memory file itself can still be
        atomically replaced via os.replace().
        """
        lock_path = path.with_suffix(path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        if fcntl is None and msvcrt is None:
            yield
            return

        fd = open(lock_path, "a+", encoding="utf-8")
        try:
            if fcntl:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                fd.seek(0)
                msvcrt.locking(fd.fileno(), msvcrt.LK_LOCK, 1)
            yield
        finally:
            if fcntl:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except (OSError, IOError):
                    pass
            elif msvcrt:
                try:
                    fd.seek(0)
                    msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
                except (OSError, IOError):
                    pass
            fd.close()

    def _path_for(self, target: str) -> Path:
        if target == "user":
            return self._mem_dir / "USER.md"
        return self._mem_dir / "MEMORY.md"

    def _reload_target(self, target: str) -> Optional[str]:
        """Re-read entries from disk into in-memory state.

        Called under file lock to get the latest state before mutating.
        Returns the backup path if external drift was detected (the on-disk
        file contains content that wouldn't round-trip through our
        parser/serializer, OR an entry larger than the store's char limit).
        When drift is detected the caller must abort the mutation —
        flushing would discard the un-roundtrippable content.
        Returns None on clean reload.
        """
        path = self._path_for(target)
        bak = self._detect_external_drift(target)
        fresh = self._read_file(path)
        fresh = list(dict.fromkeys(fresh))  # deduplicate
        self._set_entries(target, fresh)
        return bak

    def save_to_disk(self, target: str):
        """Persist entries to the appropriate file. Called after every mutation."""
        self._mem_dir.mkdir(parents=True, exist_ok=True)
        with self._state_lock:
            entries = list(self._entries_for(target))
            self._write_file(self._path_for(target), entries)

    def _entries_for(self, target: str) -> List[str]:
        with self._state_lock:
            if target == "user":
                return self.user_entries
            return self.memory_entries

    def committed_version(self, target: str) -> str:
        """Content version of *target*'s committed entries.

        Equal text yields an equal version in any process.  External memory
        providers can use it to tell a real committed change from a refused or
        unchanged write.

        Computed under the state lock: while a commit is writing to disk (or
        rolling back after a failed write), readers block and then see either
        the fully committed new state or the restored previous state.
        """
        with self._state_lock:
            joined = ENTRY_DELIMITER.join(self._entries_for(target))
            return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]

    def _set_entries(self, target: str, entries: List[str]):
        with self._state_lock:
            if target == "user":
                self.user_entries = entries
            else:
                self.memory_entries = entries

    def _char_count(self, target: str) -> int:
        entries = self._entries_for(target)
        if not entries:
            return 0
        return len(ENTRY_DELIMITER.join(entries))

    def _char_limit(self, target: str) -> int:
        if target == "user":
            return self.user_char_limit
        return self.memory_char_limit

    def _commit_target(self, target: str, new_entries: List[str]) -> None:
        """Persist *new_entries*, exposing them as committed state only on success."""
        with self._state_lock:
            previous = self._entries_for(target)
            self._set_entries(target, new_entries)
            try:
                self.save_to_disk(target)
            except BaseException:
                self._set_entries(target, previous)
                raise

    def _commit_batch(
        self,
        targets: List[str],
        originals: Dict[str, List[str]],
        working: Dict[str, List[str]],
        changed_targets: set[str],
    ) -> None:
        """Commit batch entries across memory and disk, rolling both back on failure.

        Caller holds the file locks for *targets*. The in-memory switch, every
        disk save and any rollback run under the state lock, so a concurrent
        ``committed_version`` reader only sees the pre-batch or post-batch
        state, never a half-written mix. Original file bytes (or absence) are
        captured for every changed target before writing; if a later target
        fails to save, already-written files and in-memory entries are restored.
        """
        ordered_changed = [t for t in targets if t in changed_targets]
        backups: Dict[str, Optional[bytes]] = {}
        for target in ordered_changed:
            path = self._path_for(target)
            try:
                backups[target] = path.read_bytes() if path.exists() else None
            except OSError as exc:
                raise RuntimeError(
                    f"Failed to back up memory file {path}: {exc}"
                ) from exc

        with self._state_lock:
            for target in targets:
                self._set_entries(target, working[target])
            attempted: List[str] = []
            try:
                for target in ordered_changed:
                    attempted.append(target)
                    self.save_to_disk(target)
            except BaseException:
                for target in targets:
                    self._set_entries(target, originals[target])
                for target in reversed(attempted):
                    try:
                        self._restore_file_backup(target, backups[target])
                    except Exception as exc:
                        logger.warning(
                            "Failed to restore memory file for target '%s' after "
                            "batch write failure: %s",
                            target,
                            exc,
                            exc_info=True,
                        )
                raise

    def _restore_file_backup(self, target: str, backup: Optional[bytes]) -> None:
        """Restore a target file to pre-batch bytes, or remove it if it was absent."""
        path = self._path_for(target)
        if backup is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        self._write_bytes_atomic(path, backup)

    def add(self, target: str, content: str) -> Dict[str, Any]:
        """Append a new entry. Returns error if it would exceed the char limit."""
        content = content.strip()
        if not content:
            return {"success": False, "error": "Content cannot be empty."}

        # Scan for injection/exfiltration before accepting
        scan_error = _scan_memory_content(content)
        if scan_error:
            return {"success": False, "error": scan_error}

        with self._file_lock(self._path_for(target)):
            # Re-read from disk under lock to pick up writes from other sessions.
            # If external drift was detected, the file was backed up to .bak.<ts>
            # — refuse the mutation so we don't clobber the un-roundtrippable
            # content the patch tool / shell append / sister session wrote.
            bak = self._reload_target(target)
            if bak:
                return _drift_error(self._path_for(target), bak)

            entries = self._entries_for(target)
            limit = self._char_limit(target)

            # Reject exact duplicates
            if content in entries:
                return self._success_response(
                    target,
                    _UNCHANGED_ADD_MESSAGE,
                    unchanged=True,
                )

            # Calculate what the new total would be
            new_entries = entries + [content]
            new_total = len(ENTRY_DELIMITER.join(new_entries))

            if new_total > limit:
                current = self._char_count(target)
                return {
                    "success": False,
                    "error": (
                        f"Memory at {current:,}/{limit:,} chars. "
                        f"Adding this entry ({len(content)} chars) would exceed the limit. "
                        f"Replace or remove existing entries first."
                    ),
                    "current_entries": entries,
                    "usage": f"{current:,}/{limit:,}",
                }

            self._commit_target(target, new_entries)

        return self._success_response(target, "Entry added.")

    def replace(self, target: str, old_text: str, new_content: str) -> Dict[str, Any]:
        """Find entry containing old_text substring, replace it with new_content.

        Replacing an entry's text with the same text is a successful no-op:
        ``unchanged=True`` is returned, nothing is written to disk and external
        memory providers are not notified.
        """
        old_text = old_text.strip()
        new_content = new_content.strip()
        if not old_text:
            return {"success": False, "error": "old_text cannot be empty."}
        if not new_content:
            return {"success": False, "error": "new_content cannot be empty. Use 'remove' to delete entries."}

        # Scan replacement content for injection/exfiltration
        scan_error = _scan_memory_content(new_content)
        if scan_error:
            return {"success": False, "error": scan_error}

        with self._file_lock(self._path_for(target)):
            bak = self._reload_target(target)
            if bak:
                return _drift_error(self._path_for(target), bak)

            entries = self._entries_for(target)
            matches = [(i, e) for i, e in enumerate(entries) if old_text in e]

            if not matches:
                return {"success": False, "error": f"No entry matched '{old_text}'."}

            if len(matches) > 1:
                # If all matches are identical (exact duplicates), operate on the first one
                unique_texts = {e for _, e in matches}
                if len(unique_texts) > 1:
                    previews = [e[:80] + ("..." if len(e) > 80 else "") for _, e in matches]
                    return {
                        "success": False,
                        "error": f"Multiple entries matched '{old_text}'. Be more specific.",
                        "matches": previews,
                    }
                # All identical -- safe to replace just the first

            idx = matches[0][0]
            if entries[idx] == new_content:
                return self._success_response(
                    target,
                    _UNCHANGED_REPLACE_MESSAGE,
                    unchanged=True,
                )
            limit = self._char_limit(target)

            # Check that replacement doesn't blow the budget
            test_entries = entries.copy()
            test_entries[idx] = new_content
            new_total = len(ENTRY_DELIMITER.join(test_entries))

            if new_total > limit:
                return {
                    "success": False,
                    "error": (
                        f"Replacement would put memory at {new_total:,}/{limit:,} chars. "
                        f"Shorten the new content or remove other entries first."
                    ),
                }

            self._commit_target(target, test_entries)

        return self._success_response(target, "Entry replaced.")

    def remove(self, target: str, old_text: str) -> Dict[str, Any]:
        """Remove the entry containing old_text substring."""
        old_text = old_text.strip()
        if not old_text:
            return {"success": False, "error": "old_text cannot be empty."}

        with self._file_lock(self._path_for(target)):
            bak = self._reload_target(target)
            if bak:
                return _drift_error(self._path_for(target), bak)

            entries = self._entries_for(target)
            matches = [(i, e) for i, e in enumerate(entries) if old_text in e]

            if not matches:
                return {"success": False, "error": f"No entry matched '{old_text}'."}

            if len(matches) > 1:
                # If all matches are identical (exact duplicates), remove the first one
                unique_texts = {e for _, e in matches}
                if len(unique_texts) > 1:
                    previews = [e[:80] + ("..." if len(e) > 80 else "") for _, e in matches]
                    return {
                        "success": False,
                        "error": f"Multiple entries matched '{old_text}'. Be more specific.",
                        "matches": previews,
                    }
                # All identical -- safe to remove just the first

            idx = matches[0][0]
            new_entries = entries.copy()
            new_entries.pop(idx)
            self._commit_target(target, new_entries)

        return self._success_response(target, "Entry removed.")

    @staticmethod
    def _simulate_add(
        entries: List[str], content: str, limit: int,
    ) -> tuple[List[str], Optional[Dict[str, Any]], bool]:
        """Return ``(new_entries, error, unchanged)`` for a batch add.

        A duplicate add is an unchanged success (no error) so it does not
        fail the rest of the batch.
        """
        content = content.strip()
        if not content:
            return entries, {"success": False, "error": "Content cannot be empty."}, False
        scan_error = _scan_memory_content(content)
        if scan_error:
            return entries, {"success": False, "error": scan_error}, False
        if content in entries:
            return entries, None, True
        new_entries = entries + [content]
        new_total = len(ENTRY_DELIMITER.join(new_entries))
        if new_total > limit:
            current = len(ENTRY_DELIMITER.join(entries)) if entries else 0
            return entries, {
                "success": False,
                "error": (
                    f"Memory at {current:,}/{limit:,} chars. "
                    f"Adding this entry ({len(content)} chars) would exceed the limit. "
                    f"Replace or remove existing entries first."
                ),
            }, False
        return new_entries, None, False

    @staticmethod
    def _simulate_replace(
        entries: List[str], old_text: str, new_content: str, limit: int,
    ) -> tuple[List[str], Optional[Dict[str, Any]], bool]:
        """Return ``(new_entries, error, unchanged)`` for a batch replace.

        A same-text replace is an unchanged success (no error) so it does not
        fail the rest of the batch and does not mark the target as changed.
        """
        old_text = old_text.strip()
        new_content = new_content.strip()
        if not old_text:
            return entries, {"success": False, "error": "old_text cannot be empty."}, False
        if not new_content:
            return entries, {
                "success": False,
                "error": "new_content cannot be empty. Use 'remove' to delete entries.",
            }, False
        scan_error = _scan_memory_content(new_content)
        if scan_error:
            return entries, {"success": False, "error": scan_error}, False
        matches = [(i, e) for i, e in enumerate(entries) if old_text in e]
        if not matches:
            return entries, {"success": False, "error": f"No entry matched '{old_text}'."}, False
        if len(matches) > 1:
            unique_texts = {e for _, e in matches}
            if len(unique_texts) > 1:
                previews = [e[:80] + ("..." if len(e) > 80 else "") for _, e in matches]
                return entries, {
                    "success": False,
                    "error": f"Multiple entries matched '{old_text}'. Be more specific.",
                    "matches": previews,
                }, False
        idx = matches[0][0]
        if entries[idx] == new_content:
            return entries, None, True
        test_entries = entries.copy()
        test_entries[idx] = new_content
        new_total = len(ENTRY_DELIMITER.join(test_entries))
        if new_total > limit:
            return entries, {
                "success": False,
                "error": (
                    f"Replacement would put memory at {new_total:,}/{limit:,} chars. "
                    f"Shorten the new content or remove other entries first."
                ),
            }, False
        return test_entries, None, False

    @staticmethod
    def _simulate_remove(entries: List[str], old_text: str) -> tuple[List[str], Optional[Dict[str, Any]]]:
        old_text = old_text.strip()
        if not old_text:
            return entries, {"success": False, "error": "old_text cannot be empty."}
        matches = [(i, e) for i, e in enumerate(entries) if old_text in e]
        if not matches:
            return entries, {"success": False, "error": f"No entry matched '{old_text}'."}
        if len(matches) > 1:
            unique_texts = {e for _, e in matches}
            if len(unique_texts) > 1:
                previews = [e[:80] + ("..." if len(e) > 80 else "") for _, e in matches]
                return entries, {
                    "success": False,
                    "error": f"Multiple entries matched '{old_text}'. Be more specific.",
                    "matches": previews,
                }
        test_entries = entries.copy()
        test_entries.pop(matches[0][0])
        return test_entries, None

    def apply_batch(self, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Apply multiple memory operations atomically (all succeed or none persist).

        No-op operations (duplicate add, replace that would rewrite an entry
        with identical text) are reported as unchanged, do not mark their
        target as changed and do not notify external providers. If a write to a
        later target fails, in-memory entries and any target files already
        written in this batch are restored to their pre-batch state.
        """
        if not operations:
            return {"success": False, "error": "operations cannot be empty."}
        if len(operations) > MAX_BATCH_OPERATIONS:
            return {
                "success": False,
                "error": f"Too many operations (max {MAX_BATCH_OPERATIONS}).",
            }

        parsed: List[Dict[str, Any]] = []
        for index, raw in enumerate(operations):
            if not isinstance(raw, dict):
                return {
                    "success": False,
                    "error": f"Operation {index} must be an object.",
                }
            action = (raw.get("action") or "").strip()
            target = (raw.get("target") or "memory").strip()
            if target not in {"memory", "user"}:
                return {
                    "success": False,
                    "error": f"Operation {index}: invalid target '{target}'. Use 'memory' or 'user'.",
                }
            if action not in {"add", "replace", "remove"}:
                return {
                    "success": False,
                    "error": f"Operation {index}: unknown action '{action}'.",
                }
            parsed.append({
                "index": index,
                "action": action,
                "target": target,
                "content": raw.get("content"),
                "old_text": raw.get("old_text"),
            })

        targets = sorted({op["target"] for op in parsed}, key=lambda t: (0 if t == "memory" else 1))

        from contextlib import ExitStack

        with ExitStack() as stack:
            for target in targets:
                stack.enter_context(self._file_lock(self._path_for(target)))

            for target in targets:
                bak = self._reload_target(target)
                if bak:
                    return _drift_error(self._path_for(target), bak)

            originals: Dict[str, List[str]] = {
                t: list(self._entries_for(t)) for t in targets
            }
            working: Dict[str, List[str]] = {
                t: list(entries) for t, entries in originals.items()
            }
            results: List[Dict[str, Any]] = []
            unchanged_operations: List[int] = []
            changed_targets: set[str] = set()

            for op in parsed:
                target = op["target"]
                entries = working[target]
                limit = self._char_limit(target)
                err: Optional[Dict[str, Any]] = None
                op_unchanged = False

                if op["action"] == "add":
                    if not op.get("content"):
                        err = {"success": False, "error": "Content is required for 'add' action."}
                        new_entries = entries
                    else:
                        new_entries, err, op_unchanged = self._simulate_add(
                            entries, op["content"], limit,
                        )
                elif op["action"] == "replace":
                    if not op.get("old_text"):
                        err = {"success": False, "error": "old_text is required for 'replace' action."}
                    elif not op.get("content"):
                        err = {"success": False, "error": "content is required for 'replace' action."}
                    else:
                        new_entries, err, op_unchanged = self._simulate_replace(
                            entries, op["old_text"], op["content"], limit,
                        )
                else:
                    if not op.get("old_text"):
                        err = {"success": False, "error": "old_text is required for 'remove' action."}
                    else:
                        new_entries, err = self._simulate_remove(entries, op["old_text"])

                if err:
                    err["index"] = op["index"]
                    err["action"] = op["action"]
                    err["target"] = target
                    return {
                        "success": False,
                        "error": err.get("error", "Batch operation failed."),
                        "failed_at": op["index"],
                        "results": results,
                        **{k: v for k, v in err.items() if k not in {"success", "error"}},
                    }

                working[target] = new_entries
                item: Dict[str, Any] = {
                    "index": op["index"],
                    "action": op["action"],
                    "target": target,
                    "success": True,
                    "message": f"{op['action']} on {target} ok",
                }
                if op_unchanged:
                    # 1-based index list mirrors Hermes' unchanged_operations.
                    unchanged_operations.append(op["index"] + 1)
                    item["unchanged"] = True
                    if op["action"] == "replace":
                        item["message"] = _UNCHANGED_REPLACE_MESSAGE
                    else:
                        item["message"] = _UNCHANGED_ADD_MESSAGE
                else:
                    changed_targets.add(target)
                results.append(item)

            self._commit_batch(targets, originals, working, changed_targets)

        summary = f"{len(results)}/{len(parsed)} operations applied"
        final: Dict[str, Any] = {
            "success": True,
            "results": results,
            "summary": summary,
            "message": summary,
        }
        if unchanged_operations:
            final["unchanged_operations"] = unchanged_operations
        if len(targets) == 1:
            final.update(self._success_response(targets[0], summary))
        else:
            final["targets"] = {
                t: {
                    "entries": self._entries_for(t),
                    "usage": self._success_response(t)["usage"],
                }
                for t in targets
            }
        return final

    def format_for_system_prompt(self, target: str) -> Optional[str]:
        """
        Return the frozen snapshot for system prompt injection.

        This returns the state captured at load_from_disk() time, NOT the live
        state. Mid-session writes do not affect this. This keeps the system
        prompt stable across all turns, preserving the prefix cache.

        Returns None if the snapshot is empty (no entries at load time).
        """
        block = self._system_prompt_snapshot.get(target, "")
        return block if block else None

    # -- Internal helpers --

    def _success_response(
        self, target: str, message: str = None, *, unchanged: bool = False,
    ) -> Dict[str, Any]:
        with self._state_lock:
            entries = self._entries_for(target)
            current = self._char_count(target)
            limit = self._char_limit(target)
            pct = min(100, int((current / limit) * 100)) if limit > 0 else 0

            resp = {
                "success": True,
                "target": target,
                "entries": entries,
                "usage": f"{pct}% — {current:,}/{limit:,} chars",
                "entry_count": len(entries),
            }
            if unchanged:
                resp["unchanged"] = True
            if message:
                resp["message"] = message
            return resp

    def _render_block(self, target: str, entries: List[str]) -> str:
        """Render a system prompt block with header and usage indicator."""
        if not entries:
            return ""

        limit = self._char_limit(target)
        content = ENTRY_DELIMITER.join(entries)
        current = len(content)
        pct = min(100, int((current / limit) * 100)) if limit > 0 else 0

        if target == "user":
            header = f"USER PROFILE (who the user is) [{pct}% — {current:,}/{limit:,} chars]"
        else:
            header = f"MEMORY (your personal notes) [{pct}% — {current:,}/{limit:,} chars]"

        separator = "═" * 46
        return f"{separator}\n{header}\n{separator}\n{content}"

    @staticmethod
    def _read_file(path: Path) -> List[str]:
        """Read a memory file and split into entries.

        No file locking needed: _write_file uses atomic rename, so readers
        always see either the previous complete file or the new complete file.
        """
        if not path.exists():
            return []
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, IOError):
            return []

        if not raw.strip():
            return []

        # Use ENTRY_DELIMITER for consistency with _write_file. Splitting by "§"
        # alone would incorrectly split entries that contain "§" in their content.
        entries = [e.strip() for e in raw.split(ENTRY_DELIMITER)]
        return [e for e in entries if e]

    def _detect_external_drift(self, target: str) -> Optional[str]:
        """Return a backup-path string if on-disk content shows external drift.

        The memory file is supposed to be a list of small entries the tool
        wrote, joined by §. Detect drift via two signals:

        1. Round-trip mismatch — re-parsing and re-serializing the file
           doesn't produce identical bytes (rare; would catch oddly-encoded
           delimiters).
        2. Entry-size overflow — any single parsed entry exceeds the
           store's whole-file char limit. The tool budgets the ENTIRE store
           against that limit; no single tool-written entry can exceed it.
           When we see one entry larger than the limit, an external writer
           (patch tool, shell append, manual edit, sister session) appended
           free-form content into what the tool will treat as one entry.
           Flushing would then truncate that entry to the model's new
           content, discarding the appended bytes — issue #26045.

        Returns the absolute path of the .bak file when drift was found and
        backed up; returns None when the file looks tool-shaped.

        Note: this is an INSTANCE method (not static) because we need the
        per-target char_limit for signal #2.
        """
        path = self._path_for(target)
        if not path.exists():
            return None
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, IOError):
            return None
        if not raw.strip():
            return None

        parsed = [e.strip() for e in raw.split(ENTRY_DELIMITER) if e.strip()]
        roundtrip = ENTRY_DELIMITER.join(parsed)

        char_limit = self._char_limit(target)
        max_entry_len = max((len(e) for e in parsed), default=0)

        drift_detected = (raw.strip() != roundtrip) or (max_entry_len > char_limit)
        if not drift_detected:
            return None

        # Drift confirmed — snapshot the file so the operator can recover
        # whatever the external writer added, then return the .bak path so
        # the caller can refuse the mutation.
        ts = int(time.time())
        bak_path = path.with_suffix(path.suffix + f".bak.{ts}")
        try:
            bak_path.write_text(raw, encoding="utf-8")
        except (OSError, IOError):
            return str(bak_path) + " (BACKUP FAILED — file unchanged on disk)"
        return str(bak_path)

    @staticmethod
    def _write_file(path: Path, entries: List[str]):
        """Write entries to a memory file using atomic temp-file + rename.

        Previous implementation used open("w") + flock, but "w" truncates the
        file *before* the lock is acquired, creating a race window where
        concurrent readers see an empty file. Atomic rename avoids this:
        readers always see either the old complete file or the new one.
        """
        content = ENTRY_DELIMITER.join(entries) if entries else ""
        try:
            # Write to temp file in same directory (same filesystem for atomic rename)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent), suffix=".tmp", prefix=".mem_"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(content)
                    f.flush()
                    os.fsync(f.fileno())
                atomic_replace(tmp_path, path)
            except BaseException:
                # Clean up temp file on any failure
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except (OSError, IOError) as e:
            raise RuntimeError(f"Failed to write memory file {path}: {e}")

    @staticmethod
    def _write_bytes_atomic(path: Path, payload: bytes) -> None:
        """Write raw bytes to *path* via temp file + fsync + atomic rename."""
        fd, tmp_path = tempfile.mkstemp(
            dir=str(path.parent), suffix=".tmp", prefix=".mem_restore_"
        )
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            atomic_replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


MIRRORED_MEMORY_WRITE_ACTIONS = frozenset({"add", "replace"})


def _memory_write_content(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _memory_write_result_dict(function_result: Any) -> Optional[Dict[str, Any]]:
    if isinstance(function_result, str):
        try:
            parsed = json.loads(function_result)
        except (TypeError, ValueError):
            return None
    elif isinstance(function_result, dict):
        parsed = function_result
    else:
        return None
    return parsed if isinstance(parsed, dict) else None


def _committed_batch_write_events(
    parsed: Dict[str, Any], operations: List[Any],
) -> List[Dict[str, Any]]:
    """Return committed add/replace events for a successful memory batch."""
    unchanged_operations: set[int] = set()
    raw_unchanged = parsed.get("unchanged_operations")
    if isinstance(raw_unchanged, (list, tuple, set)):
        for value in raw_unchanged:
            if isinstance(value, int) and not isinstance(value, bool):
                unchanged_operations.add(value)

    results = parsed.get("results")
    results_list = results if isinstance(results, list) else []
    indexed: Dict[int, Dict[str, Any]] = {}
    for item in results_list:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if isinstance(index, int) and not isinstance(index, bool):
            indexed[index] = item
    # apply_batch result indexes are 0-based positions.  Only use them when
    # they map cleanly onto the request; otherwise rely on positional order.
    use_index = (
        len(indexed) == len(operations)
        and set(indexed) == set(range(len(operations)))
    )

    events: List[Dict[str, Any]] = []
    for position, op in enumerate(operations):
        if not isinstance(op, dict):
            continue
        item: Optional[Dict[str, Any]] = None
        if use_index:
            item = indexed.get(position)
        elif position < len(results_list) and isinstance(results_list[position], dict):
            item = results_list[position]
        if item is not None:
            if item.get("success") is False or item.get("unchanged") is True:
                continue
        if (position + 1) in unchanged_operations:
            continue
        action = str((item or {}).get("action") or op.get("action") or "").strip()
        if action not in MIRRORED_MEMORY_WRITE_ACTIONS:
            continue
        target = (
            str((item or {}).get("target") or op.get("target") or "memory").strip()
            or "memory"
        )
        events.append({
            "action": action,
            "target": target,
            "content": _memory_write_content(op.get("content")),
        })
    return events


def committed_memory_write_events(
    function_result: Any, function_args: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Return committed add/replace writes performed by a memory tool call.

    ``function_result`` is the JSON string returned by :func:`memory_tool` (a
    parsed dict is accepted too).  Returns an empty list for non-success
    results, staged/refused writes, unchanged adds/replaces, and non-mirrored
    actions.
    """
    parsed = _memory_write_result_dict(function_result)
    if parsed is None:
        return []
    if parsed.get("success") is not True:
        return []
    if parsed.get("staged") is True or parsed.get("refused") is True:
        return []

    args = function_args if isinstance(function_args, dict) else {}
    operations = args.get("operations")
    if isinstance(operations, list):
        return _committed_batch_write_events(parsed, operations)

    if parsed.get("unchanged") is True:
        return []
    action = str(args.get("action") or "").strip()
    if action not in MIRRORED_MEMORY_WRITE_ACTIONS:
        return []
    target = str(args.get("target") or "memory").strip() or "memory"
    return [{
        "action": action,
        "target": target,
        "content": _memory_write_content(args.get("content")),
    }]


def notify_memory_provider_writes(
    memory_manager: Any,
    memory_store: Any,
    function_result: Any,
    function_args: Dict[str, Any],
    *,
    build_metadata: Callable[[], Optional[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Mirror committed built-in memory writes to an external memory provider.

    Only committed add/replace operations are reported; failed/refused/staged
    results and unchanged adds/replaces (duplicate add, same-text replace) are
    skipped.  Every notification gets its own copy of the provenance metadata
    plus ``scope_version`` for that operation's target
    (``MemoryStore.committed_version``).
    """
    events = committed_memory_write_events(function_result, function_args)
    notified: List[Dict[str, Any]] = []
    for event in events:
        try:
            metadata = dict(build_metadata() or {})
        except Exception:
            logger.debug("memory write metadata build failed", exc_info=True)
            metadata = {}
        target = event["target"]
        committed_version = getattr(memory_store, "committed_version", None)
        if callable(committed_version):
            try:
                scope_version = committed_version(target)
            except Exception:
                scope_version = None
            if scope_version:
                metadata["scope_version"] = scope_version
        try:
            memory_manager.on_memory_write(
                event["action"],
                target,
                event["content"],
                metadata=metadata,
            )
        except Exception:
            logger.debug("memory provider write notification failed", exc_info=True)
            continue
        notified.append(event)
    return notified


def memory_tool(
    action: str = None,
    target: str = "memory",
    content: str = None,
    old_text: str = None,
    operations: Optional[List[Dict[str, Any]]] = None,
    store: Optional[MemoryStore] = None,
) -> str:
    """
    Single entry point for the memory tool. Dispatches to MemoryStore methods.

    Returns JSON string with results.
    """
    if store is None:
        return tool_error("Memory is not available. It may be disabled in config or this environment.", success=False)

    if operations is not None:
        if action:
            return tool_error(
                "Provide either 'operations' or single-action fields (action/target), not both.",
                success=False,
            )
        if not isinstance(operations, list):
            return tool_error("'operations' must be an array.", success=False)
        result = store.apply_batch(operations)
        return json.dumps(result, ensure_ascii=False)

    if not action:
        return tool_error("Either 'operations' or 'action' is required.", success=False)

    if target not in {"memory", "user"}:
        return tool_error(f"Invalid target '{target}'. Use 'memory' or 'user'.", success=False)

    if action == "add":
        if not content:
            return tool_error("Content is required for 'add' action.", success=False)
        result = store.add(target, content)

    elif action == "replace":
        if not old_text:
            return tool_error("old_text is required for 'replace' action.", success=False)
        if not content:
            return tool_error("content is required for 'replace' action.", success=False)
        result = store.replace(target, old_text, content)

    elif action == "remove":
        if not old_text:
            return tool_error("old_text is required for 'remove' action.", success=False)
        result = store.remove(target, old_text)

    else:
        return tool_error(f"Unknown action '{action}'. Use: add, replace, remove", success=False)

    return json.dumps(result, ensure_ascii=False)


def check_memory_requirements() -> bool:
    """Memory tool has no external requirements -- always available."""
    return True


# =============================================================================
# OpenAI Function-Calling Schema
# =============================================================================

MEMORY_SCHEMA = {
    "name": "memory",
    "description": (
        "Save durable information to persistent memory that survives across sessions. "
        "Memory is injected into future turns, so keep it compact and focused on facts "
        "that will still matter later.\n\n"
        "WHEN TO SAVE (do this proactively, don't wait to be asked):\n"
        "- User corrects you or says 'remember this' / 'don't do that again'\n"
        "- User shares a preference, habit, or personal detail (name, role, timezone, coding style)\n"
        "- You discover something about the environment (OS, installed tools, project structure)\n"
        "- You learn a convention, API quirk, or workflow specific to this user's setup\n"
        "- You identify a stable fact that will be useful again in future sessions\n\n"
        "PRIORITY: User preferences and corrections > environment facts > procedural knowledge. "
        "The most valuable memory prevents the user from having to repeat themselves.\n\n"
        "Do NOT save task progress, session outcomes, completed-work logs, or temporary TODO "
        "state to memory; use session_search to recall those from past transcripts.\n"
        "If you've discovered a new way to do something, solved a problem that could be "
        "necessary later, save it as a skill with the skill tool.\n\n"
        "TWO TARGETS:\n"
        "- 'user': who the user is -- name, role, preferences, communication style, pet peeves\n"
        "- 'memory': your notes -- environment facts, project conventions, tool quirks, lessons learned\n\n"
        "ACTIONS: add (new entry), replace (update existing -- old_text identifies it), "
        "remove (delete -- old_text identifies it).\n\n"
        "BATCH: pass ``operations`` as an array of {action, target, content?, old_text?} "
        "objects to apply multiple changes atomically (all succeed or none are written). "
        "Do not combine ``operations`` with top-level ``action``.\n\n"
        "SKIP: trivial/obvious info, things easily re-discovered, raw data dumps, and temporary task state."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "operations": {
                "type": "array",
                "description": (
                    "Batch of memory operations applied atomically. Each item needs "
                    "action + target; content/old_text per action. Mutually exclusive "
                    "with top-level action."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["add", "replace", "remove"],
                        },
                        "target": {
                            "type": "string",
                            "enum": ["memory", "user"],
                        },
                        "content": {"type": "string"},
                        "old_text": {"type": "string"},
                    },
                    "required": ["action", "target"],
                },
            },
            "action": {
                "type": "string",
                "enum": ["add", "replace", "remove"],
                "description": "The action to perform (single-op mode). Omit when using operations.",
            },
            "target": {
                "type": "string",
                "enum": ["memory", "user"],
                "description": "Which memory store: 'memory' for personal notes, 'user' for user profile."
            },
            "content": {
                "type": "string",
                "description": "The entry content. Required for 'add' and 'replace'."
            },
            "old_text": {
                "type": "string",
                "description": "Short unique substring identifying the entry to replace or remove."
            },
        },
        "required": [],
    },
}


# --- Registry ---
from tools.registry import registry, tool_error

registry.register(
    name="memory",
    toolset="memory",
    schema=MEMORY_SCHEMA,
    handler=lambda args, **kw: memory_tool(
        action=args.get("action"),
        target=args.get("target", "memory"),
        content=args.get("content"),
        old_text=args.get("old_text"),
        operations=args.get("operations"),
        store=kw.get("store")),
    check_fn=check_memory_requirements,
    emoji="🧠",
)
