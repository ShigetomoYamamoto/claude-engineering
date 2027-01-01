#!/usr/bin/env python3
"""stdlib-only unittest suite for installer.py.

Every test builds a synthetic source repo and a synthetic target, both under
tempfile.TemporaryDirectory() -- never touches ~/.claude or any real config
path.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import hashlib
from pathlib import Path

# Make sure `import installer` resolves to installer.py that lives next to
# this tests/ directory, regardless of how the test runner was invoked.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import installer  # noqa: E402
from installer import Pack  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class InstallerTestBase(unittest.TestCase):
    """Common synthetic source-repo/target fixture for every test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.target = self.root / "target"

        _write(self.src / "rules" / "a.md", "rule a v1\n")
        _write(self.src / "hooks" / "h.py", "print('hook v1')\n")

    def make_pack(self, **overrides) -> Pack:
        kwargs = dict(
            name="testpack",
            kind="global",
            repo_root=self.src,
            managed_paths=["rules", "hooks"],
            settings_fragment=None,
            other_domain_manifests=[],
        )
        kwargs.update(overrides)
        return Pack(**kwargs)

    def run_cli(self, pack: Pack, action: str, *, force: bool = False, dry_run: bool = False,
                extra=()) -> int:
        argv = [action, "--target", str(self.target)]
        if force:
            argv.append("--force")
        if dry_run:
            argv.append("--dry-run")
        argv.extend(extra)
        return installer.main(pack, argv)


class DryRunWritesNothingTest(InstallerTestBase):
    """Property 1: dry-run never writes anything."""

    def test_dry_run_writes_nothing(self):
        pack = self.make_pack()
        code = self.run_cli(pack, "install", dry_run=True)
        self.assertEqual(code, installer.EXIT_OK)
        self.assertFalse(self.target.exists())


class FreshInstallTest(InstallerTestBase):
    """Property 2: fresh install copies everything and records correct hashes."""

    def test_fresh_install(self):
        pack = self.make_pack()
        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_OK)

        a = self.target / "rules" / "a.md"
        h = self.target / "hooks" / "h.py"
        self.assertTrue(a.exists())
        self.assertTrue(h.exists())
        self.assertEqual(a.read_text(encoding="utf-8"), "rule a v1\n")
        self.assertEqual(h.read_text(encoding="utf-8"), "print('hook v1')\n")

        manifest_path = self.target / pack.manifest_name
        self.assertTrue(manifest_path.exists())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["pack"], "testpack")
        self.assertEqual(set(manifest["files"].keys()), {"rules/a.md", "hooks/h.py"})
        self.assertEqual(manifest["files"]["rules/a.md"], _sha256(self.src / "rules" / "a.md"))
        self.assertEqual(manifest["files"]["hooks/h.py"], _sha256(self.src / "hooks" / "h.py"))


class IdempotentUpdateTest(InstallerTestBase):
    """Property 3: a second install/update with unchanged source is a no-op."""

    def test_idempotent_update(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        manifest_before = json.loads((self.target / pack.manifest_name).read_text(encoding="utf-8"))

        code = self.run_cli(pack, "update")
        self.assertEqual(code, installer.EXIT_OK)

        manifest_after = json.loads((self.target / pack.manifest_name).read_text(encoding="utf-8"))
        self.assertEqual(manifest_before["files"], manifest_after["files"])
        self.assertFalse((self.target / pack.backup_root_name).exists())


class SourceChangedUpdateTest(InstallerTestBase):
    """Property 4: a source change is picked up as UPDATE, old file backed up."""

    def test_source_changed_update(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")

        old_hash = _sha256(self.src / "rules" / "a.md")
        _write(self.src / "rules" / "a.md", "rule a v2\n")
        new_hash = _sha256(self.src / "rules" / "a.md")

        code = self.run_cli(pack, "update")
        self.assertEqual(code, installer.EXIT_OK)
        self.assertEqual((self.target / "rules" / "a.md").read_text(encoding="utf-8"), "rule a v2\n")

        manifest = json.loads((self.target / pack.manifest_name).read_text(encoding="utf-8"))
        self.assertEqual(manifest["files"]["rules/a.md"], new_hash)

        backup_root = self.target / pack.backup_root_name
        self.assertTrue(backup_root.exists())
        backed_up = list(backup_root.rglob("a.md"))
        self.assertEqual(len(backed_up), 1)
        self.assertEqual(_sha256(backed_up[0]), old_hash)


class CollisionProtectionTest(InstallerTestBase):
    """Property 5: an unknown pre-existing file at a managed path aborts install."""

    def test_collision_aborts_without_force(self):
        pack = self.make_pack()
        _write(self.target / "rules" / "a.md", "unknown pre-existing content\n")

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_CONFLICT)
        self.assertFalse((self.target / pack.manifest_name).exists())
        self.assertFalse((self.target / pack.backup_root_name).exists())
        self.assertEqual(
            (self.target / "rules" / "a.md").read_text(encoding="utf-8"),
            "unknown pre-existing content\n",
        )

    def test_collision_with_force_backs_up_and_overwrites(self):
        pack = self.make_pack()
        _write(self.target / "rules" / "a.md", "unknown pre-existing content\n")

        code = self.run_cli(pack, "install", force=True)
        self.assertEqual(code, installer.EXIT_OK)
        self.assertEqual((self.target / "rules" / "a.md").read_text(encoding="utf-8"), "rule a v1\n")

        backup_root = self.target / pack.backup_root_name
        backed_up = list(backup_root.rglob("a.md"))
        self.assertEqual(len(backed_up), 1)
        self.assertEqual(backed_up[0].read_text(encoding="utf-8"), "unknown pre-existing content\n")


class LocalModificationProtectionTest(InstallerTestBase):
    """Property 6: a user edit to an installed file blocks update unless --force."""

    def test_local_modification_aborts_without_force(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        (self.target / "hooks" / "h.py").write_text("locally edited\n", encoding="utf-8")

        code = self.run_cli(pack, "update")
        self.assertEqual(code, installer.EXIT_CONFLICT)
        self.assertEqual((self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "locally edited\n")

    def test_local_modification_with_force_restores_pack_version(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        (self.target / "hooks" / "h.py").write_text("locally edited\n", encoding="utf-8")

        code = self.run_cli(pack, "update", force=True)
        self.assertEqual(code, installer.EXIT_OK)
        self.assertEqual(
            (self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "print('hook v1')\n"
        )

        backup_root = self.target / pack.backup_root_name
        backed_up = list(backup_root.rglob("h.py"))
        self.assertTrue(any(p.read_text(encoding="utf-8") == "locally edited\n" for p in backed_up))


class UninstallBoundaryTest(InstallerTestBase):
    """Property 7: uninstall only removes files it owns; user/local-modified files survive."""

    def test_uninstall_removes_only_manifest_files(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        _write(self.target / "rules" / "unrelated_user_file.md", "user content\n")
        (self.target / "hooks" / "h.py").write_text("locally edited\n", encoding="utf-8")

        code = installer.main(pack, ["uninstall", "--target", str(self.target)])
        self.assertEqual(code, installer.EXIT_OK)

        # unmodified managed file removed
        self.assertFalse((self.target / "rules" / "a.md").exists())
        # manifest gone
        self.assertFalse((self.target / pack.manifest_name).exists())
        # unrelated user file survives
        self.assertTrue((self.target / "rules" / "unrelated_user_file.md").exists())
        # locally-modified managed file survives (reported), no --force given
        self.assertTrue((self.target / "hooks" / "h.py").exists())
        self.assertEqual((self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "locally edited\n")

    def test_uninstall_force_removes_local_modifications_too(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        (self.target / "hooks" / "h.py").write_text("locally edited\n", encoding="utf-8")

        code = installer.main(pack, ["uninstall", "--target", str(self.target), "--force"])
        self.assertEqual(code, installer.EXIT_OK)
        self.assertFalse((self.target / "hooks" / "h.py").exists())

        backup_root = self.target / pack.backup_root_name
        backed_up = list(backup_root.rglob("h.py"))
        self.assertTrue(any(p.read_text(encoding="utf-8") == "locally edited\n" for p in backed_up))


class StaleRemovalTest(InstallerTestBase):
    """Property 8: a file removed from source is removed from target on update."""

    def test_stale_removal_on_update(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")

        old_hash = _sha256(self.src / "rules" / "a.md")
        (self.src / "rules" / "a.md").unlink()

        code = self.run_cli(pack, "update")
        self.assertEqual(code, installer.EXIT_OK)
        self.assertFalse((self.target / "rules" / "a.md").exists())

        manifest = json.loads((self.target / pack.manifest_name).read_text(encoding="utf-8"))
        self.assertNotIn("rules/a.md", manifest["files"])

        backup_root = self.target / pack.backup_root_name
        backed_up = list(backup_root.rglob("a.md"))
        self.assertEqual(len(backed_up), 1)
        self.assertEqual(_sha256(backed_up[0]), old_hash)

    def test_stale_local_modified_left_in_place_without_force(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        (self.target / "rules" / "a.md").write_text("edited before going stale\n", encoding="utf-8")
        (self.src / "rules" / "a.md").unlink()

        code = self.run_cli(pack, "update")
        self.assertEqual(code, installer.EXIT_OK)
        self.assertTrue((self.target / "rules" / "a.md").exists())
        self.assertEqual(
            (self.target / "rules" / "a.md").read_text(encoding="utf-8"),
            "edited before going stale\n",
        )


class TargetBoundaryTest(InstallerTestBase):
    """Property 9: the installer never writes outside the resolved target."""

    def test_boundary_guard_rejects_escaping_path(self):
        target = self.root / "boundary_target"
        target.mkdir()
        with self.assertRaises(installer.BoundaryViolation):
            installer.path_within_target(target, target.parent / "escaped.txt")

    def test_boundary_guard_allows_path_inside_target(self):
        target = self.root / "boundary_target2"
        target.mkdir()
        resolved = installer.path_within_target(target, target / "inside.txt")
        self.assertEqual(resolved, (target / "inside.txt").resolve())

    def test_boundary_guard_allows_target_root_itself(self):
        target = self.root / "boundary_target3"
        target.mkdir()
        resolved = installer.path_within_target(target, target)
        self.assertEqual(resolved, target.resolve())


class SettingsMergeTest(InstallerTestBase):
    """Property 10: settings.json fragment merges without clobbering live keys."""

    def test_settings_merge_preserves_live_keys(self):
        fragment = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "__TARGET__/hooks/h.py"}],
                    }
                ]
            },
            "env": {"FOO": "bar"},
            "permissions": {"allow": ["Bash(ls:*)"]},
        }
        _write(self.src / "settings-fragment.json", json.dumps(fragment))

        pack = self.make_pack(settings_fragment="settings-fragment.json")

        live_settings = {
            "model": "sonnet",
            "permissions": {"allow": ["Read(*)"]},
        }
        _write(self.target / "settings.json", json.dumps(live_settings))

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        # live-only key survives untouched
        self.assertEqual(merged["model"], "sonnet")
        # permissions.allow is a union of live + fragment
        self.assertIn("Read(*)", merged["permissions"]["allow"])
        self.assertIn("Bash(ls:*)", merged["permissions"]["allow"])
        # env key from fragment present
        self.assertEqual(merged["env"]["FOO"], "bar")
        # __TARGET__ token replaced with the resolved target path
        pre_hooks = merged["hooks"]["PreToolUse"]
        self.assertEqual(
            pre_hooks[0]["hooks"][0]["command"], f"{self.target.resolve()}/hooks/h.py"
        )

        backup_root = self.target / pack.backup_root_name
        backups = list(backup_root.rglob("settings.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), live_settings)

    def test_missing_fragment_is_a_silent_noop(self):
        # settings_fragment names a file that does not exist on disk -- must
        # not error, and settings.json must not be touched.
        pack = self.make_pack(settings_fragment="does-not-exist.json")
        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_OK)
        self.assertFalse((self.target / "settings.json").exists())


class HookOwnershipMergeTest(InstallerTestBase):
    """ADR-031: PreToolUse/PostToolUse swap only hooks owned by this pack."""

    def setUp(self) -> None:
        super().setUp()
        self.pack = self.make_pack(settings_fragment="settings-fragment.json")
        self._set_fragment("h.py")

    def _set_fragment(self, hook_file: str, event: str = "PreToolUse") -> None:
        fragment = {
            "hooks": {
                event: [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {"type": "command", "command": f"python3 __TARGET__/hooks/{hook_file}"}
                        ],
                    }
                ]
            }
        }
        _write(self.src / "settings-fragment.json", json.dumps(fragment))

    def _live(self, settings: dict) -> None:
        _write(self.target / "settings.json", json.dumps(settings))

    def _settings(self) -> dict:
        return json.loads((self.target / "settings.json").read_text(encoding="utf-8"))

    def _commands(self, event: str) -> list:
        return [h["command"] for g in self._settings()["hooks"][event] for h in g["hooks"]]

    def test_foreign_groups_survive_and_core_groups_present(self):
        foreign_pre = {"matcher": "*", "hooks": [{"type": "command", "command": "echo orca pre"}]}
        foreign_post = {"matcher": "*", "hooks": [{"type": "command", "command": "echo orca post"}]}
        self._live({"hooks": {"PreToolUse": [foreign_pre], "PostToolUse": [foreign_post]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        hooks = self._settings()["hooks"]
        self.assertIn(foreign_pre, hooks["PreToolUse"])
        self.assertEqual(hooks["PostToolUse"], [foreign_post])
        self.assertIn(f"python3 {self.target.resolve()}/hooks/h.py", self._commands("PreToolUse"))

    def test_renamed_hook_is_removed_via_previous_manifest(self):
        _write(self.src / "hooks" / "old.py", "old\n")
        self._set_fragment("old.py")
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        (self.src / "hooks" / "old.py").rename(self.src / "hooks" / "new.py")
        self._set_fragment("new.py")
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        cmds = self._commands("PreToolUse")
        t = self.target.resolve()
        self.assertIn(f"python3 {t}/hooks/new.py", cmds)
        self.assertNotIn(f"python3 {t}/hooks/old.py", cmds)

    def test_unmanaged_hook_under_target_hooks_is_kept(self):
        other = f"bash '{self.target.resolve()}/hooks/other-tool.sh'"
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": other}]}
        ]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        self.assertIn(other, self._commands("PreToolUse"))

    def test_mixed_group_keeps_only_foreign_hook(self):
        t = self.target.resolve()
        core_hook = {"type": "command", "command": f"python3 {t}/hooks/h.py"}
        foreign = {"type": "command", "command": "echo foreign"}
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [core_hook, foreign]}
        ]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        groups = self._settings()["hooks"]["PreToolUse"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[1], {"matcher": "Bash", "hooks": [foreign]})
        self.assertEqual(self._commands("PreToolUse").count(core_hook["command"]), 1)

    def test_update_twice_is_idempotent(self):
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": "echo orca"}]}
        ]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        first = (self.target / "settings.json").read_text(encoding="utf-8")
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), first)

    def test_unparseable_command_is_kept(self):
        bad = f"python3 '{self.target.resolve()}/hooks/h.py"  # unbalanced quote
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": bad}]}
        ]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        self.assertIn(bad, self._commands("PreToolUse"))

    def test_substring_path_is_not_owned(self):
        lookalike = f"python3 {self.target.resolve()}/hooks/h.py.bak"
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": lookalike}]}
        ]}})
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        self.assertIn(lookalike, self._commands("PreToolUse"))

    def test_pycache_and_pyc_are_not_shipped(self):
        _write(self.src / "hooks" / "__pycache__" / "x.cpython-311.pyc", "bytecode")
        _write(self.src / "hooks" / "y.pyc", "bytecode")
        managed = installer.discover_managed_files(self.pack)
        self.assertEqual(sorted(managed), ["hooks/h.py", "rules/a.md"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        self.assertNotIn(".pyc", out.getvalue())
        self.assertFalse(list(self.target.rglob("*.pyc")))
        self.assertFalse(list(self.target.rglob("__pycache__")))

    def test_dry_run_prints_diff_with_removed_owned_hook(self):
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        t = self.target.resolve()
        (self.src / "hooks" / "h.py").rename(self.src / "hooks" / "h2.py")
        self._set_fragment("h2.py")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli(self.pack, "update", dry_run=True), installer.EXIT_OK)
        text = out.getvalue()
        self.assertIn("=== settings.json diff (live -> merged) ===", text)
        self.assertIn("--- settings.json (live)", text)
        self.assertIn("+++ settings.json (merged)", text)
        self.assertIn(f'-            "command": "python3 {t}/hooks/h.py"', text)

    def test_dry_run_no_changes(self):
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli(self.pack, "update", dry_run=True), installer.EXIT_OK)
        text = out.getvalue()
        self.assertIn("=== settings.json diff (live -> merged) ===", text)
        self.assertIn("(no changes)", text)


class MalformedLiveSettingsTest(InstallerTestBase):
    """An unparseable live settings.json is never overwritten, and nothing else is written either."""

    def _run(self, dry_run: bool) -> None:
        _write(self.src / "settings-fragment.json", json.dumps({"env": {"FOO": "bar"}}))
        pack = self.make_pack(settings_fragment="settings-fragment.json")
        bad_settings_text = "{not valid json at all"
        _write(self.target / "settings.json", bad_settings_text)

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code = self.run_cli(pack, "install", dry_run=dry_run)
        self.assertEqual(code, installer.EXIT_CONFLICT)
        self.assertIn("not valid JSON", buf.getvalue())
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), bad_settings_text)
        self.assertEqual([p.name for p in self.target.iterdir()], ["settings.json"])

    def test_malformed_settings_json_aborts_install(self):
        self._run(dry_run=False)

    def test_malformed_settings_json_dry_run_reports_the_same(self):
        self._run(dry_run=True)


class PermissionsDenyUnionTest(InstallerTestBase):
    """FIX 3: permissions.deny must union like permissions.allow, not clobber."""

    def test_permissions_deny_union_and_allow_still_works(self):
        fragment = {"permissions": {"allow": ["Y_allow"], "deny": ["Y_deny"]}}
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json")

        live_settings = {"permissions": {"allow": ["X_allow"], "deny": ["X_deny"]}}
        _write(self.target / "settings.json", json.dumps(live_settings))

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["deny"], ["X_deny", "Y_deny"])
        self.assertEqual(merged["permissions"]["allow"], ["X_allow", "Y_allow"])

    def test_permissions_default_mode_still_live_wins(self):
        fragment = {"permissions": {"defaultMode": "auto"}}
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json")

        live_settings = {"permissions": {"defaultMode": "manual"}}
        _write(self.target / "settings.json", json.dumps(live_settings))

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["defaultMode"], "manual")


class RetiredAllowTest(InstallerTestBase):
    """`update` removes exactly the allow entries the pack retired; user entries stay."""

    def test_retired_allow_removed_user_entries_kept(self):
        fragment = {"permissions": {"allow": ["Y_allow"], "deny": ["Y_deny"]}}
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json", retired_allow=["OLD_a", "OLD_b"])
        live = {"permissions": {"allow": ["OLD_a", "user_allow", "OLD_b *", "OLD_b"], "deny": ["OLD_a"]}}
        _write(self.target / "settings.json", json.dumps(live))

        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["allow"], ["user_allow", "OLD_b *", "Y_allow"])
        self.assertEqual(merged["permissions"]["deny"], ["OLD_a", "Y_deny"])  # no retired_deny given: deny stays

    def test_entry_still_in_fragment_is_not_removed(self):
        fragment = {"permissions": {"allow": ["KEEP"]}}
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json", retired_allow=["KEEP"])
        _write(self.target / "settings.json", json.dumps({"permissions": {"allow": ["KEEP"]}}))
        self.run_cli(pack, "update")
        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["allow"], ["KEEP"])

    def test_real_pack_removes_old_curl_allow_and_keeps_user_curl_rule(self):
        import install
        fragment = json.loads((_REPO_ROOT / "settings-fragment.json").read_text(encoding="utf-8"))
        old = ["Bash(curl -sS --max-time * -o * -w *)", "Bash(curl -sS --head --max-time * -o /dev/null -w *)"]
        live = {"permissions": {"allow": ["Bash(git status *)", *old, "Bash(curl https://mine.example/*)"]}}
        merged = installer._merge_settings_dict(live, fragment, retired_allow=install.PACK.retired_allow)
        allow = merged["permissions"]["allow"]
        for entry in old:
            self.assertNotIn(entry, allow)
        self.assertIn("Bash(curl https://mine.example/*)", allow)
        self.assertEqual(allow.count("Bash(git status *)"), 1)


class RetiredDenyTest(InstallerTestBase):
    """`update` removes exactly the deny entries the pack retired; user entries stay."""

    def test_retired_deny_removed_user_entries_kept(self):
        fragment = {"permissions": {"allow": ["Y_allow"]}}  # the pack ships no deny any more
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json", retired_deny=["OLD_a", "OLD_b"])
        live = {"permissions": {"allow": ["OLD_a"], "deny": ["OLD_a", "user_deny", "OLD_b *", "OLD_b"]}}
        _write(self.target / "settings.json", json.dumps(live))

        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["deny"], ["user_deny", "OLD_b *"])
        self.assertEqual(merged["permissions"]["allow"], ["OLD_a", "Y_allow"])  # allow is not pruned by retired_deny

    def test_entry_still_in_fragment_is_not_removed(self):
        fragment = {"permissions": {"deny": ["KEEP"]}}
        _write(self.src / "settings-fragment.json", json.dumps(fragment))
        pack = self.make_pack(settings_fragment="settings-fragment.json", retired_deny=["KEEP"])
        _write(self.target / "settings.json", json.dumps({"permissions": {"deny": ["KEEP"]}}))
        self.run_cli(pack, "update")
        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["deny"], ["KEEP"])

    def test_real_pack_removes_the_retired_curl_denies_and_keeps_user_entries(self):
        import install
        fragment = json.loads((_REPO_ROOT / "settings-fragment.json").read_text(encoding="utf-8"))
        retired = [
            "Bash(curl * -d*)", "Bash(curl * --data*)", "Bash(curl * --json*)", "Bash(curl * -F*)",
            "Bash(curl * --form*)", "Bash(curl * -T*)", "Bash(curl * --upload-file*)", "Bash(curl * -X*)",
            "Bash(curl * --request*)", "Bash(curl * -K*)", "Bash(curl * --config*)", "Bash(curl *@*)",
            "Bash(curl *$(*)*)", "Bash(curl *`*)", "Bash(curl *..*)",
        ]
        unbalanced = "Bash(curl *$(*)"  # the spelling released in 271d117
        live = {"permissions": {
            "allow": ["Bash(git status *)"],
            "deny": [*retired, unbalanced, "Bash(rm -rf /*)", "Bash(curl * -o*)"],
        }}
        merged = installer._merge_settings_dict(
            live, fragment, retired_allow=install.PACK.retired_allow, retired_deny=install.PACK.retired_deny
        )
        deny = merged["permissions"]["deny"]
        for entry in [*retired, unbalanced]:
            self.assertNotIn(entry, deny)
        # user-added entries stay first; the pack's own denies are added after them
        self.assertEqual(deny, ["Bash(rm -rf /*)", "Bash(curl * -o*)", *fragment["permissions"]["deny"]])
        self.assertEqual(len(retired), 15)

    def test_update_cli_with_real_fragment_removes_retired_curl_denies(self):
        import install
        shutil.copy2(_REPO_ROOT / "settings-fragment.json", self.src / "settings-fragment.json")
        pack = self.make_pack(
            settings_fragment="settings-fragment.json", retired_deny=install.PACK.retired_deny
        )
        live = {"permissions": {"deny": ["Bash(curl * -X*)", "Bash(rm -rf /*)", "Bash(curl *$(*)"]}}
        _write(self.target / "settings.json", json.dumps(live))

        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)

        merged = json.loads((self.target / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"]["deny"],
                         ["Bash(rm -rf /*)", *json.loads(
                             (_REPO_ROOT / "settings-fragment.json").read_text(encoding="utf-8"))["permissions"]["deny"]])


class ProjectOwnedPrBasesFileTest(InstallerTestBase):
    """`<project>/.claude/pr-bases.json` は pack の管理外: plan にも manifest にも現れず、
    update / uninstall / verify が触らない（インストーラが所有するのは managed_paths 配下のソースだけ）。"""

    CONTENT = '{"allow": ["main"]}\n'

    def _bases(self) -> Path:
        return self.target / "pr-bases.json"

    def test_plan_never_lists_the_file_and_update_uninstall_verify_leave_it(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        _write(self._bases(), self.CONTENT)

        managed = installer.discover_managed_files(pack)
        installed = installer.load_manifest(self.target, pack)
        plan = installer.compute_plan(pack, self.target, managed, installed)
        self.assertNotIn("pr-bases.json", [e.rel for e in plan])
        self.assertNotIn("pr-bases.json", installed["files"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.run_cli(pack, "update", dry_run=True), installer.EXIT_OK)
            self.assertEqual(installer.main(pack, ["verify", "--target", str(self.target)]), installer.EXIT_OK)
        self.assertNotIn("pr-bases", buf.getvalue())  # not COLLISION / NEW / REMOVE_STALE / UNKNOWN

        self.assertEqual(self.run_cli(pack, "update", force=True), installer.EXIT_OK)
        self.assertEqual(self._bases().read_text(encoding="utf-8"), self.CONTENT)
        self.assertEqual(
            installer.main(pack, ["uninstall", "--target", str(self.target), "--force"]), installer.EXIT_OK)
        self.assertEqual(self._bases().read_text(encoding="utf-8"), self.CONTENT)
        self.assertFalse(list((self.target / pack.backup_root_name).rglob("pr-bases.json")))

    def test_real_pack_does_not_ship_or_own_the_file(self):
        import install
        managed = installer.discover_managed_files(install.PACK)
        self.assertNotIn("pr-bases.json", managed)
        self.assertNotIn("pr-bases.json", [Path(r).name for r in managed])


class ManifestCorruptWarningTest(InstallerTestBase):
    """FIX 5: a present-but-corrupt manifest warns; a missing one stays quiet."""

    def test_corrupt_manifest_warns_and_is_treated_as_not_installed(self):
        pack = self.make_pack()
        self.target.mkdir(parents=True, exist_ok=True)
        _write(self.target / pack.manifest_name, "{not valid json")

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result = installer.load_manifest(self.target, pack)
        self.assertIsNone(result)
        self.assertTrue(buf.getvalue().strip(), "expected a warning on stderr")

    def test_missing_manifest_is_quiet(self):
        pack = self.make_pack()
        self.target.mkdir(parents=True, exist_ok=True)

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result = installer.load_manifest(self.target, pack)
        self.assertIsNone(result)
        self.assertEqual(buf.getvalue(), "")


class UninstallManifestBoundaryTest(InstallerTestBase):
    """FIX 5: uninstall must never delete a manifest entry that escapes target."""

    def test_uninstall_skips_manifest_entry_escaping_target(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")

        outside_evil = self.target.parent / "evil"
        _write(outside_evil, "should never be touched\n")

        manifest_path = self.target / pack.manifest_name
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"]["../evil"] = _sha256(outside_evil)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code = installer.main(pack, ["uninstall", "--target", str(self.target)])
        self.assertEqual(code, installer.EXIT_OK)
        self.assertTrue(buf.getvalue().strip(), "expected a warning on stderr")

        # outside file untouched
        self.assertTrue(outside_evil.exists())
        self.assertEqual(outside_evil.read_text(encoding="utf-8"), "should never be touched\n")
        # valid entries still removed + manifest gone
        self.assertFalse((self.target / "rules" / "a.md").exists())
        self.assertFalse((self.target / "hooks" / "h.py").exists())
        self.assertFalse(manifest_path.exists())


class SymlinkCollisionTest(InstallerTestBase):
    """FIX 4: a symlink at a managed target path is a COLLISION, never followed."""

    def test_symlink_at_managed_path_is_collision_and_untouched(self):
        pack = self.make_pack()
        outside = self.root / "outside_secret.txt"
        _write(outside, "outside content\n")
        (self.target / "rules").mkdir(parents=True, exist_ok=True)
        (self.target / "rules" / "a.md").symlink_to(outside)

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_CONFLICT)
        self.assertTrue((self.target / "rules" / "a.md").is_symlink())
        self.assertEqual((self.target / "rules" / "a.md").resolve(), outside.resolve())
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside content\n")
        self.assertFalse((self.target / pack.manifest_name).exists())

    def test_broken_symlink_at_managed_path_is_collision_not_new(self):
        pack = self.make_pack()
        broken_target_path = self.root / "does_not_exist.txt"
        (self.target / "rules").mkdir(parents=True, exist_ok=True)
        (self.target / "rules" / "a.md").symlink_to(broken_target_path)

        code = self.run_cli(pack, "install")
        self.assertEqual(code, installer.EXIT_CONFLICT)
        self.assertTrue((self.target / "rules" / "a.md").is_symlink())
        self.assertFalse((self.target / pack.manifest_name).exists())

    def test_symlink_at_managed_path_with_force_replaces_with_real_file(self):
        pack = self.make_pack()
        outside = self.root / "outside_secret.txt"
        _write(outside, "outside content\n")
        (self.target / "rules").mkdir(parents=True, exist_ok=True)
        (self.target / "rules" / "a.md").symlink_to(outside)

        code = self.run_cli(pack, "install", force=True)
        self.assertEqual(code, installer.EXIT_OK)
        tgt = self.target / "rules" / "a.md"
        self.assertFalse(tgt.is_symlink())
        self.assertEqual(tgt.read_text(encoding="utf-8"), "rule a v1\n")
        # the outside destination must never have been written through
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside content\n")


class CrashConsistencyTest(InstallerTestBase):
    """FIX 2: the manifest must reflect exactly what actually reached disk."""

    def test_partial_apply_failure_persists_partial_manifest_and_resumes(self):
        pack = self.make_pack()
        call_count = {"n": 0}
        original_copy2 = installer.shutil.copy2

        def flaky_copy2(src, dst, *a, **kw):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise OSError("simulated disk failure")
            return original_copy2(src, dst, *a, **kw)

        with mock.patch.object(installer.shutil, "copy2", side_effect=flaky_copy2):
            code = self.run_cli(pack, "install")

        self.assertNotEqual(code, installer.EXIT_OK)

        # exactly one of the two managed files made it to disk (the 2nd
        # copy2 call failed before completing)
        a_exists = (self.target / "rules" / "a.md").exists()
        h_exists = (self.target / "hooks" / "h.py").exists()
        self.assertEqual([a_exists, h_exists].count(True), 1)

        manifest_path = self.target / pack.manifest_name
        self.assertTrue(manifest_path.exists(), "manifest must be written even on failure")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        written_rels = {rel for rel in ("rules/a.md", "hooks/h.py") if (self.target / rel).exists()}
        self.assertEqual(set(manifest["files"].keys()), written_rels)

        # a subsequent update (copy2 restored) must treat the already-written
        # file as UNCHANGED (not LOCAL_MODIFIED) and complete successfully.
        code2 = self.run_cli(pack, "update")
        self.assertEqual(code2, installer.EXIT_OK)
        self.assertTrue((self.target / "rules" / "a.md").exists())
        self.assertTrue((self.target / "hooks" / "h.py").exists())
        self.assertEqual(
            (self.target / "rules" / "a.md").read_text(encoding="utf-8"), "rule a v1\n"
        )
        self.assertEqual(
            (self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "print('hook v1')\n"
        )


class CrossDomainRefusalTest(InstallerTestBase):
    """Property 11: a project-kind pack refuses to install where another domain owns the project."""

    def test_cross_domain_refusal(self):
        pack = self.make_pack(
            kind="project", other_domain_manifests=[".claude-work-agent.manifest.json"]
        )
        _write(self.target / ".claude-work-agent.manifest.json", json.dumps({"pack": "work-agent"}))

        code = installer.main(pack, ["install", "--target", str(self.target)])
        self.assertEqual(code, installer.EXIT_USAGE_ERROR)
        self.assertFalse((self.target / pack.manifest_name).exists())
        self.assertFalse((self.target / "rules" / "a.md").exists())


class TargetResolutionUsageTest(InstallerTestBase):
    """Property 12: project-kind requires --project/--target; global-kind rejects --project."""

    def test_project_kind_requires_project_or_target(self):
        pack = self.make_pack(kind="project")
        code = installer.main(pack, ["install"])
        self.assertEqual(code, installer.EXIT_USAGE_ERROR)

    def test_global_kind_rejects_project_flag(self):
        pack = self.make_pack(kind="global")
        code = installer.main(
            pack, ["install", "--project", str(self.root / "some-project"), "--target", str(self.target)]
        )
        self.assertEqual(code, installer.EXIT_USAGE_ERROR)
        self.assertFalse(self.target.exists())

    def test_project_kind_target_overrides_project(self):
        pack = self.make_pack(kind="project")
        code = installer.main(
            pack,
            [
                "install",
                "--project",
                str(self.root / "some-project"),
                "--target",
                str(self.target),
            ],
        )
        self.assertEqual(code, installer.EXIT_OK)
        # installed at the literal --target, not <project>/.claude
        self.assertTrue((self.target / "rules" / "a.md").exists())
        self.assertFalse((self.root / "some-project").exists())


class VerifyTest(InstallerTestBase):
    """Bonus coverage for the read-only verify action."""

    def test_verify_reports_ok_then_modified(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")

        code_ok = installer.main(pack, ["verify", "--target", str(self.target)])
        self.assertEqual(code_ok, installer.EXIT_OK)

        (self.target / "hooks" / "h.py").write_text("tampered\n", encoding="utf-8")
        code_modified = installer.main(pack, ["verify", "--target", str(self.target)])
        self.assertEqual(code_modified, 1)

        # verify never writes
        self.assertEqual((self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "tampered\n")


class ManifestNoAbsolutePathTest(InstallerTestBase):
    """The manifest is committed in user projects: it must not carry absolute (home) paths."""

    def _manifest(self, pack):
        text = (self.target / pack.manifest_name).read_text(encoding="utf-8")
        return text, json.loads(text)

    def test_fresh_install_manifest_has_no_target_and_no_absolute_path(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        text, manifest = self._manifest(pack)
        self.assertNotIn("target", manifest)
        self.assertIsNone(manifest["backup"])
        self.assertEqual(set(manifest), {"pack", "revision", "installed_at", "backup", "files"})
        self.assertNotIn(str(self.root), text)

    def test_backup_is_recorded_relative_to_target(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        _write(self.src / "rules" / "a.md", "rule a v2\n")
        self.run_cli(pack, "update")
        text, manifest = self._manifest(pack)
        backup = manifest["backup"]
        self.assertFalse(os.path.isabs(backup), backup)
        self.assertTrue(backup.startswith(pack.backup_root_name + "/"), backup)
        self.assertTrue((self.target / backup).is_dir())
        self.assertNotIn(str(self.root), text)

    def test_partial_failure_manifest_has_no_absolute_path(self):
        pack = self.make_pack()
        original_copy2 = installer.shutil.copy2
        calls = {"n": 0}

        def flaky_copy2(src, dst, *a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated disk failure")
            return original_copy2(src, dst, *a, **kw)

        with mock.patch.object(installer.shutil, "copy2", side_effect=flaky_copy2):
            self.run_cli(pack, "install")
        text, manifest = self._manifest(pack)
        self.assertNotIn("target", manifest)
        self.assertNotIn(str(self.root), text)

    def test_old_manifest_with_absolute_paths_still_works(self):
        pack = self.make_pack()
        self.run_cli(pack, "install")
        path = self.target / pack.manifest_name
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["target"] = str(self.target)
        manifest["backup"] = str(self.target / pack.backup_root_name / "20200101-000000")
        path.write_text(json.dumps(manifest), encoding="utf-8")

        self.assertEqual(installer.main(pack, ["verify", "--target", str(self.target)]), installer.EXIT_OK)
        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)
        _, rewritten = self._manifest(pack)
        self.assertNotIn("target", rewritten)  # the next write drops the absolute paths
        self.assertEqual(installer.main(pack, ["uninstall", "--target", str(self.target)]), installer.EXIT_OK)
        self.assertFalse((self.target / "rules" / "a.md").exists())


class SettingsBase(InstallerTestBase):
    def _fragment(self, data: dict) -> None:
        _write(self.src / "settings-fragment.json", json.dumps(data))

    def _live(self, data: dict) -> None:
        _write(self.target / "settings.json", json.dumps(data))

    def _settings(self) -> dict:
        return json.loads((self.target / "settings.json").read_text(encoding="utf-8"))


class PermissionsAskUnionTest(SettingsBase):
    def test_live_ask_and_fragment_ask_are_unioned_live_first(self):
        self._fragment({"permissions": {"ask": ["F_ask", "BOTH"]}})
        # a retired_deny / retired_allow string must not prune `ask`
        pack = self.make_pack(settings_fragment="settings-fragment.json",
                              retired_allow=["mine"], retired_deny=["mine"])
        self._live({"permissions": {"ask": ["mine", "BOTH"]}})
        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)
        self.assertEqual(self._settings()["permissions"]["ask"], ["mine", "BOTH", "F_ask"])

    def test_live_without_ask_gets_the_fragment_ask(self):
        self._fragment({"permissions": {"ask": ["F_ask"]}})
        pack = self.make_pack(settings_fragment="settings-fragment.json")
        self._live({"permissions": {"allow": ["x"]}})
        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)
        self.assertEqual(self._settings()["permissions"]["ask"], ["F_ask"])


class RetiredPluginsTest(SettingsBase):
    LIVE = {"enabledPlugins": {"old-on@m": True, "old-off@m": False, "shipped@m": True, "mine@m": True},
            "extraKnownMarketplaces": {"m": {"source": {"source": "github", "repo": "x/y"}}}}

    def _pack(self):
        self._fragment({"enabledPlugins": {"shipped@m": True}})
        return self.make_pack(settings_fragment="settings-fragment.json",
                              retired_plugins=["old-on@m", "old-off@m", "shipped@m", "absent@m"])

    def test_only_retired_true_plugins_are_removed(self):
        pack = self._pack()
        self._live(self.LIVE)
        self.assertEqual(self.run_cli(pack, "update"), installer.EXIT_OK)
        merged = self._settings()
        self.assertEqual(merged["enabledPlugins"], {"old-off@m": False, "shipped@m": True, "mine@m": True})
        self.assertEqual(merged["extraKnownMarketplaces"], self.LIVE["extraKnownMarketplaces"])

    def test_dry_run_preview_shows_the_removal_and_writes_nothing(self):
        pack = self._pack()
        self._live(self.LIVE)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.run_cli(pack, "update", dry_run=True), installer.EXIT_OK)
        self.assertIn('-    "old-on@m": true', buf.getvalue())
        self.assertEqual(self._settings(), self.LIVE)


class HookOwnershipPathFormsTest(SettingsBase):
    """A committed settings.json may name our hooks by another clone's absolute path."""

    NEW_CMD = 'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/h.py"'

    def setUp(self) -> None:
        super().setUp()
        self.target = self.root / "my proj" / ".claude"
        self.home = self.root / "home"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self._fragment({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": self.NEW_CMD}]}]}})
        self.pack = self.make_pack(kind="project", settings_fragment="settings-fragment.json")

    def _commands(self) -> list:
        return [h["command"] for g in self._settings()["hooks"]["PreToolUse"] for h in g["hooks"]]

    def _update_with_live_group(self, commands: list) -> list:
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": c} for c in commands]}]}})
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        return self._commands()

    def test_old_and_variant_spellings_are_replaced_and_user_hook_kept(self):
        old = [
            f"python3 '{self.target.resolve()}/hooks/h.py'",  # same target
            "python3 /somewhere/else/clone/.claude/hooks/h.py",  # another root
            'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/h.py"',
            'python3 "$CLAUDE_PROJECT_DIR"/.claude/hooks/h.py',
            'python3 "${CLAUDE_PROJECT_DIR}"/.claude/hooks/h.py',
        ]
        for command in old:
            with self.subTest(command=command):
                self.assertEqual(self._update_with_live_group([command, "echo mine"]),
                                 [self.NEW_CMD, "echo mine"])

    def test_removed_hook_known_only_from_the_manifest_is_dropped_for_another_root(self):
        _write(self.src / "hooks" / "old.py", "old\n")
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)
        (self.src / "hooks" / "old.py").unlink()
        self._live({"hooks": {"PreToolUse": [
            {"matcher": "Edit|Write|MultiEdit",
             "hooks": [{"type": "command", "command": "python3 /else/.claude/hooks/old.py"}]},
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /else/.claude/hooks/h.py"},
                                          {"type": "command", "command": "echo mine"}]},
        ]}})
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        self.assertEqual(self._commands(), [self.NEW_CMD, "echo mine"])
        self.assertEqual({g["matcher"] for g in self._settings()["hooks"]["PreToolUse"]}, {"Bash"})

    def test_second_update_is_byte_identical(self):
        self._update_with_live_group(["python3 /else/.claude/hooks/h.py", "echo mine"])
        first = (self.target / "settings.json").read_bytes()
        self.assertEqual(self.run_cli(self.pack, "update"), installer.EXIT_OK)
        self.assertEqual((self.target / "settings.json").read_bytes(), first)

    def test_lookalikes_and_users_own_hooks_are_kept(self):
        kept = [
            "python3 /x/.claude/hooks/h.py.bak",
            "python3 /x/my.claude/hooks/h.py",
            "python3 /x/.claude/hooks/users-own.py",
            "python3 relative/.claude/hooks/h.py",
            "python3 ~/.claude/hooks/h.py",
            f"python3 {self.home}/.claude/hooks/h.py",
        ]
        commands = self._update_with_live_group(kept)
        self.assertEqual(commands, [self.NEW_CMD, *kept])

    def test_global_pack_does_not_claim_other_roots(self):
        self.pack = self.make_pack(settings_fragment="settings-fragment.json")
        other = ["python3 /else/.claude/hooks/h.py", 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/h.py"']
        self.assertEqual(self._update_with_live_group(other), [self.NEW_CMD, *other])


OLD_HOOKS = ("commit-msg-convention.py", "git-destructive-blocker.py", "pr-base-checker.py",
             "protected-branch-edit-guard.py")


def _command_hook(command: str) -> dict:
    return {"type": "command", "command": command}


def _group(*commands: str) -> dict:
    return {"matcher": "Bash", "hooks": [_command_hook(c) for c in commands]}


class ProjectHomeBase(SettingsBase):
    """A project-shaped target (with a space) and a HOME of its own."""

    def setUp(self) -> None:
        super().setUp()
        self.target = self.root / "my proj" / ".claude"
        self.home = self.root / "home"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_out(self, pack: Pack, action: str, **kwargs) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.assertEqual(self.run_cli(pack, action, **kwargs), installer.EXIT_OK, buf.getvalue())
        return buf.getvalue()


class RealFragmentOwnershipTest(ProjectHomeBase):
    """The real pack over old wiring: none of ours is left, the user's hooks stay."""

    def _old_wiring(self) -> dict:
        resolved = self.target.resolve()
        commands = [f"python3 {form}" for name in OLD_HOOKS for form in (
            f"'{resolved}/hooks/{name}'",  # __TARGET__ form
            f"/else/clone/.claude/hooks/{name}",
            f'"${{CLAUDE_PROJECT_DIR}}/.claude/hooks/{name}"',
        )]
        self.kept = [f"python3 {self.home}/.claude/hooks/git-destructive-blocker.py", "echo mine"]
        return {"hooks": {event: [_group(*commands, *self.kept)] for event in ("PreToolUse", "PostToolUse")}}

    def _check(self) -> None:
        import install
        self._live(self._old_wiring())

        def update() -> bytes:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    installer.main(install.PACK, ["update", "--target", str(self.target), "--no-git-hooks"]),
                    installer.EXIT_OK)
            return (self.target / "settings.json").read_bytes()

        first = update()
        self.assertEqual(self._settings()["hooks"],
                         {event: [_group(*self.kept)] for event in ("PreToolUse", "PostToolUse")})
        self.assertEqual(update(), first)

    def test_without_a_manifest(self):
        self._check()

    def test_with_the_manifest_and_files_of_the_old_release(self):
        import install
        for name in OLD_HOOKS:
            _write(self.src / "hooks" / name, "old\n")
        old = self.make_pack(name=install.PACK.name, kind="project")
        self.run_out(old, "install")
        self._check()
        self.assertFalse((self.target / "hooks").exists())


class RetiredHooksTest(ProjectHomeBase):
    """The pack ships no hooks any more: old entries must not outlive their files."""

    VAR = 'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/old.py"'

    def setUp(self) -> None:
        super().setUp()
        self._fragment({"permissions": {"allow": ["x"]}})
        self.pack = self.make_pack(kind="project", settings_fragment="settings-fragment.json",
                                   managed_paths=["rules"], retired_hooks=["hooks/old.py"])

    def _old_release(self) -> None:
        """Install a release that shipped and wired hooks/h.py."""
        _write(self.src / "settings-fragment.json", json.dumps(
            {"hooks": {"PreToolUse": [_group('python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/h.py"')]}}))
        self.run_out(self.make_pack(kind="project", settings_fragment="settings-fragment.json"), "install")
        self._fragment({"permissions": {"allow": ["x"]}})

    def test_events_and_hooks_key_go_only_when_the_removal_emptied_them(self):
        self._live({"hooks": {"PreToolUse": [_group(self.VAR)], "PostToolUse": [], "Stop": []}})
        self.run_out(self.pack, "update")
        self.assertEqual(self._settings()["hooks"], {"PostToolUse": [], "Stop": []})
        self._live({"hooks": {"PreToolUse": [_group(self.VAR)]}})
        self.run_out(self.pack, "update")
        self.assertNotIn("hooks", self._settings())

    def test_users_empty_or_unrelated_hooks_stay_exactly(self):
        for hooks in ({}, {"PreToolUse": []}, {"PreToolUse": [{"matcher": "X", "hooks": []}, _group("echo u")]}):
            with self.subTest(hooks=hooks):
                self._live({"hooks": hooks})
                self.run_out(self.pack, "update")
                self.assertEqual(self._settings()["hooks"], hooks)

    def test_dry_run_lists_the_removal_and_writes_nothing(self):
        self._live({"hooks": {"PreToolUse": [_group(self.VAR)]}})
        raw = (self.target / "settings.json").read_bytes()
        out = self.run_out(self.pack, "update", dry_run=True)
        self.assertIn("hook entries to remove (1)", out)
        self.assertEqual((self.target / "settings.json").read_bytes(), raw)

    def test_global_pack_does_not_claim_other_roots(self):
        pack = self.make_pack(settings_fragment="settings-fragment.json", retired_hooks=["hooks/old.py"])
        hooks = {"PreToolUse": [_group(self.VAR, "python3 /else/.claude/hooks/old.py")]}
        self._live({"hooks": hooks})
        self.run_out(pack, "update")
        self.assertEqual(self._settings()["hooks"], hooks)

    def test_modified_old_hook_file_stays_but_its_entry_goes(self):
        self._old_release()
        _write(self.target / "hooks" / "h.py", "edited\n")
        out = self.run_out(self.pack, "update")
        self.assertEqual((self.target / "hooks" / "h.py").read_text(encoding="utf-8"), "edited\n")
        self.assertNotIn("hooks", self._settings())
        self.assertIn("hooks/h.py is modified and stays on disk", out)

    def test_uninstall_removes_a_retired_entry_the_manifest_does_not_know(self):
        self.run_out(self.pack, "install")
        self._live({"hooks": {"PreToolUse": [_group(self.VAR, "echo u")]}})
        self.run_out(self.pack, "uninstall")
        self.assertEqual(self._settings()["hooks"], {"PreToolUse": [_group("echo u")]})

    def test_uninstall_keeps_the_entry_of_a_modified_retired_file_that_stays(self):
        pack = self.make_pack(kind="project", settings_fragment="settings-fragment.json",
                              retired_hooks=["hooks/h.py"])
        self.run_out(pack, "install")
        _write(self.target / "hooks" / "h.py", "edited\n")
        hooks = {"PreToolUse": [_group('python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/h.py"')]}
        self._live({"hooks": hooks})
        self.run_out(pack, "uninstall")
        self.assertEqual(self._settings()["hooks"], hooks)

    def test_uninstall_without_a_manifest_stays_not_installed(self):
        self._live({"hooks": {"PreToolUse": [_group(self.VAR)]}})
        raw = (self.target / "settings.json").read_bytes()
        self.assertIn("not installed", self.run_out(self.pack, "uninstall"))
        self.assertEqual((self.target / "settings.json").read_bytes(), raw)


class UninstallHookEntriesTest(SettingsBase):
    """uninstall must not leave hook entries that point at files it removed."""

    def setUp(self) -> None:
        super().setUp()
        self.target = self.root / "my proj" / ".claude"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.root / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        _write(self.src / "hooks" / "k.py", "k\n")

        def group(matcher, name):
            command = f'python3 "${{CLAUDE_PROJECT_DIR}}/.claude/hooks/{name}"'
            return {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}

        self._fragment({"hooks": {"PreToolUse": [group("Bash", "h.py")], "PostToolUse": [group("Edit", "k.py")]}})
        self.pack = self.make_pack(kind="project", settings_fragment="settings-fragment.json")
        self.assertEqual(self.run_cli(self.pack, "install"), installer.EXIT_OK)

    def _user_settings(self) -> dict:
        """The installed settings plus the user's own keys and hooks."""
        s = self._settings()
        s["env"] = {"A": "1"}
        s["permissions"] = {"allow": ["mine"]}
        s["enabledPlugins"] = {"p@m": True}
        s["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "echo in-our-group"})
        s["hooks"]["PreToolUse"].append({"matcher": "X", "hooks": []})
        s["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "echo stop"}]}]
        self._live(s)
        return s

    def _uninstall(self, **kwargs) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.assertEqual(self.run_cli(self.pack, "uninstall", **kwargs), installer.EXIT_OK)
        return buf.getvalue()

    def _backups(self) -> list:
        return [p.read_bytes() for p in (self.target / self.pack.backup_root_name).rglob("settings.json")]

    def test_only_our_entries_are_removed_and_settings_is_backed_up(self):
        before = self._user_settings()
        raw = (self.target / "settings.json").read_bytes()
        self._uninstall()
        expected = dict(before, hooks={
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo in-our-group"}]},
                {"matcher": "X", "hooks": []},
            ],
            "Stop": before["hooks"]["Stop"],
        })
        self.assertEqual(self._settings(), expected)
        self.assertEqual(self._backups(), [raw])

    def test_hooks_key_goes_when_nothing_is_left(self):
        self._uninstall()
        self.assertNotIn("hooks", self._settings())

    def test_kept_modified_file_keeps_its_entry_unless_forced(self):
        _write(self.target / "hooks" / "k.py", "edited\n")
        self._uninstall()
        self.assertEqual(list(self._settings()["hooks"]), ["PostToolUse"])

    def test_force_removes_the_modified_file_and_its_entry(self):
        _write(self.target / "hooks" / "k.py", "edited\n")
        self._uninstall(force=True)
        self.assertNotIn("hooks", self._settings())

    def test_already_missing_file_loses_its_entry(self):
        (self.target / "hooks" / "k.py").unlink()
        self._uninstall()
        self.assertNotIn("hooks", self._settings())

    def test_dry_run_names_the_entries_and_writes_nothing(self):
        raw = (self.target / "settings.json").read_bytes()
        out = self._uninstall(dry_run=True)
        self.assertIn(".claude/hooks/h.py", out)
        self.assertIn(".claude/hooks/k.py", out)
        self.assertEqual((self.target / "settings.json").read_bytes(), raw)
        self.assertEqual(self._backups(), [])
        self.assertTrue((self.target / "hooks" / "h.py").exists())

    def test_invalid_json_aborts_before_anything_is_deleted(self):
        _write(self.target / "settings.json", "{ nope")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.assertEqual(self.run_cli(self.pack, "uninstall"), installer.EXIT_CONFLICT)
        self.assertIn("not valid JSON", buf.getvalue())
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), "{ nope")
        self.assertTrue((self.target / "hooks" / "h.py").exists())
        self.assertTrue((self.target / self.pack.manifest_name).exists())

    def test_nothing_owned_means_no_write(self):
        raw = '{"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}'
        _write(self.target / "settings.json", raw)
        self._uninstall()
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), raw)
        self.assertEqual(self._backups(), [])

    def test_missing_settings_is_not_created(self):
        (self.target / "settings.json").unlink()
        self._uninstall()
        self.assertFalse((self.target / "settings.json").exists())

    def test_settings_is_edited_before_any_hook_file_is_unlinked(self):
        with mock.patch.object(Path, "unlink", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError), contextlib.redirect_stdout(io.StringIO()):
                self.run_cli(self.pack, "uninstall")
        self.assertNotIn("hooks", self._settings())


WIRED = 'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/h.py"'


class RetiringReleaseBase(ProjectHomeBase):
    """An installed release that wired hooks/h.py, and a new one that retires it."""

    def setUp(self) -> None:
        super().setUp()
        self._fragment({"hooks": {"PreToolUse": [_group(WIRED)]}})
        self.run_out(self.make_pack(kind="project", settings_fragment="settings-fragment.json"), "install")
        (self.src / "hooks" / "h.py").unlink()
        _write(self.src / "rules" / "a.md", "rule a v2\n")
        self._fragment({"permissions": {"allow": ["x"]}})
        self.pack = self.make_pack(kind="project", settings_fragment="settings-fragment.json",
                                   retired_hooks=["hooks/h.py"])

    def snapshot(self) -> dict:
        return {p.relative_to(self.target).as_posix(): p.read_bytes()
                for p in sorted(self.target.rglob("*")) if p.is_file()}

    def run_code(self, action: str, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = self.run_cli(self.pack, action, **kwargs)
        return code, buf.getvalue()

    def assertAborts(self, **kwargs) -> None:
        before = self.snapshot()
        for action in ("update", "uninstall"):
            for dry_run in (False, True):
                with self.subTest(action=action, dry_run=dry_run):
                    code, out = self.run_code(action, dry_run=dry_run, **kwargs)
                    self.assertEqual(code, installer.EXIT_CONFLICT, out)
                    self.assertIn("settings.json", out)
                    self.assertEqual(self.snapshot(), before)


class SettingsPreflightTest(RetiringReleaseBase):
    def _settings_text(self, text: str) -> None:
        (self.target / "settings.json").write_text(text, encoding="utf-8")

    def test_symlink_to_outside_the_target(self):
        outside = self.root / "outside.json"
        shutil.move(self.target / "settings.json", outside)
        (self.target / "settings.json").symlink_to(outside)
        before = outside.read_bytes()
        self.assertAborts()
        self.assertEqual(outside.read_bytes(), before)

    def test_read_only(self):
        (self.target / "settings.json").chmod(0o444)
        self.addCleanup((self.target / "settings.json").chmod, 0o644)
        self.assertAborts()

    def test_unusable_contents(self):
        wired = json.dumps({"hooks": {"PreToolUse": [_group(WIRED)]}})
        for text in (
            "\ufeff" + wired,
            "// comment\n" + wired,
            "[]",
            '{"hooks": []}',
            '{"hooks": {"PreToolUse": {"matcher": "Bash"}}}',
            '{"permissions": []}',
            '{"permissions": {"allow": "Bash(ls)"}}',
            '{"permissions": {"deny": [{}]}}',
            '{"env": ["a"]}',
            '{"enabledPlugins": "x"}',
        ):
            with self.subTest(text=text):
                self._settings_text(text)
                self.assertAborts()

    def test_null_values_can_be_merged(self):
        self._settings_text('{"permissions": null, "hooks": null, "env": null, "model": "m"}')
        code, out = self.run_code("update")
        self.assertEqual(code, installer.EXIT_OK, out)
        self.assertEqual(self._settings()["model"], "m")

    def test_manifest_entry_escaping_the_target(self):
        (self.root / "my proj" / "evil").write_text("mine\n", encoding="utf-8")
        path = self.target / self.pack.manifest_name
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["files"]["../evil"] = "0" * 64
        path.write_text(json.dumps(manifest), encoding="utf-8")
        before = self.snapshot()
        code, out = self.run_code("update", force=True)
        self.assertEqual(code, installer.EXIT_CONFLICT, out)
        self.assertIn("../evil", out)
        self.assertEqual(self.snapshot(), before)

    def test_failed_uninstall_leaves_the_git_hooks(self):
        self.pack = self.make_pack(kind="project", git_hooks_source="rules/a.md")
        self._settings_text("{ nope")
        with mock.patch.object(installer, "_git_hooks_uninstall") as git_uninstall:
            self.assertEqual(self.run_code("uninstall")[0], installer.EXIT_CONFLICT)
        git_uninstall.assert_not_called()


class SettingsFirstOrderTest(RetiringReleaseBase):
    def _assert_repaired(self) -> None:
        code, out = self.run_code("update")
        self.assertEqual(code, installer.EXIT_OK, out)
        self.assertFalse((self.target / "hooks" / "h.py").exists())
        self.assertEqual((self.target / "rules" / "a.md").read_text(encoding="utf-8"), "rule a v2\n")
        self.assertNotIn("hooks", self._settings())

    def test_failed_settings_write_removes_and_replaces_nothing(self):
        _write(self.src / "rules" / "new.md", "new\n")
        seen = {}

        def boom(*args, **kwargs):
            seen["new"] = (self.target / "rules" / "new.md").exists()  # additions land before the merge
            raise OSError("disk full")

        with mock.patch.object(installer, "merge_settings", side_effect=boom):
            self.assertEqual(self.run_code("update")[0], installer.EXIT_APPLY_ERROR)
        self.assertTrue(seen["new"])
        self.assertTrue((self.target / "hooks" / "h.py").exists())
        self.assertEqual((self.target / "rules" / "a.md").read_text(encoding="utf-8"), "rule a v1\n")
        self._assert_repaired()

    def test_failure_right_after_the_merge_is_repaired_by_a_rerun(self):
        with mock.patch.object(Path, "unlink", side_effect=OSError("interrupted")):
            self.assertEqual(self.run_code("update")[0], installer.EXIT_APPLY_ERROR)
        self.assertNotIn("hooks", self._settings())  # no entry is left for a file about to go
        self.assertTrue((self.target / "hooks" / "h.py").exists())
        self._assert_repaired()


class LeftoverHookWarningTest(RetiringReleaseBase):
    """Hand-written spellings are not removed, but the user is told they will block."""

    BLOCKING = ['cd "$CLAUDE_PROJECT_DIR" && python3 .claude/hooks/h.py',
                "bash -c 'python3 .claude/hooks/h.py'"]

    def _wire(self, commands) -> None:
        self._live({"hooks": {"PreToolUse": [_group(*commands)], "PostToolUse": [_group(*commands)]}})

    def test_warns_for_each_remaining_command_also_in_dry_run(self):
        self._wire(self.BLOCKING)
        for dry_run in (True, False):
            code, out = self.run_code("update", dry_run=dry_run)
            self.assertEqual(code, installer.EXIT_OK, out)
            for command in self.BLOCKING:
                for event in ("PreToolUse", "PostToolUse"):
                    self.assertIn(f"warning: {event} hook will block tool calls", out)
                self.assertEqual(out.count(f"remove it by hand: {command}"), 2, out)
        self.assertEqual(self._settings()["hooks"]["PreToolUse"], [_group(*self.BLOCKING)])

    def test_no_warning_for_home_paths_or_lookalikes(self):
        self._wire(["python3 ~/.claude/hooks/h.py", 'python3 "$HOME"/.claude/hooks/h.py',
                    "cd x && python3 ${HOME}/.claude/hooks/h.py", f"bash -c 'python3 {self.home}/.claude/hooks/h.py'",
                    "python3 .claude/hooks/h.py.bak", "python3 my.claude/hooks/h.py"])
        self.assertNotIn("will block", self.run_code("update")[1])

    def test_no_warning_while_the_file_stays(self):
        _write(self.target / "hooks" / "h.py", "edited\n")
        self._wire(self.BLOCKING)
        self.assertNotIn("will block", self.run_code("update")[1])


class PruneRetiredFoldersTest(InstallerTestBase):
    """Folders of files that left the pack go away, even when no longer in managed_paths."""

    def setUp(self) -> None:
        super().setUp()
        for rel in ("commands/c.md", "docs/adr/d.md", "workflows/w.js"):
            _write(self.src / rel, "x\n")
        self.old = self.make_pack(managed_paths=["rules", "hooks", "commands", "docs", "workflows"])
        self.assertEqual(self.run_cli(self.old, "install"), installer.EXIT_OK)
        _write(self.target / "workflows" / "user.js", "mine\n")

    def _assert_pruned(self) -> None:
        self.assertFalse((self.target / "commands").exists())
        self.assertFalse((self.target / "docs").exists())
        self.assertEqual([p.name for p in (self.target / "workflows").iterdir()], ["user.js"])

    def test_update_prunes_emptied_folders(self):
        self.assertEqual(self.run_cli(self.make_pack(), "update"), installer.EXIT_OK)
        self._assert_pruned()

    def test_uninstall_prunes_emptied_folders(self):
        self.assertEqual(self.run_cli(self.make_pack(), "uninstall"), installer.EXIT_OK)
        self._assert_pruned()

    def test_bad_manifest_entries_never_prune_outside_target(self):
        outside = self.root / "evil" / "empty"
        outside.mkdir(parents=True)
        installer._prune_empty_dirs(
            self.make_pack(), self.target,
            ["../evil/x", f"{self.root}/evil/x", "..", "./a.md", "commands/../../evil/x"])
        self.assertTrue(outside.is_dir())
        self.assertTrue(self.target.is_dir())


if __name__ == "__main__":
    unittest.main()
