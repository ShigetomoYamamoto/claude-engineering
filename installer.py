#!/usr/bin/env python3
"""Generic, copy-based installer for a Claude Code config "foundation" pack.

This module contains NO domain-specific content. It is parameterized entirely
by a `Pack` description (name, target kind, source repo, managed paths, an
optional settings fragment to merge). A concrete pack (e.g. "claude-core")
wires up a `Pack` instance and calls `main(pack, argv)` from its own thin
entry-point script (see install.py).

Design summary
--------------
- Everything is COPIED (not symlinked) from `repo_root` into the resolved
  target directory. A manifest file (`.<pack>.manifest.json`) at the target
  root records exactly which files this pack put there and their sha256, so
  later runs can tell NEW / UPDATE / UNCHANGED / COLLISION / LOCAL_MODIFIED /
  REMOVE_STALE apart.
- install/update always compute the full plan BEFORE writing anything
  (plan-then-apply). If the plan contains a COLLISION (an untracked file
  already sits at a path this pack wants to manage) or a LOCAL_MODIFIED file
  (the user edited a previously-installed file), the run aborts with exit
  code 3 and writes nothing -- unless `--force` is given, in which case the
  existing file is backed up first and then overwritten.
- Every write/delete is boundary-checked: the resolved path must be inside
  the resolved target directory, or the operation refuses to proceed.
- A pack may also install a git-native guard into the target's repository
  (`Pack.git_hooks_source`, see "git hooks" below; `--no-git-hooks` skips it).
  That step runs AFTER the managed copy has been applied; if it hits a conflict
  (foreign hook, core.hooksPath) it returns exit code 3 -- so 3 means "nothing
  was written" for a plan conflict but "applied, except the git hooks" here.
- Before writing anything, install/update/uninstall check that every path they
  touch resolves inside the target and that an existing settings.json is a
  writable JSON object of a shape they can merge; otherwise exit 3, nothing
  written. install/update add new files, then merge settings.json, then replace
  and remove, so an interrupted run leaves no hook entry without its script.
- `settings.json` is never blindly overwritten. Only the fragment's own keys
  are merged in (see `_merge_settings_dict`), a live key is never deleted
  (PreToolUse/PostToolUse swap only this pack's own hooks, ADR-031),
  and the file is backed up first. The only removals are the entries a pack
  retired (`retired_allow` / `retired_deny` / `retired_plugins`).
- A pack that stops shipping hooks lists them in `Pack.retired_hooks`; update
  removes their entries even when the fragment has no `hooks` at all, and even
  with no manifest (a clone holding only a committed settings.json).
- uninstall also takes this pack's own PreToolUse/PostToolUse entries out of
  `settings.json` (backed up first) for the files that go away: a command naming
  a missing script exits 2, which blocks every matching tool call. Every other
  key stays, as does the entry of a locally modified file that is left in place.
"""

from __future__ import annotations

import argparse
import hashlib
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional

# ---------------------------------------------------------------------------
# Plan action labels
# ---------------------------------------------------------------------------

NEW = "NEW"
UPDATE = "UPDATE"
UNCHANGED = "UNCHANGED"
COLLISION = "COLLISION"
LOCAL_MODIFIED = "LOCAL_MODIFIED"
REMOVE_STALE = "REMOVE_STALE"
STALE_LOCAL_MODIFIED = "STALE_LOCAL_MODIFIED"

_PLAN_ORDER = (
    NEW,
    UPDATE,
    UNCHANGED,
    COLLISION,
    LOCAL_MODIFIED,
    REMOVE_STALE,
    STALE_LOCAL_MODIFIED,
)

_BLOCKING_ACTIONS = (COLLISION, LOCAL_MODIFIED)

EXIT_OK = 0
EXIT_USAGE_ERROR = 1
EXIT_APPLY_ERROR = 2
EXIT_CONFLICT = 3


class UsageError(Exception):
    """Raised for bad CLI arguments / target resolution problems."""


class SettingsError(Exception):
    """The live settings.json cannot be merged safely."""


class BoundaryViolation(Exception):
    """Raised if an operation would write/delete outside the resolved target."""


# ---------------------------------------------------------------------------
# Pack description
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pack:
    name: str
    kind: str  # "global" | "project"
    repo_root: Path
    managed_paths: List[str]
    settings_fragment: Optional[str] = None
    other_domain_manifests: List[str] = field(default_factory=list)
    # Repo-relative script installed as the per-repository git hooks (see "git hooks" below).
    git_hooks_source: Optional[str] = None
    # permissions.allow / permissions.deny entries this pack used to ship and no longer does. `update`
    # removes exactly these strings from the live settings.json (the merge otherwise only ever adds);
    # anything else in the user's allow / deny list is untouched.
    retired_allow: List[str] = field(default_factory=list)
    retired_deny: List[str] = field(default_factory=list)
    # enabledPlugins keys this pack used to ship. `update` removes one only while the live value is
    # still exactly `true` (a user's `false` stays) and the fragment does not ship it.
    retired_plugins: List[str] = field(default_factory=list)
    # Rels of hook files this pack has ever shipped. settings.json entries running them count as
    # ours for update and uninstall even when no manifest records them.
    retired_hooks: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.kind not in ("global", "project"):
            raise ValueError(f"unknown pack kind: {self.kind!r}")

    @property
    def manifest_name(self) -> str:
        return f".{self.name}.manifest.json"

    @property
    def backup_root_name(self) -> str:
        return f".{self.name}.backup"


@dataclass(frozen=True)
class PlanEntry:
    rel: str
    action: str
    src_hash: Optional[str] = None
    recorded_hash: Optional[str] = None


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%dT%H%M%S%f")


def _git_revision(repo_root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if completed.returncode == 0:
        rev = completed.stdout.strip()
        if rev:
            return rev
    return "unknown"


def path_within_target(target: Path, candidate: Path) -> Path:
    """Resolve `candidate` and assert it lives inside resolved `target`.

    Returns the resolved path on success; raises BoundaryViolation otherwise.
    This is the boundary guard used before every write/delete.
    """
    target_r = target.resolve()
    candidate_r = candidate.resolve()
    try:
        candidate_r.relative_to(target_r)
    except ValueError:
        raise BoundaryViolation(
            f"refusing to write outside target: {candidate_r} is not inside {target_r}"
        ) from None
    return candidate_r


# ---------------------------------------------------------------------------
# Managed source discovery
# ---------------------------------------------------------------------------


def discover_managed_files(pack: Pack) -> Dict[str, Path]:
    """Every regular file under pack.managed_paths, keyed by path relative to
    repo_root (POSIX string). Excludes the settings fragment file itself.
    """
    result: Dict[str, Path] = {}
    fragment_rel = pack.settings_fragment
    for name in pack.managed_paths:
        base = pack.repo_root / name
        if base.is_file():
            rel = name
            if fragment_rel and rel == fragment_rel:
                continue
            result[rel] = base
        elif base.is_dir():
            for p in sorted(base.rglob("*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(pack.repo_root).as_posix()
                # Bytecode is a build by-product (gitignored), never shipped.
                if "__pycache__" in p.relative_to(pack.repo_root).parts or p.suffix == ".pyc":
                    continue
                if fragment_rel and rel == fragment_rel:
                    continue
                result[rel] = p
    return dict(sorted(result.items()))


# ---------------------------------------------------------------------------
# Manifest I/O
# ---------------------------------------------------------------------------


def load_manifest(target: Path, pack: Pack) -> Optional[dict]:
    path = target / pack.manifest_name
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"warning: manifest at {path} is present but corrupt/unreadable "
            f"({exc}); treating as not installed.",
            file=sys.stderr,
        )
        return None


def _manifest_backup(target: Path, backup_dir: Path) -> str:
    """Backup location as recorded in the manifest: relative to `target`, so the
    committed manifest never carries an absolute (home) path. Nothing reads it back;
    an old manifest that still holds an absolute `backup` / `target` loads unchanged."""
    return backup_dir.relative_to(target).as_posix()


def write_manifest(target: Path, pack: Pack, data: dict) -> None:
    path = path_within_target(target, target / pack.manifest_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Plan computation (read-only)
# ---------------------------------------------------------------------------


def compute_plan(
    pack: Pack, target: Path, managed: Dict[str, Path], installed: Optional[dict]
) -> List[PlanEntry]:
    installed_files = (installed or {}).get("files", {})
    entries: List[PlanEntry] = []

    for rel, src_path in managed.items():
        src_hash = sha256_file(src_path)
        tgt_path = target / rel
        recorded = installed_files.get(rel)
        # Symlink-aware existence: Path.exists() follows symlinks and reports
        # False for a *broken* symlink, which would otherwise misclassify a
        # symlink planted at a managed path as NEW and let it be written
        # through. is_symlink() never follows, so this is true whenever
        # something (even a dangling link) sits at tgt_path.
        is_symlink = tgt_path.is_symlink()
        lexists = is_symlink or tgt_path.exists()
        if not lexists:
            action = NEW
        elif recorded is None:
            # Untracked pre-existing entry -- a symlink (broken or not) is
            # never followed/overwritten; an untracked regular file is
            # likewise a collision.
            action = COLLISION
        elif is_symlink:
            # This pack previously installed a plain file here; something has
            # since replaced it with a symlink -- treat as a local edit.
            action = LOCAL_MODIFIED
        else:
            tgt_hash = sha256_file(tgt_path)
            if tgt_hash != recorded:
                action = LOCAL_MODIFIED
            elif src_hash == recorded:
                action = UNCHANGED
            else:
                action = UPDATE
        entries.append(PlanEntry(rel, action, src_hash, recorded))

    managed_rels = set(managed.keys())
    for rel, recorded in installed_files.items():
        if rel in managed_rels:
            continue
        tgt_path = target / rel
        if not tgt_path.exists():
            entries.append(PlanEntry(rel, REMOVE_STALE, None, recorded))
            continue
        tgt_hash = sha256_file(tgt_path)
        if tgt_hash == recorded:
            entries.append(PlanEntry(rel, REMOVE_STALE, None, recorded))
        else:
            entries.append(PlanEntry(rel, STALE_LOCAL_MODIFIED, None, recorded))

    return entries


def _print_plan(pack: Pack, target: Path, entries: List[PlanEntry]) -> None:
    by_action = {a: [e.rel for e in entries if e.action == a] for a in _PLAN_ORDER}
    print(f"=== {pack.name}: plan for {target} ===")
    any_entries = False
    for action in _PLAN_ORDER:
        rels = by_action[action]
        if not rels:
            continue
        any_entries = True
        print(f"[{action}] ({len(rels)})")
        for rel in rels:
            print(f"  - {rel}")
    if not any_entries:
        print("(no managed files found)")
    counts = ", ".join(f"{a}={len(by_action[a])}" for a in _PLAN_ORDER if by_action[a])
    print(f"summary: {counts if counts else 'no changes'}")


# ---------------------------------------------------------------------------
# Apply (writes)
# ---------------------------------------------------------------------------


def apply_plan(
    pack: Pack,
    target: Path,
    entries: List[PlanEntry],
    managed: Dict[str, Path],
    force: bool,
    backup_dir: Path,
    progress: Dict[str, str],
) -> bool:
    """Apply a previously-computed plan.

    `progress` is a caller-owned {rel: hash} map (typically seeded with the
    previously-installed files) that this function mutates IN PLACE as each
    file actually lands on disk. If an exception (e.g. from shutil.copy2)
    propagates mid-loop, the caller still sees, in `progress`, exactly the
    files that made it to disk -- this is what makes a crash mid-apply
    recoverable: the caller can persist `progress` as the manifest even on
    failure, so a re-run classifies those files as UNCHANGED rather than
    LOCAL_MODIFIED.

    Returns whether any backup was written.
    """
    target.mkdir(parents=True, exist_ok=True)
    backup_used = False

    def _backup_if_exists(tgt_path: Path, rel: str) -> None:
        nonlocal backup_used
        if tgt_path.exists():
            dest = path_within_target(target, backup_dir / rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tgt_path, dest)
            backup_used = True

    for e in entries:
        tgt_path = target / e.rel

        if e.action in (NEW, UPDATE):
            path_within_target(target, tgt_path)
            _backup_if_exists(tgt_path, e.rel)
            tgt_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(managed[e.rel], tgt_path)
            progress[e.rel] = e.src_hash

        elif e.action in _BLOCKING_ACTIONS:
            if force:
                if tgt_path.is_symlink():
                    # Never copy2 *through* a symlink (it could point outside
                    # the target): back up what it currently resolves to,
                    # unlink the link itself, then re-resolve -- now that the
                    # leaf is gone, resolution can't escape through it -- and
                    # write a real file in its place.
                    _backup_if_exists(tgt_path, e.rel)
                    tgt_path.unlink()
                    resolved = path_within_target(target, tgt_path)
                else:
                    resolved = path_within_target(target, tgt_path)
                    _backup_if_exists(tgt_path, e.rel)
                resolved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(managed[e.rel], resolved)
                progress[e.rel] = e.src_hash
            # else: unreachable in practice -- caller aborts before calling
            # apply_plan when blocking entries exist and force is False.

        elif e.action == UNCHANGED:
            progress[e.rel] = e.src_hash

        elif e.action == REMOVE_STALE:
            path_within_target(target, tgt_path)
            _backup_if_exists(tgt_path, e.rel)
            if tgt_path.exists():
                tgt_path.unlink()
            progress.pop(e.rel, None)

        elif e.action == STALE_LOCAL_MODIFIED:
            if force:
                path_within_target(target, tgt_path)
                _backup_if_exists(tgt_path, e.rel)
                if tgt_path.exists():
                    tgt_path.unlink()
                progress.pop(e.rel, None)
            # else: leave the locally-modified stale file in place, and keep
            # its manifest entry so subsequent runs keep reporting it.

    _prune_empty_dirs(pack, target, [e.rel for e in entries if e.recorded_hash is not None])
    return backup_used


def _prune_empty_dirs(pack: Pack, target: Path, previous_rels: Iterable[str] = ()) -> None:
    """Remove empty folders under managed_paths and under the top-level folders of
    `previous_rels` (manifest entries), so a folder the pack no longer ships goes too."""
    names = list(pack.managed_paths)
    for rel in previous_rels:
        parts = PurePosixPath(rel).parts
        # A bad manifest entry (absolute, "..") must never send rmdir outside target.
        if len(parts) < 2 or parts[0] in ("/", "..") or parts[0] in names:
            continue
        top = target / parts[0]
        if not top.is_symlink() and target.resolve() in top.resolve().parents:
            names.append(parts[0])
    for name in names:
        base = target / name
        if not base.is_dir():
            continue
        subdirs = sorted(
            (p for p in base.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        )
        for d in subdirs:
            try:
                next(d.iterdir())
            except StopIteration:
                d.rmdir()
            except FileNotFoundError:
                pass
        try:
            next(base.iterdir())
        except StopIteration:
            base.rmdir()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# settings.json merge
# ---------------------------------------------------------------------------

_PER_KEY_UNION_KEYS = ("env", "enabledPlugins", "extraKnownMarketplaces")
# PreToolUse / PostToolUse are "forced": the fragment's groups always win and
# propagate to every machine. But only hooks OWNED by this pack are swapped
# out of the live array; hooks added by other tools (e.g. Orca) are kept
# (ADR-031, which narrows the whole-array replacement of ADR-009).
# A hook is owned when its command runs a file this pack ships now or shipped
# in the previous manifest (so renamed/removed hooks are still cleaned up).
# The file may be named as <target>/<rel>, or, for project packs, as
# ${CLAUDE_PROJECT_DIR}/.claude/<rel> or any absolute .../.claude/<rel> (a
# settings.json committed from another clone, worktree or machine).
_FORCE_HOOK_EVENTS = ("PreToolUse", "PostToolUse")


def _is_project_spelling(token: str, owned_rels: Iterable[str]) -> bool:
    """True if `token` (after shlex, so quoting is gone) names a pack file through
    the project dir variable or through some `.claude` folder's absolute path. The
    user's own ~/.claude is never claimed (a pack installed there matches by
    exact path instead)."""
    for rel in owned_rels:
        suffix = f"/.claude/{rel}"
        if token in ("${CLAUDE_PROJECT_DIR}" + suffix, "$CLAUDE_PROJECT_DIR" + suffix):
            return True
        path = os.path.expanduser(token)
        if os.path.isabs(path) and path.endswith(suffix):
            return not path.startswith(os.path.expanduser("~/.claude/"))
    return False


def _hook_is_owned(hook: object, owned_paths: Iterable[str], owned_rels: Iterable[str] = ()) -> bool:
    """True if `hook` is a command hook with a shell token equal to an owned
    path, or matching `_is_project_spelling` for `owned_rels`. Whole tokens only
    (no substring match). Unparseable or non-command hooks are not owned, so they
    are kept."""
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    if not isinstance(command, str):
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    owned = owned_paths if isinstance(owned_paths, (set, frozenset)) else set(owned_paths)
    return any(os.path.expanduser(t) in owned or _is_project_spelling(t, owned_rels) for t in tokens)


def _strip_owned_hooks(
    hooks: dict, events: Iterable[str], owned_paths: Iterable[str], owned_rels: Iterable[str]
) -> List[str]:
    """Remove owned hooks from `hooks[event]` (mutates `hooks`, never its lists).
    A group or event goes only when this removal emptied it; one that was already
    empty stays. Returns "event: command" for each removed hook."""
    removed: List[str] = []
    for event in events:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups: list = []
        before = len(removed)
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = []
                for hook in group["hooks"]:
                    if _hook_is_owned(hook, owned_paths, owned_rels):
                        removed.append(f"{event}: {hook['command']}")
                    else:
                        kept.append(hook)
                if not kept and group["hooks"]:
                    continue
                group = {**group, "hooks": kept}
            kept_groups.append(group)
        if len(removed) == before:
            continue
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    return removed


def _print_removed_hooks(removed: List[str]) -> None:
    if removed:
        print(f"settings.json hook entries to remove ({len(removed)}):")
        for line in removed:
            print(f"  - {line}")


def _merge_force_event(
    live_groups: object, frag_groups: list, owned_paths: Iterable[str], owned_rels: Iterable[str] = ()
) -> list:
    """Fragment groups first, then the live groups with owned hooks removed
    (groups left empty are dropped; groups equal to a fragment group are
    dropped as duplicates)."""
    remaining: list = []
    for group in live_groups if isinstance(live_groups, list) else []:
        if isinstance(group, dict) and isinstance(group.get("hooks"), list):
            kept = [h for h in group["hooks"] if not _hook_is_owned(h, owned_paths, owned_rels)]
            if not kept:
                continue
            group = {**group, "hooks": kept}
        if group in frag_groups:
            continue
        remaining.append(group)
    return list(frag_groups) + remaining


def _merge_settings_dict(
    live: dict,
    fragment: dict,
    owned_paths: Iterable[str] = frozenset(),
    retired_allow: Iterable[str] = (),
    retired_deny: Iterable[str] = (),
    retired_plugins: Iterable[str] = (),
    owned_rels: Iterable[str] = (),
    removed_hooks: Optional[List[str]] = None,
) -> dict:
    """Merge `fragment` into `live`. Live keys are never deleted, apart from the
    retired entries. For the forced hook events, only hooks owned by this pack (see `_hook_is_owned`)
    are replaced; foreign hooks survive (ADR-031). For a forced event the
    fragment no longer has, owned hooks are only removed, and reported through
    `removed_hooks`."""
    result: dict = {}
    keys = list(dict.fromkeys(list(live.keys()) + list(fragment.keys())))

    for key in keys:
        if key in _PER_KEY_UNION_KEYS:
            live_v = live.get(key) or {}
            frag_v = fragment.get(key) or {}
            result[key] = {**live_v, **frag_v}
            if key == "enabledPlugins":
                for name in retired_plugins:
                    if name not in frag_v and result[key].get(name) is True:
                        del result[key][name]

        elif key == "permissions":
            live_perm = live.get("permissions") or {}
            frag_perm = fragment.get("permissions") or {}
            merged_perm: dict = {}
            perm_keys = list(dict.fromkeys(list(live_perm.keys()) + list(frag_perm.keys())))
            for pk in perm_keys:
                if pk in ("allow", "deny", "ask"):
                    live_list = list(live_perm.get(pk) or [])
                    frag_list = list(frag_perm.get(pk) or [])
                    retired = set({"allow": retired_allow, "deny": retired_deny}.get(pk, ()))
                    merged_list = [i for i in live_list if i not in retired or i in frag_list]
                    for item in frag_list:
                        if item not in merged_list:
                            merged_list.append(item)
                    merged_perm[pk] = merged_list
                else:
                    # defaultMode and any other permissions key are a personal
                    # setting: live always wins, fragment only fills when absent.
                    merged_perm[pk] = live_perm[pk] if pk in live_perm else frag_perm.get(pk)
            result["permissions"] = merged_perm

        elif key == "hooks":
            live_hooks = live.get("hooks") or {}
            frag_hooks = fragment.get("hooks") or {}
            merged_hooks = dict(live_hooks)
            for event in _FORCE_HOOK_EVENTS:
                if event in frag_hooks:
                    merged_hooks[event] = _merge_force_event(
                        live_hooks.get(event), frag_hooks[event], owned_paths, owned_rels
                    )
            for event, value in frag_hooks.items():
                if event not in _FORCE_HOOK_EVENTS and event not in merged_hooks:
                    merged_hooks[event] = value
            stripped = _strip_owned_hooks(
                merged_hooks, [e for e in _FORCE_HOOK_EVENTS if e not in frag_hooks], owned_paths, owned_rels
            )
            if removed_hooks is not None:
                removed_hooks.extend(stripped)
            if not frag_hooks and not stripped:
                result["hooks"] = live["hooks"]  # the user's, exactly as it was
            elif merged_hooks or not stripped:
                result["hooks"] = merged_hooks

        else:
            result[key] = live[key] if key in live else fragment.get(key)

    return result


def _read_settings(target: Path) -> dict:
    """The live settings.json ({} if absent). Raises SettingsError unless it can be
    merged and written back without losing anything."""
    path = target / "settings.json"
    try:
        path_within_target(target, path)
    except BoundaryViolation as exc:
        raise SettingsError(f"settings.json: {exc}") from None
    if not path.exists():
        return {}
    try:
        live = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: bad JSON, a BOM, comments, bad encoding
        raise SettingsError(f"{path} is not valid JSON or cannot be read ({exc})") from None
    if not os.access(path, os.W_OK):
        raise SettingsError(f"{path} is not writable")

    def need(value: object, kind: type, name: str) -> None:
        if value is not None and not isinstance(value, kind):
            raise SettingsError(f"{path}: {name} must be a JSON {'object' if kind is dict else 'array'}")

    if not isinstance(live, dict):
        raise SettingsError(f"{path}: the top level must be a JSON object")
    for key in (*_PER_KEY_UNION_KEYS, "permissions", "hooks"):
        need(live.get(key), dict, key)
    for key in ("allow", "deny", "ask"):
        rules = (live.get("permissions") or {}).get(key)
        need(rules, list, f"permissions.{key}")
        if not all(isinstance(r, str) for r in rules or []):
            raise SettingsError(f"{path}: permissions.{key} must hold strings only")
    for event in _FORCE_HOOK_EVENTS:
        need((live.get("hooks") or {}).get(event), list, f"hooks.{event}")
    return live


def _preflight(target: Path, rels: Iterable[str], settings: bool) -> Optional[str]:
    """Why nothing must be written, or None. `rels` are the paths to write or delete."""
    for rel in rels:
        try:
            path_within_target(target, target / rel)
        except BoundaryViolation as exc:
            return f"{rel}: {exc}"
    if settings:
        try:
            _read_settings(target)
        except SettingsError as exc:
            return str(exc)
    return None


def _abort(problem: str) -> int:
    sys.stdout.flush()
    print(f"\nABORT: {problem}\nNothing was written. Fix it and run again.", file=sys.stderr)
    return EXIT_CONFLICT


def _warn_leftover_hooks(settings: dict, missing_rels: Iterable[str]) -> None:
    """Warn about commands we do not own (so do not remove) that still name a
    retired hook script which is not there. The user's ~/.claude is not ours."""
    home = os.path.expanduser("~")
    for event in _FORCE_HOOK_EVENTS:
        for group in (settings.get("hooks") or {}).get(event) or []:
            hooks = group.get("hooks") if isinstance(group, dict) else None
            for hook in hooks if isinstance(hooks, list) else []:
                command = hook.get("command") if isinstance(hook, dict) else None
                if not isinstance(command, str):
                    continue
                text = command
                for spelling in ("~", "$HOME", "${HOME}", '"$HOME"', '"${HOME}"', home):
                    text = text.replace(f"{spelling}/.claude/", " ")
                for rel in missing_rels:
                    if re.search(rf"(?<![\w.-])\.claude/{re.escape(rel)}(?![\w.-])", text):
                        print(f"warning: {event} hook will block tool calls (.claude/{rel} does not exist); "
                              f"remove it by hand: {command}", file=sys.stderr)
                        break


def _load_fragment(fragment_path: Path, target: Path) -> dict:
    text = fragment_path.read_text(encoding="utf-8")
    text = text.replace("__TARGET__", str(target))
    return json.loads(text)


def merge_settings(
    fragment_path: Path,
    target: Path,
    backup_dir: Path,
    owned_paths: Iterable[str] = frozenset(),
    retired_allow: Iterable[str] = (),
    retired_deny: Iterable[str] = (),
    retired_plugins: Iterable[str] = (),
    owned_rels: Iterable[str] = (),
    removed_hooks: Optional[List[str]] = None,
    on_merged: Optional[Callable[[dict], None]] = None,
) -> bool:
    """Merge fragment_path into <target>/settings.json. Returns whether a
    backup of the previous settings.json was written.

    Raises SettingsError, touching nothing, if settings.json cannot be merged
    (callers preflight this so no file has been replaced or removed by then)."""
    fragment = _load_fragment(fragment_path, target)
    live = _read_settings(target)

    settings_path = path_within_target(target, target / "settings.json")
    backed_up = False
    if settings_path.exists():
        dest = path_within_target(target, backup_dir / "settings.json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(settings_path, dest)
        backed_up = True

    removed = [] if removed_hooks is None else removed_hooks
    merged = _merge_settings_dict(
        live, fragment, owned_paths=owned_paths, retired_allow=retired_allow, retired_deny=retired_deny,
        retired_plugins=retired_plugins, owned_rels=owned_rels, removed_hooks=removed,
    )
    _print_removed_hooks(removed)
    if on_merged:
        on_merged(merged)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return backed_up


def _print_settings_dry_run(
    fragment_path: Path, target: Path, owned_paths: Iterable[str] = frozenset(),
    retired_allow: Iterable[str] = (),
    retired_deny: Iterable[str] = (),
    retired_plugins: Iterable[str] = (),
    owned_rels: Iterable[str] = (),
    removed_hooks: Optional[List[str]] = None,
    on_merged: Optional[Callable[[dict], None]] = None,
) -> None:
    fragment = _load_fragment(fragment_path, target)
    live = _read_settings(target)
    removed = [] if removed_hooks is None else removed_hooks
    merged = _merge_settings_dict(
        live, fragment, owned_paths=owned_paths, retired_allow=retired_allow, retired_deny=retired_deny,
        retired_plugins=retired_plugins, owned_rels=owned_rels, removed_hooks=removed,
    )
    _print_removed_hooks(removed)
    if on_merged:
        on_merged(merged)
    print("=== settings.json merge (dry-run, nothing written) ===")
    print(json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True))

    def _dump(obj: dict) -> List[str]:
        return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True).splitlines()

    print("\n=== settings.json diff (live -> merged) ===")
    diff = list(
        difflib.unified_diff(
            _dump(live),
            _dump(merged),
            fromfile="settings.json (live)",
            tofile="settings.json (merged)",
            lineterm="",
        )
    )
    if diff:
        print("\n".join(diff))
    else:
        print("(no changes)")


# ---------------------------------------------------------------------------
# Cross-domain refusal
# ---------------------------------------------------------------------------


def _cross_domain_conflict(pack: Pack, target: Path) -> Optional[str]:
    for name in pack.other_domain_manifests:
        if (target / name).exists():
            return name
    return None


# ---------------------------------------------------------------------------
# git hooks (per repository, never global)
# ---------------------------------------------------------------------------

# `Pack.git_hooks_source` is copied (byte for byte, mode 0755) as these four hooks into <git common dir>/hooks.
# Ours = 2nd line starts with "# <pack.name>:guard" (+ sha256 for freshness). Anything else at those paths, or a
# set core.hooksPath, is a conflict: never overwritten (not even with --force). git-hooks/ is NOT in managed_paths.
GIT_HOOK_NAMES = ("pre-commit", "pre-merge-commit", "prepare-commit-msg", "pre-push")
FOREIGN = "FOREIGN"


_GIT_REPO_ENV = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")  # would re-point `git -C`


def _git(cwd: Path, *args: str) -> Optional[str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_REPO_ENV}
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10, check=False,
                           env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def path_within_git_hooks(hooks_dir: Path, name: str) -> Path:
    """Boundary guard for the git-hook step: exactly the four managed names, directly inside hooks_dir."""
    if name not in GIT_HOOK_NAMES:
        raise BoundaryViolation(f"refusing to touch git hook {name!r}: only {', '.join(GIT_HOOK_NAMES)} are managed")
    return hooks_dir / name


def _locate_git_hooks(target: Path):
    """(<git common dir>/hooks, core.hooksPath or None); hooks dir is None outside a git repository."""
    # The repo is the PROJECT's: probe from the parent of the .claude target (a repo nested AT .claude must not
    # receive the hooks), from its nearest existing ancestor (a --dry-run target may not exist yet).
    probe = target.parent if target.name == ".claude" else target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    common = _git(probe, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common or not os.path.isabs(common):
        return None, None
    return Path(common) / "hooks", _git(probe, "config", "--get", "core.hooksPath") or None


def _git_hook_state(src: Path, dest: Path, marker: bytes) -> str:
    try:
        if dest.is_symlink() or dest.parent.is_symlink() or (dest.exists() and not dest.is_file()):
            return FOREIGN
        if not dest.exists():
            return NEW
        lines = dest.read_bytes()[:512].split(b"\n")
        if len(lines) < 2 or not lines[1].startswith(marker):
            return FOREIGN
        same = sha256_file(dest) == sha256_file(src) and os.access(dest, os.X_OK)
        return UNCHANGED if same else UPDATE
    except OSError:
        return FOREIGN


def _git_hook_states(pack: Pack, hooks_dir: Path):
    """[(name, dest, state)]: NEW (absent) | UNCHANGED | UPDATE (ours, content or mode differs) | FOREIGN."""
    src, marker = pack.repo_root / pack.git_hooks_source, f"# {pack.name}:guard".encode()
    dests = [(n, path_within_git_hooks(hooks_dir, n)) for n in GIT_HOOK_NAMES]
    return [(n, d, _git_hook_state(src, d, marker)) for n, d in dests]


def _git_hooks_step(pack: Pack, target: Path, enabled: bool, dry_run: bool) -> int:
    """install/update step. EXIT_OK, or EXIT_CONFLICT after a summary on stderr."""
    if not (enabled and pack.git_hooks_source):
        return EXIT_OK
    hooks_dir, hooks_path = _locate_git_hooks(target)
    print(f"\n=== {pack.name}: git hooks{' (dry-run, nothing written)' if dry_run else ''} ===")
    conflicts: List[str] = []
    if hooks_dir is None:
        print(f"info: {target} is not inside a git repository; git hooks skipped")
    elif hooks_path:
        print(f"[SKIPPED] core.hooksPath={hooks_path}")
        conflicts.append(f"core.hooksPath is set ({hooks_path}), so git does not read {hooks_dir}. Nothing was "
                         "installed: the git-native guard is NOT active in this repository.")
    else:
        for name, dest, state in _git_hook_states(pack, hooks_dir):
            print(f"[{state}] {dest}")
            if state == FOREIGN:
                conflicts.append(f"{dest} exists and is not ours (no '# {pack.name}:guard' marker, or a symlink). "
                                 f"Left untouched, even with --force: the guard is NOT active for {name}.")
            elif state in (NEW, UPDATE) and not dry_run:
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(pack.repo_root / pack.git_hooks_source, dest)
                    os.chmod(dest, 0o755)
                except OSError as exc:
                    conflicts.append(f"{dest} could not be written ({exc}): the guard is NOT active for {name}.")
    if not conflicts:
        return EXIT_OK
    sys.stdout.flush()  # keep the summary last when stdout and stderr share a pipe
    print(f"\nCONFLICT: {len(conflicts)} git hook problem(s). Everything else was applied. "
          f"Exit code {EXIT_CONFLICT}.", file=sys.stderr)
    for c in conflicts:
        print(f"  - {c}", file=sys.stderr)
    return EXIT_CONFLICT


def _git_hooks_uninstall(pack: Pack, target: Path, dry_run: bool) -> None:
    """Remove only hooks that carry our marker; anything else stays. Works even if core.hooksPath is set."""
    hooks_dir, _ = _locate_git_hooks(target)
    for _, dest, state in _git_hook_states(pack, hooks_dir) if hooks_dir else []:
        if state in (UNCHANGED, UPDATE):
            print(f"[REMOVE] git hook {dest}")
            if not dry_run:
                dest.unlink()
        elif state == FOREIGN:
            print(f"note: left in place (not ours): {dest}")


def _git_hooks_verify(pack: Pack, target: Path) -> bool:
    """Print git hook status; True = a hook is missing/modified/foreign. Skipped cases are info, not failure."""
    hooks_dir, hooks_path = _locate_git_hooks(target)
    if hooks_dir is None:
        print("info: git hooks not checked (not inside a git repository)")
        return False
    if hooks_path:  # not a verify failure (legitimately skipped), but say loudly that nothing is guarding
        print(f"WARNING: core.hooksPath={hooks_path} is set, so git does not read {hooks_dir}: "
              "the git-native guard is NOT active in this repository (git hooks not checked)")
        return False
    states = {n: s for n, _, s in _git_hook_states(pack, hooks_dir)}
    print(f"git hooks ({hooks_dir}):")
    print(f"OK: {sum(s == UNCHANGED for s in states.values())}")
    for state, label in ((UPDATE, "MODIFIED"), (NEW, "MISSING"), (FOREIGN, "FOREIGN")):
        names = [n for n, s in states.items() if s == state]
        if names:
            print(f"{label}: {len(names)}")
            for n in names:
                print(f"  - {n}")
    return any(s != UNCHANGED for s in states.values())


# ---------------------------------------------------------------------------
# install / update
# ---------------------------------------------------------------------------


def install_or_update(pack: Pack, target: Path, force: bool, dry_run: bool, git_hooks: bool = True) -> int:
    if pack.other_domain_manifests and target.exists():
        conflict = _cross_domain_conflict(pack, target)
        if conflict:
            print(
                f"refused: {target} is managed by another domain pack "
                f"(found {conflict}); {pack.name} will not install here.",
                file=sys.stderr,
            )
            return EXIT_USAGE_ERROR

    managed = discover_managed_files(pack)
    installed = load_manifest(target, pack)
    entries = compute_plan(pack, target, managed, installed)
    # Hooks pointing at these paths are this pack's (ADR-031): what ships now
    # plus what the previous manifest recorded, plus retired hooks. Same `target` as __TARGET__.
    rels = frozenset(managed) | frozenset((installed or {}).get("files", {})) | frozenset(pack.retired_hooks)
    owned_paths = frozenset(str(target / rel) for rel in rels)
    owned_rels = rels if pack.kind == "project" else frozenset()
    _print_plan(pack, target, entries)
    removed_hooks: List[str] = []

    def _note_kept_hooks() -> None:
        for e in entries:
            if e.action == STALE_LOCAL_MODIFIED and not force and any(e.rel in line for line in removed_hooks):
                print(f"note: {e.rel} is modified and stays on disk; settings.json no longer runs it.")

    def _warn(merged: dict) -> None:
        gone = {e.rel for e in entries
                if e.action == REMOVE_STALE or (force and e.action == STALE_LOCAL_MODIFIED)}
        _warn_leftover_hooks(merged, [r for r in pack.retired_hooks if r in gone or not (target / r).exists()])

    blocking = [e for e in entries if e.action in _BLOCKING_ACTIONS]
    if blocking and not force:
        print(
            f"\nABORT: {len(blocking)} conflicting file(s) (COLLISION/LOCAL_MODIFIED). "
            "Nothing was written. Re-run with --force to back up and overwrite.",
            file=sys.stderr,
        )
        return EXIT_CONFLICT

    fragment_path = pack.repo_root / pack.settings_fragment if pack.settings_fragment else None
    if fragment_path and not fragment_path.exists():
        fragment_path = None
    changing = (NEW, UPDATE, REMOVE_STALE) + ((*_BLOCKING_ACTIONS, STALE_LOCAL_MODIFIED) if force else ())
    rels_to_write = [pack.manifest_name, pack.backup_root_name]
    for e in entries:
        if e.action in changing:
            # a symlink being force-replaced is unlinked, not followed: only its folder matters
            link = e.action in _BLOCKING_ACTIONS and (target / e.rel).is_symlink()
            rels_to_write.append(os.path.dirname(e.rel) if link else e.rel)
    problem = _preflight(target, rels_to_write, settings=fragment_path is not None)
    if problem:
        return _abort(problem)

    if dry_run:
        if fragment_path:
            _print_settings_dry_run(
                fragment_path, target, owned_paths, pack.retired_allow, pack.retired_deny,
                pack.retired_plugins, owned_rels, removed_hooks, _warn,
            )
            _note_kept_hooks()
        code = _git_hooks_step(pack, target, git_hooks, dry_run=True)
        print("\n(dry-run: nothing written)")
        return code

    ts = _timestamp()
    backup_dir = target / pack.backup_root_name / ts

    # Seeded with whatever was already installed, then mutated in place by
    # apply_plan as each file actually lands on disk -- so if apply/merge
    # raises mid-way, `progress` still holds an accurate account of what
    # really reached disk (see the except Exception branch below).
    progress: Dict[str, str] = dict((installed or {}).get("files", {}))
    backup_used = False

    try:
        # Order matters: additions, then settings.json, then replacements and removals. A failure
        # at any point leaves every wired hook with its script, and a re-run finishes the job.
        additions = [e for e in entries if e.action == NEW]
        apply_plan(pack, target, additions, managed, force, backup_dir, progress)
        if fragment_path:
            backup_used = merge_settings(
                fragment_path, target, backup_dir, owned_paths, pack.retired_allow, pack.retired_deny,
                pack.retired_plugins, owned_rels, removed_hooks, _warn,
            )
            _note_kept_hooks()
        others = [e for e in entries if e.action != NEW]
        backup_used = apply_plan(pack, target, others, managed, force, backup_dir, progress) or backup_used
    except BoundaryViolation as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE_ERROR
    except Exception as exc:
        # Crash-consistency: some files may already be on disk even though
        # the overall apply failed. Persist the manifest we actually reached
        # so a re-run classifies those files as UNCHANGED, not LOCAL_MODIFIED.
        manifest = {
            "pack": pack.name,
            "revision": _git_revision(pack.repo_root),
            "installed_at": datetime.now().isoformat(),
            "backup": _manifest_backup(target, backup_dir) if backup_used else None,
            "files": progress,
        }
        write_manifest(target, pack, manifest)
        print(
            f"error: install/update failed mid-way ({exc}); manifest updated to "
            f"reflect the {len(progress)} file(s) actually written to disk. "
            "Re-run to resume.",
            file=sys.stderr,
        )
        return EXIT_APPLY_ERROR

    manifest = {
        "pack": pack.name,
        "revision": _git_revision(pack.repo_root),
        "installed_at": datetime.now().isoformat(),
        "backup": _manifest_backup(target, backup_dir) if backup_used else None,
        "files": progress,
    }
    write_manifest(target, pack, manifest)

    print(f"\n{pack.name}: install/update complete -> {target}")
    return _git_hooks_step(pack, target, git_hooks, dry_run=False)


# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------


def _remove_hook_entries(
    pack: Pack, target: Path, gone_rels: Iterable[str], backup_dir: Path, dry_run: bool
) -> None:
    """Drop the settings.json hooks that run one of `gone_rels`, and any group or
    event this empties. Writes (after a backup) only if something was owned."""
    settings_path = target / "settings.json"
    if not settings_path.exists():
        return
    settings = _read_settings(target)
    hooks = settings.get("hooks")
    if not hooks:
        return

    gone_rels = frozenset(gone_rels)
    owned_paths = frozenset(str(target / rel) for rel in gone_rels)
    owned_rels = gone_rels if pack.kind == "project" else frozenset()
    removed = _strip_owned_hooks(hooks, _FORCE_HOOK_EVENTS, owned_paths, owned_rels)
    if not removed:
        return

    _print_removed_hooks(removed)
    if dry_run:
        return
    if not hooks:
        del settings["hooks"]
    dest = path_within_target(target, backup_dir / "settings.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(settings_path, dest)
    settings_path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def uninstall(pack: Pack, target: Path, force: bool, dry_run: bool) -> int:
    installed = load_manifest(target, pack)
    if installed is None:
        print(f"{pack.name}: no manifest found at {target} (not installed)")
        return EXIT_OK

    files = installed.get("files", {})

    # Pre-validate every manifest rel BEFORE touching disk: a manifest entry
    # that escapes the target (e.g. hand-edited/corrupted to contain "../evil"
    # or an absolute path) must never be followed. Filtering here -- rather
    # than discovering the violation mid-delete-loop -- means a bad entry can
    # never leave the loop having half-deleted things.
    safe_files: Dict[str, str] = {}
    for rel, recorded in files.items():
        try:
            path_within_target(target, target / rel)
        except BoundaryViolation:
            print(
                f"warning: manifest entry {rel!r} escapes the target directory; "
                "skipping (not deleted).",
                file=sys.stderr,
            )
            continue
        safe_files[rel] = recorded

    entries: List[PlanEntry] = []
    for rel, recorded in safe_files.items():
        tgt_path = target / rel
        if not tgt_path.exists():
            entries.append(PlanEntry(rel, "SKIP_MISSING", None, recorded))
        else:
            h = sha256_file(tgt_path)
            if h == recorded:
                entries.append(PlanEntry(rel, "REMOVE", None, recorded))
            else:
                entries.append(PlanEntry(rel, "LOCAL_MODIFIED", None, recorded))

    print(f"=== {pack.name}: uninstall plan for {target} ===")
    for action in ("REMOVE", "LOCAL_MODIFIED", "SKIP_MISSING"):
        rels = [e.rel for e in entries if e.action == action]
        if rels:
            print(f"[{action}] ({len(rels)})")
            for rel in rels:
                print(f"  - {rel}")

    ts = _timestamp()
    backup_dir = target / pack.backup_root_name / ts
    left_modified: List[str] = []

    deleting = [e.rel for e in entries if e.action == "REMOVE" or (force and e.action == "LOCAL_MODIFIED")]
    problem = _preflight(target, [pack.backup_root_name, *deleting], settings=True)
    if problem:
        return _abort(problem)

    # Before any unlink, so an interrupted run never leaves entries for missing files.
    kept = {e.rel for e in entries if e.action == "LOCAL_MODIFIED" and not force}
    gone = ({e.rel for e in entries} | set(pack.retired_hooks)) - kept
    _remove_hook_entries(pack, target, gone, backup_dir, dry_run)

    if dry_run:
        print("\n(dry-run: nothing written)")
        return EXIT_OK

    for e in entries:
        tgt_path = target / e.rel
        if e.action == "REMOVE" or (e.action == "LOCAL_MODIFIED" and force):
            path_within_target(target, tgt_path)
            dest = path_within_target(target, backup_dir / e.rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tgt_path, dest)
            tgt_path.unlink()
        elif e.action == "LOCAL_MODIFIED":
            left_modified.append(e.rel)
        # SKIP_MISSING: nothing to do.

    _prune_empty_dirs(pack, target, safe_files)

    manifest_path = target / pack.manifest_name
    if manifest_path.exists():
        manifest_path.unlink()

    if left_modified:
        print(
            "note: left in place (locally modified, use --force to remove): "
            + ", ".join(left_modified)
        )
    print(
        "note: in settings.json only this pack's hook entries for removed files are taken out; "
        "permissions, plugins, env and your own hooks are left as they are."
    )
    print(f"{pack.name}: uninstall complete -> {target}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# verify (read-only)
# ---------------------------------------------------------------------------


def verify(pack: Pack, target: Path, git_hooks: bool = True) -> int:
    installed = load_manifest(target, pack)
    if installed is None:
        print(f"{pack.name}: not installed at {target}")
        return EXIT_OK

    files = installed.get("files", {})
    missing: List[str] = []
    modified: List[str] = []
    ok: List[str] = []
    for rel, recorded in sorted(files.items()):
        tgt_path = target / rel
        if not tgt_path.exists():
            missing.append(rel)
        elif sha256_file(tgt_path) != recorded:
            modified.append(rel)
        else:
            ok.append(rel)

    unknown: List[str] = []
    for name in pack.managed_paths:
        base = target / name
        if base.is_file():
            if name not in files:
                unknown.append(name)
        elif base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(target).as_posix()
                    if rel not in files:
                        unknown.append(rel)

    print(f"=== {pack.name}: verify {target} ===")
    print(f"OK: {len(ok)}")
    if modified:
        print(f"MODIFIED: {len(modified)}")
        for rel in modified:
            print(f"  - {rel}")
    if missing:
        print(f"MISSING: {len(missing)}")
        for rel in missing:
            print(f"  - {rel}")
    if unknown:
        print(f"UNKNOWN: {len(unknown)}")
        for rel in unknown:
            print(f"  - {rel}")

    git_bad = _git_hooks_verify(pack, target) if git_hooks and pack.git_hooks_source else False
    return EXIT_OK if not (missing or modified or unknown or git_bad) else 1


# ---------------------------------------------------------------------------
# Target resolution + CLI entry point
# ---------------------------------------------------------------------------


def resolve_target(pack: Pack, project: Optional[str], target_arg: Optional[str]) -> Path:
    if pack.kind == "global":
        if project:
            raise UsageError("core は ~/.claude 専用 (--project は指定できません)")
        target = Path(target_arg) if target_arg else (Path.home() / ".claude")
    else:  # "project"
        if not project and not target_arg:
            raise UsageError("--project /abs/path が必須")
        if project:
            if not Path(project).is_absolute():
                raise UsageError("--project は絶対パスが必須")
            target = Path(project) / ".claude"
        else:
            target = Path(target_arg)  # type: ignore[arg-type]
        if target_arg:
            target = Path(target_arg)
    return target.resolve()


def main(pack: Pack, argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"install-{pack.name}")
    parser.add_argument(
        "action",
        nargs="?",
        default="install",
        choices=["install", "update", "uninstall", "verify"],
    )
    parser.add_argument("--project", default=None)
    parser.add_argument("--target", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-git-hooks", action="store_true", help="do not touch the per-repository git hooks")

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        return code if code != 0 else EXIT_OK

    try:
        target = resolve_target(pack, args.project, args.target)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE_ERROR

    git_hooks = not args.no_git_hooks
    if args.action in ("install", "update"):
        return install_or_update(pack, target, force=args.force, dry_run=args.dry_run, git_hooks=git_hooks)
    if args.action == "uninstall":
        code = uninstall(pack, target, force=args.force, dry_run=args.dry_run)
        if code == EXIT_OK and git_hooks and pack.git_hooks_source:
            _git_hooks_uninstall(pack, target, args.dry_run)
        return code
    if args.action == "verify":
        return verify(pack, target, git_hooks=git_hooks)

    print(f"error: unknown action {args.action!r}", file=sys.stderr)
    return EXIT_USAGE_ERROR
