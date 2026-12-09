#!/usr/bin/env python3
"""Unit tests for memory-inventory/scripts/inventory.py."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import inventory  # noqa: E402


class TestInventory(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.mem_dir = self.root / "memory"
        self.mem_dir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                code = inventory.main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return code, out_buf.getvalue(), err_buf.getvalue()

    def test_parse_markdown_nested_metadata_and_multiline_description(self) -> None:
        p1 = self.mem_dir / "nested.md"
        p1.write_text(
            '---\n'
            'name: nested\n'
            'description: "quoted: \\"value\\""\n'
            'metadata:\n'
            '  node_type: memory\n'
            '  type: feedback\n'
            '  modified: 2026-11-22T11:20:19.384Z\n'
            '---\n'
            'Body line\n',
            encoding="utf-8",
        )
        fm1, body1 = inventory.parse_markdown(p1)
        self.assertEqual(fm1["name"], "nested")
        self.assertEqual(fm1["description"], 'quoted: "value"')
        self.assertEqual(fm1["type"], "feedback")
        self.assertEqual(fm1["modified"], "2026-11-22T11:20:19.384Z")
        self.assertEqual(body1.strip(), "Body line")

        p2 = self.mem_dir / "multi.md"
        p2.write_text(
            "---\n"
            "name: multi\n"
            "description: >-\n"
            "  first line\n"
            "  type: must_not_override\n"
            "  name: must_not_override\n"
            "type: project\n"
            "---\n"
            "Multi body\n",
            encoding="utf-8",
        )
        fm2, _ = inventory.parse_markdown(p2)
        self.assertEqual(fm2["name"], "multi")
        self.assertEqual(fm2["type"], "project")
        self.assertIn("type: must_not_override", fm2["description"])

    def test_strip_code_unmatched_backtick_does_not_swallow_across_lines(self) -> None:
        raw = "line 1 with unmatched ` backtick\nline 2 [[target_a]]\nline 3 with `inline` span\n"
        cleaned = inventory.strip_code(raw)
        self.assertIn("[[target_a]]", cleaned)
        self.assertNotIn("inline", cleaned)

    def test_measure_links_anchors_code_spans_duplicates_and_hooks(self) -> None:
        (self.mem_dir / "a.md").write_text(
            "---\nname: a\ntype: project\n---\nLine 1\nLine 2\n",
            encoding="utf-8",
        )
        (self.mem_dir / "b.md").write_text(
            "---\nname: shared_name\ntype: feedback\n---\nSee [[a]] and [[2026-12-08]] and [[missing_note]]\n",
            encoding="utf-8",
        )
        (self.mem_dir / "c.md").write_text(
            "---\nname: shared_name\ntype: user\n---\nBody\n",
            encoding="utf-8",
        )
        arch = self.mem_dir / "_archive"
        arch.mkdir()
        (arch / "old.md").write_text("archived\n", encoding="utf-8")

        long_desc = "あ" * 155
        (self.mem_dir / "MEMORY.md").write_text(
            "# MEMORY\n\n"
            "- [`a` topic](./a.md) — relative dot-slash with backtick in title\n"
            f"  * [b topic](b.md#details) — {long_desc}\n"
            "- [c topic](c.md) — short\n"
            "- [archived](_archive/old.md) — should be flagged outside root\n"
            "Example template: `- [Fake](fake.md)`\n"
            "```markdown\n"
            "- [FenceFake](fence_fake.md) — " + ("い" * 180) + "\n"
            "```\n",
            encoding="utf-8",
        )

        code, out, err = self._run_main(["measure", "--mem-dir", str(self.mem_dir)])
        self.assertEqual(code, 0, err)
        self.assertIn("--- 孤児ファイル (MEMORY.md 未掲載) (0) ---", out)
        self.assertIn("--- name 重複 (1) ---", out)
        self.assertIn("shared_name (b.md, c.md)", out)
        self.assertIn("--- リンク切れ (MEMORY.md) (1) ---", out)
        self.assertIn("_archive/old.md (memory直下外)", out)
        self.assertNotIn("fake.md", out)
        self.assertNotIn("fence_fake.md", out)
        self.assertIn("--- 未解決 [[ ]] (1) ---", out)
        self.assertIn("missing_note", out)
        self.assertIn("--- 150字超のフック行 (1) ---", out)
        self.assertIn("L4 (", out)

    def test_backup_permissions_and_recursion_guard(self) -> None:
        (self.mem_dir / "MEMORY.md").write_text("# MEMORY\n", encoding="utf-8")
        dest_dir = self.root / "backups"
        dest_dir.mkdir()

        # Reject --dest-dir inside mem_dir
        inside = self.mem_dir / "_archive"
        inside.mkdir()
        code_bad, _, err_bad = self._run_main(
            ["backup", "--mem-dir", str(self.mem_dir), "--dest-dir", str(inside)]
        )
        self.assertEqual(code_bad, 1)
        self.assertIn("must not be inside memory directory", err_bad)

        # Normal backup sets 0700
        code_ok, out_ok, err_ok = self._run_main(
            ["backup", "--mem-dir", str(self.mem_dir), "--dest-dir", str(dest_dir)]
        )
        self.assertEqual(code_ok, 0, err_ok)
        backup_line = next(ln for ln in out_ok.splitlines() if ln.startswith("BACKUP="))
        backup_path = Path(backup_line.split("=", 1)[1])
        self.assertTrue(backup_path.is_dir())
        mode = stat.S_IMODE(backup_path.stat().st_mode)
        self.assertEqual(mode, 0o700)

    def test_archive_atomic_validation_and_collision_safe(self) -> None:
        (self.mem_dir / "MEMORY.md").write_text("# MEMORY\n", encoding="utf-8")
        (self.mem_dir / "t1.md").write_text("one\n", encoding="utf-8")

        # Invalid target aborts before moving valid t1.md
        for bad in ("MEMORY.md", ".inventory-state.md", "../outside.md", "missing.md"):
            code, _, _ = self._run_main(["archive", "--mem-dir", str(self.mem_dir), "t1.md", bad])
            self.assertEqual(code, 1)
            self.assertTrue((self.mem_dir / "t1.md").is_file())

        # Valid archive + second archive with same filename does not overwrite
        code1, _, err1 = self._run_main(["archive", "--mem-dir", str(self.mem_dir), "t1.md", "t1.md"])
        self.assertEqual(code1, 0, err1)
        self.assertTrue((self.mem_dir / "_archive" / "t1.md").is_file())

        (self.mem_dir / "t1.md").write_text("two\n", encoding="utf-8")
        code2, _, err2 = self._run_main(["archive", "--mem-dir", str(self.mem_dir), "t1.md"])
        self.assertEqual(code2, 0, err2)
        archived = list((self.mem_dir / "_archive").glob("t1*.md"))
        self.assertEqual(len(archived), 2)
        self.assertEqual((self.mem_dir / "_archive" / "t1.md").read_text(encoding="utf-8"), "one\n")

    def test_resolve_mem_dir_symlink_fallback_and_worktree_hint(self) -> None:
        fake_claude = self.root / "fake_claude"
        real_repo = self.root / "real_repo"
        real_repo.mkdir()
        link_repo = self.root / "link_repo"
        os.symlink(real_repo, link_repo)

        # Memory created under logical symlink path
        logical_mem = fake_claude / "projects" / inventory.encode_project_path(str(link_repo)) / "memory"
        logical_mem.mkdir(parents=True)
        resolved = inventory.resolve_mem_dir(None, str(link_repo), claude_home=fake_claude)
        self.assertEqual(resolved, logical_mem)

        # Linked git worktree points user to main repo memory when worktree has none
        main_repo = self.root / "git_main"
        main_repo.mkdir()
        subprocess.run(["git", "-C", str(main_repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(main_repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(main_repo), "config", "user.name", "T"], check=True)
        (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(main_repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(main_repo), "commit", "-q", "-m", "init"], check=True)

        wt_repo = self.root / "git_wt"
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "add", "-q", "-b", "wt-branch", str(wt_repo)],
            check=True,
        )
        main_mem = fake_claude / "projects" / inventory.encode_project_path(str(main_repo.resolve())) / "memory"
        main_mem.mkdir(parents=True)

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            with self.assertRaises(SystemExit):
                inventory.resolve_mem_dir(None, str(wt_repo), claude_home=fake_claude)
        self.assertIn("linked worktree detected", err_buf.getvalue())
        self.assertIn(str(main_repo.resolve()), err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
