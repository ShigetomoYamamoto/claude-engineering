#!/usr/bin/env python3
"""止める hook に共通の契約: 理由は stderr に書く(stdlib unittest・依存追加なし)。

実行: python3 -m unittest hooks/test_block_reason_stderr.py
      (または python3 hooks/test_block_reason_stderr.py)

exit 2 のとき Claude に届くのは stderr だけ。stdout に書くと、止まりはするが
「No stderr output」とだけ表示され、なぜ止まったか・次に何をすべきかが伝わらない。
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.dirname(os.path.abspath(__file__))
BLOCKERS = ("git-destructive-blocker.py", "pr-base-checker.py", "commit-msg-convention.py", "protected-branch-edit-guard.py")


class BlockReasonStderrTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = os.path.realpath(tempfile.mkdtemp(prefix="block-reason-"))
        cls.addClassCleanup(shutil.rmtree, cls.repo)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
        subprocess.run(git + ["init", "-q", "-b", "main"], cwd=cls.repo, check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "init"], cwd=cls.repo, check=True)

    def test_reason_is_on_stderr(self):
        cases = [("git-destructive-blocker.py", {"command": c}) for c in (
            'git commit --no-verify -m "fix: x"', 'git commit -m "fix: x"', "git push origin --delete main", "git push",
            "git push --force origin main", "git clean -fd", "git checkout .")]
        cases += [("pr-base-checker.py", {"command": c}) for c in ("gh pr create --title t", "gh pr create --base main --title t")]
        cases += [("commit-msg-convention.py", {"command": 'git commit -m "bad message"'}),
                  ("protected-branch-edit-guard.py", {"file_path": os.path.join(self.repo, "a.py")})]
        for hook, tool_input in cases:
            with self.subTest(hook=hook, **tool_input):
                r = subprocess.run([sys.executable, os.path.join(HOOKS, hook)], cwd=self.repo, capture_output=True, text=True,
                                   input=json.dumps({"tool_input": tool_input, "cwd": self.repo}))
                self.assertEqual(r.returncode, 2)
                self.assertRegex(r.stderr, r"^(?:🔴|⚠️)")
                self.assertEqual(r.stdout, "")

    def test_every_print_goes_to_stderr(self):
        for hook in BLOCKERS:
            with open(os.path.join(HOOKS, hook), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "print":
                    with self.subTest(hook=hook, line=node.lineno):
                        self.assertIn("sys.stderr", [ast.unparse(k.value) for k in node.keywords if k.arg == "file"])


if __name__ == "__main__":
    unittest.main()
