"""templates/check/check.sh を、一時 git リポジトリの中で実際に動かして確かめる。"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "check" / "check.sh"
NOT_WRITTEN = "検査の命令がまだ書かれていません"
CHANGED = "【要確認】"
UNCHANGED = "要件定義書と基本設計書は変わっていません。"
PASSED = "検査はすべて通りました。"


def with_checks(*commands):
    """型の run_checks の中身だけを commands に差し替えた本文を返す。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    head, rest = text.split("run_checks() {\n", 1)
    _, tail = rest.split("\n}\n", 1)
    body = "".join(f"  {c}\n" for c in commands)
    return f"{head}run_checks() {{\n{body}}}\n{tail}"


class CheckTemplateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        # 呼び出し元の GIT_* / BASE_REF / GITHUB_STEP_SUMMARY と git 設定を持ち込まない
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "LC_ALL": "en_US.UTF-8",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        self.git("init", "-q", "-b", "main")
        self.write("docs/requirements.md", "承認: 未\n")
        self.write("docs/basic-design/overview.md", "承認: 未\n")
        self.write("src/app.txt", "v1\n")
        self.commit("base")
        self.git("switch", "-q", "-c", "feature/x")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_check(self, text=None, **env):
        # スクリプトはリポジトリの外に置く（未追跡ファイルとして混ざらないように）
        script = self.root / "check.sh"
        script.write_text(with_checks("true") if text is None else text, encoding="utf-8")
        return subprocess.run(
            ["bash", str(script)], cwd=self.repo, env={**self.env, **env},
            capture_output=True, text=True, encoding="utf-8",
        )

    def assert_passed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(PASSED, result.stdout)

    def test_untouched_template_fails_with_its_message(self):
        result = self.run_check(TEMPLATE.read_text(encoding="utf-8"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(NOT_WRITTEN, result.stderr)
        self.assertNotIn(PASSED, result.stdout)

    def test_passes_when_checks_succeed(self):
        self.assert_passed(self.run_check())

    def test_first_failing_command_stops_the_run(self):
        marker = self.root / "second-ran"
        result = self.run_check(with_checks("false", f"touch '{marker}'"))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertNotIn(PASSED, result.stdout)

    def test_reports_changed_requirements(self):
        self.write("docs/requirements.md", "承認: 未\n追記\n")
        self.commit("change requirements")
        result = self.run_check()
        self.assert_passed(result)
        self.assertIn(CHANGED, result.stdout)
        self.assertIn("- docs/requirements.md", result.stdout)

    def test_reports_new_untracked_file(self):
        self.write("docs/basic-design/new.md", "x\n")
        result = self.run_check()
        self.assert_passed(result)
        self.assertIn("- docs/basic-design/new.md", result.stdout)

    def test_reports_japanese_file_name(self):
        # 濁点のない名前にする（macOS の Unicode 正規化の影響を受けないように）
        self.write("docs/basic-design/画面.md", "x\n")
        self.commit("add screen")
        result = self.run_check()
        self.assert_passed(result)
        self.assertIn("- docs/basic-design/画面.md", result.stdout)

    def test_says_unchanged_when_only_other_files_changed(self):
        self.write("src/app.txt", "v2\n")
        self.commit("change code")
        result = self.run_check()
        self.assert_passed(result)
        self.assertIn(UNCHANGED, result.stdout)
        self.assertNotIn(CHANGED, result.stdout)

    def test_fails_when_no_base_is_found(self):
        self.git("branch", "-q", "-D", "main")
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BASE_REF", result.stderr)
        self.assertNotIn(PASSED, result.stdout)

    def test_fails_when_base_ref_does_not_exist(self):
        result = self.run_check(BASE_REF="origin/nothing")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(PASSED, result.stdout)

    def test_fails_when_the_comparison_itself_fails(self):
        # 比べる元の docs の中身を壊すと git diff が失敗する。「変わっていません」と言って通ってはいけない
        tree = subprocess.run(
            ["git", "rev-parse", "main:docs"], cwd=self.repo, env=self.env,
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.write("docs/requirements.md", "承認: 未\n追記\n")
        self.commit("change requirements")
        (self.repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(UNCHANGED, result.stdout)
        self.assertNotIn(PASSED, result.stdout)

    def test_honours_base_ref(self):
        self.write("docs/requirements.md", "承認: 未\n追記\n")
        self.commit("change requirements")
        self.git("branch", "-q", "other-base")
        # main との比較では「変わった」、other-base との比較では「変わっていない」
        self.assertIn(CHANGED, self.run_check().stdout)
        result = self.run_check(BASE_REF="other-base")
        self.assert_passed(result)
        self.assertIn(UNCHANGED, result.stdout)

    def test_origin_head_is_looked_at_first(self):
        self.write("docs/requirements.md", "承認: 未\n追記\n")
        self.commit("change requirements")
        # main と比べれば「変わった」。origin の既定ブランチ（ここでは trunk）と比べれば「変わっていない」
        self.git("update-ref", "refs/remotes/origin/trunk", "HEAD")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        result = self.run_check()
        self.assert_passed(result)
        self.assertIn(UNCHANGED, result.stdout)

    def test_writes_report_to_step_summary(self):
        self.write("docs/requirements.md", "承認: 未\n追記\n")
        summary = self.root / "summary.md"
        result = self.run_check(GITHUB_STEP_SUMMARY=str(summary))
        self.assert_passed(result)
        written = summary.read_text(encoding="utf-8")
        self.assertIn(CHANGED, written)
        self.assertIn("- docs/requirements.md", written)


if __name__ == "__main__":
    unittest.main()
