#!/usr/bin/env python3
"""Copy-based installer for the claude-engineering foundation.

Installs the engineering development workflow into ONE explicitly named project's
.claude directory. Requires --project /abs/path. Refuses a project already managed
by claude-work-agent. Never targets ~/.claude. See installer.py for the engine.

install/update also put the git-native guard (git-hooks/guard.sh) into that project's
repository hooks, per repository, never globally; --no-git-hooks skips that step.
Exit code 3 = conflict (see git-hooks/README.md).
"""
from pathlib import Path
import sys
from installer import Pack, main

PACK = Pack(
    name="claude-engineering",
    kind="project",
    repo_root=Path(__file__).resolve().parent,
    # Folders a past release shipped are still cleaned up through the manifest (see installer.py).
    managed_paths=["rules", "agents", "skills", "templates"],
    # No Claude hooks ship: branch protection is git's own guard (below) plus two deny rules. These are the
    # hooks earlier releases shipped; `update` takes their entries out of settings.json.
    retired_hooks=[
        "hooks/commit-msg-convention.py",
        "hooks/git-destructive-blocker.py",
        "hooks/pr-base-checker.py",
        "hooks/protected-branch-edit-guard.py",
    ],
    settings_fragment="settings-fragment.json",
    other_domain_manifests=[".claude-work-agent.manifest.json"],
    # allow rules shipped earlier and now withdrawn. `update` removes exactly these from a project's
    # settings.json. curl: any wildcard curl allow is unsafe; curl goes through the normal prompt / classifier.
    retired_allow=[
        # blanket grants of the first release
        "Bash(git *)",
        "Bash(gh *)",
        "Bash(claude *)",
        "Bash(curl *)",
        "Bash(curl -sS --max-time * -o /tmp/* -w *)",
        "Bash(curl -sS --max-time * -o * -w *)",
        "Bash(curl -sS --head --max-time * -o /dev/null -w *)",
        # Withdrawn because their destructive forms (branch -D, checkout --, restore, worktree remove
        # --force, push --force / --delete) ran without a prompt.
        "Bash(git branch *)",
        "Bash(git checkout *)",
        "Bash(git switch *)",
        "Bash(git restore *)",
        "Bash(git worktree *)",
        "Bash(git push origin *)",
        "Bash(git push -u origin *)",
    ],
    # Plugins shipped earlier and now withdrawn: github (merging through MCP would skip the
    # `gh pr merge` ask) and pr-review-toolkit (same job as /code-review).
    retired_plugins=[
        "github@claude-plugins-official",
        "pr-review-toolkit@claude-plugins-official",
    ],
    # curl deny rules shipped earlier and now withdrawn (git's own hooks protect branches; the Claude-side
    # hook only blocks disabling them, so a blanket curl ban is out of policy). `update` removes exactly
    # these from a project's settings.json. The unbalanced `Bash(curl *$(*)` was released in 271d117.
    retired_deny=[
        "Bash(curl * -d*)",
        "Bash(curl * --data*)",
        "Bash(curl * --json*)",
        "Bash(curl * -F*)",
        "Bash(curl * --form*)",
        "Bash(curl * -T*)",
        "Bash(curl * --upload-file*)",
        "Bash(curl * -X*)",
        "Bash(curl * --request*)",
        "Bash(curl * -K*)",
        "Bash(curl * --config*)",
        "Bash(curl *@*)",
        "Bash(curl *$(*)",
        "Bash(curl *$(*)*)",
        "Bash(curl *`*)",
        "Bash(curl *..*)",
    ],
    git_hooks_source="git-hooks/guard.sh",  # NOT in managed_paths: copied into .git/hooks, never into .claude
)

_ACTIONS = ("install", "update", "uninstall", "verify")
_ALIAS = "claude-eng"


def _require_action(argv):
    """Require an explicit action verb (npm/git style).

    The shared engine (installer.py) defaults a missing action to "install"; this
    wrapper is stricter so a bare invocation prints usage instead of silently
    installing. Order-independent: the verb may appear before or after flags.
    """
    if any(a in _ACTIONS for a in argv):
        return
    print(
        f"usage: {_ALIAS} <{'|'.join(_ACTIONS)}> [--dry-run] [--force] [--no-git-hooks] [--project /abs/path]\n"
        f"no action given -- cd into your target project, then e.g. `{_ALIAS} install`.",
        file=sys.stderr,
    )
    sys.exit(2)


def _argv_with_cwd_default(argv):
    """Default the install target to the current directory.

    The shared engine (installer.py) requires an explicit absolute --project for
    project-kind packs. To let the user just `cd` into a target project and run the
    installer with no path, inject `--project <cwd>` when neither --project nor
    --target was given. Explicit flags always win and bypass the self-install guard.
    """
    gives_target = any(
        a in ("--project", "--target")
        or a.startswith("--project=")
        or a.startswith("--target=")
        for a in argv
    )
    if gives_target:
        return argv
    cwd = Path.cwd().resolve()
    repo_root = PACK.repo_root
    if cwd == repo_root or repo_root in cwd.parents:
        print(
            f"error: refusing to install into the foundation repo itself ({cwd}).\n"
            f"cd into your target project first, or pass --project /abs/path.",
            file=sys.stderr,
        )
        sys.exit(1)
    print(f"note: no --project given; installing into current directory: {cwd}")
    return [*argv, "--project", str(cwd)]


if __name__ == "__main__":
    _require_action(sys.argv[1:])
    sys.exit(main(PACK, _argv_with_cwd_default(sys.argv[1:])))
