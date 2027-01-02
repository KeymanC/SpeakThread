# -*- coding: utf-8 -*-
"""R10-WP5（§6.1/§6.4）发布数据卫生回归。

契约：
  ① .gitignore 排除用户运行数据目录与 users.json，但保留 .gitkeep / README.md；
  ② Git 索引不再跟踪 data/users/u_*/* 与 users.json（非 Git 仓库时整体 skip）；
  ③ data/users/README.md 与 .gitkeep 在位；
  ④ tools/check_version_consistency.py 在位且能独立运行通过。
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _git(*args):
    return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class TestReleaseHygieneR10(unittest.TestCase):

    def test_gitignore_excludes_runtime_user_data(self):
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("/data/users/*/", gi)
        self.assertIn("/data/users/*.json", gi)
        self.assertIn("!/data/users/.gitkeep", gi)
        self.assertIn("!/data/users/README.md", gi)

    def test_index_does_not_track_user_data(self):
        if not (ROOT / ".git").exists():
            self.skipTest("非 Git 仓库（解压包/拷贝分发场景）")
        r = _git("ls-files", "data/users")
        self.assertEqual(r.returncode, 0, r.stderr)
        tracked = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        bad = [f for f in tracked
               if "/u_" in f.replace("\\", "/") or f.endswith("users.json")]
        self.assertEqual(bad, [], f"Git 索引仍跟踪运行用户数据：{bad}")

    def test_users_dir_docs_and_gitkeep_in_place(self):
        self.assertTrue((ROOT / "data" / "users" / "README.md").is_file())
        self.assertTrue((ROOT / "data" / "users" / ".gitkeep").is_file())

    def test_version_consistency_checker_exists_and_passes(self):
        script = ROOT / "tools" / "check_version_consistency.py"
        self.assertTrue(script.is_file())
        r = subprocess.run([sys.executable, str(script)], cwd=str(ROOT),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
