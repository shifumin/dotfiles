#!/usr/bin/env python3
"""Unit and integration tests for audit-public-repo scan.py (pre-push, allowlist, hooks)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "scan.py"
HOOKS_DIR = REPO_ROOT / ".config" / "git" / "hooks"

SPEC = importlib.util.spec_from_file_location("audit_scan", SCRIPT_PATH)
assert SPEC and SPEC.loader
scan = importlib.util.module_from_spec(SPEC)
sys.modules["audit_scan"] = scan
SPEC.loader.exec_module(scan)


def git(cwd: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env.update({
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@users.noreply.github.com",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@users.noreply.github.com",
    })
    if env:
        merged_env.update(env)
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged_env,
        check=check,
    )


class TestScanPrePushAndHooks(unittest.TestCase):
    def test_repo_scoped_allowlist_and_obsidian_bundle_entropy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allow_file = Path(td) / "allowlist.txt"
            allow_file.write_text(
                "# scoped rule\n"
                "repo:shifumin/my-vault path:.obsidian/plugins/tasknotes/data.json\n"
                "path:fixtures/allowed.txt\n",
                encoding="utf-8",
            )
            al_vault = scan.Allowlist.load(allow_file, repo_id="shifumin/my-vault")
            al_other = scan.Allowlist.load(allow_file, repo_id="shifumin/dotfiles")
            al_unknown = scan.Allowlist.load(allow_file, repo_id="")

            self.assertTrue(al_vault.matches_path(".obsidian/plugins/tasknotes/data.json"))
            self.assertFalse(al_other.matches_path(".obsidian/plugins/tasknotes/data.json"))
            self.assertFalse(al_unknown.matches_path(".obsidian/plugins/tasknotes/data.json"))
            self.assertTrue(al_other.matches_path("fixtures/allowed.txt"))

            repo_dir = Path(td) / "repo"
            git(Path(td), "init", "-b", "main", str(repo_dir))
            git(repo_dir, "remote", "add", "origin", "git@github.com:shifumin/my-vault.git")
            self.assertEqual(scan.resolve_repo_slug(repo_dir), "shifumin/my-vault")
            self.assertEqual(
                scan.resolve_repo_slug(repo_dir, remote_url="https://github.com/shifumin/dotfiles.git"),
                "shifumin/dotfiles",
            )

        self.assertTrue(scan.should_skip_entropy(".obsidian/plugins/tasknotes/main.js"))
        self.assertFalse(scan.should_skip_entropy(".obsidian/plugins/tasknotes/data.json"))
        self.assertFalse(scan.should_skip_entropy("src/main.js"))

    def test_pre_push_hook_end_to_end_and_local_hook_chaining(self) -> None:
        # Build fake GitHub token dynamically so this test file itself triggers zero secret scanners.
        fake_gh_token = "ghp_" + ("A1b2C3d4E5" * 3)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            remote_dir = base / "remote.git"
            work_dir = base / "work"
            home_dir = base / "home"
            home_dir.mkdir(parents=True)

            git(base, "init", "--bare", str(remote_dir))
            git(base, "init", "-b", "main", str(work_dir))
            git(work_dir, "remote", "add", "origin", str(remote_dir))
            git(work_dir, "config", "core.hooksPath", str(HOOKS_DIR))

            hook_env = {"HOME": str(home_dir)}

            # 1. Local pre-commit hook in .git/hooks/pre-commit must still run via _chain-local!
            marker = base / "local-pre-commit.ran"
            local_pre_commit = work_dir / ".git" / "hooks" / "pre-commit"
            local_pre_commit.write_text(
                f"#!/bin/sh\nprintf 'ok' > '{marker}'\n",
                encoding="utf-8",
            )
            local_pre_commit.chmod(0o755)

            (work_dir / "README.md").write_text("# clean initial commit\n", encoding="utf-8")
            git(work_dir, "add", "README.md")
            git(work_dir, "commit", "-m", "docs: initial clean commit", env=hook_env)
            self.assertTrue(marker.is_file(), "repo-local pre-commit hook should run through _chain-local")

            # 2. Local pre-push hook in .git/hooks/pre-push must also receive stdin and run first!
            push_stdin_log = base / "local-pre-push.stdin"
            local_pre_push = work_dir / ".git" / "hooks" / "pre-push"
            local_pre_push.write_text(
                f"#!/bin/sh\ncat > '{push_stdin_log}'\n",
                encoding="utf-8",
            )
            local_pre_push.chmod(0o755)

            res_clean = git(work_dir, "push", "-u", "origin", "main", env=hook_env, check=False)
            self.assertEqual(res_clean.returncode, 0, res_clean.stderr)
            self.assertIn("refs/heads/main", push_stdin_log.read_text(encoding="utf-8"))

            # 3. Pushing a commit with a Critical token blocks push!
            (work_dir / "app.py").write_text(f'TOKEN = "{fake_gh_token}"\n', encoding="utf-8")
            git(work_dir, "add", "app.py")
            git(work_dir, "commit", "-m", "feat: add config", env=hook_env)
            res_secret = git(work_dir, "push", env=hook_env, check=False)
            self.assertNotEqual(res_secret.returncode, 0)
            self.assertIn("GitHub token", res_secret.stderr)
            self.assertIn("push blocked", res_secret.stderr)

            # Even if a second commit removes the token without rewriting history, A..B still has A -> must block!
            (work_dir / "app.py").write_text('TOKEN = ""\n', encoding="utf-8")
            git(work_dir, "add", "app.py")
            git(work_dir, "commit", "-m", "fix: clear token", env=hook_env)
            res_still_in_range = git(work_dir, "push", env=hook_env, check=False)
            self.assertNotEqual(res_still_in_range.returncode, 0)

            # Clean new branch push succeeds, and branch deletion (:clean-branch) succeeds!
            git(work_dir, "reset", "--hard", "origin/main")
            git(work_dir, "checkout", "-b", "feat/clean-branch", "origin/main")
            (work_dir / "ok.txt").write_text("hello world\n", encoding="utf-8")
            git(work_dir, "add", "ok.txt")
            git(work_dir, "commit", "-m", "feat: clean feature", env=hook_env)
            res_new_ok = git(work_dir, "push", "-u", "origin", "feat/clean-branch", env=hook_env, check=False)
            self.assertEqual(res_new_ok.returncode, 0, res_new_ok.stderr)

            res_del_ok = git(work_dir, "push", "origin", "--delete", "feat/clean-branch", env=hook_env, check=False)
            self.assertEqual(res_del_ok.returncode, 0, res_del_ok.stderr)

            # 4. Linked worktree must also chain to main repo's .git/hooks/pre-commit!
            wt_dir = base / "linked-wt"
            marker.unlink()
            git(work_dir, "worktree", "add", "-b", "feat/wt", str(wt_dir), "origin/main")
            (wt_dir / "wt.txt").write_text("from linked worktree\n", encoding="utf-8")
            git(wt_dir, "add", "wt.txt")
            git(wt_dir, "commit", "-m", "feat: worktree commit", env=hook_env)
            self.assertTrue(marker.is_file(), "linked worktree should chain to main .git/hooks/pre-commit")

    def test_no_warning_without_config_files_and_no_gh_on_pre_push(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            remote_dir = base / "remote.git"
            work_dir = base / "work"
            home_dir = base / "empty-home"
            bin_dir = base / "bin"
            home_dir.mkdir(parents=True)
            bin_dir.mkdir(parents=True)

            # Stub gh to detect any unwanted network/CLI invocation during pre-push or staged gates.
            gh_marker = base / "gh.called"
            gh_stub = bin_dir / "gh"
            gh_stub.write_text(
                f"#!/bin/sh\nprintf 'called' > '{gh_marker}'\nexit 1\n",
                encoding="utf-8",
            )
            gh_stub.chmod(0o755)

            git(base, "init", "--bare", str(remote_dir))
            git(base, "init", "-b", "main", str(work_dir))
            git(work_dir, "remote", "add", "origin", str(remote_dir))
            git(work_dir, "config", "core.hooksPath", str(HOOKS_DIR))

            (work_dir / "hello.txt").write_text("clean content\n", encoding="utf-8")
            git(work_dir, "add", "hello.txt")

            env = os.environ.copy()
            env.update({
                "HOME": str(home_dir),
                "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            })

            # 1. Staged mode emits no warning and does not call gh.
            res_staged = subprocess.run(
                [sys.executable, "-B", "-I", str(SCRIPT_PATH), "--repo", str(work_dir), "--mode", "staged"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res_staged.returncode, 0, res_staged.stderr)
            self.assertEqual(res_staged.stderr, "")
            self.assertNotIn("denylist", (res_staged.stdout + res_staged.stderr).lower())
            self.assertFalse(gh_marker.exists())

            git(work_dir, "commit", "-m", "feat: add clean file", env={"HOME": str(home_dir)})
            head_sha = git(work_dir, "rev-parse", "HEAD").stdout.strip()
            zero_oid = "0" * 40

            # 2. Direct pre-push scan against a GitHub remote URL emits zero warnings and skips gh.
            res_pre_push = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-I",
                    str(SCRIPT_PATH),
                    "--repo",
                    str(work_dir),
                    "--mode",
                    "pre-push",
                    "--remote",
                    "origin",
                    "--remote-url",
                    "https://github.com/shifumin/example.git",
                ],
                input=f"refs/heads/main {head_sha} refs/heads/main {zero_oid}\n",
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res_pre_push.returncode, 0, res_pre_push.stderr)
            self.assertEqual(res_pre_push.stdout, "")
            self.assertEqual(res_pre_push.stderr, "")
            self.assertFalse(gh_marker.exists(), "pre-push must not invoke gh")

            # 3. End-to-end git push via pre-push hook emits no WARN or missing-file notice.
            res_push = git(work_dir, "push", "-u", "origin", "main", env={"HOME": str(home_dir)}, check=False)
            self.assertEqual(res_push.returncode, 0, res_push.stderr)
            self.assertNotIn("WARN:", res_push.stderr)
            self.assertNotIn("denylist", res_push.stderr.lower())

            # 4. Full report mode runs cleanly without config files or missing-file warnings.
            res_full = subprocess.run(
                [sys.executable, "-B", "-I", str(SCRIPT_PATH), "--repo", str(work_dir), "--mode", "full"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res_full.returncode, 0, res_full.stderr)
            self.assertNotIn("denylist", (res_full.stdout + res_full.stderr).lower())


if __name__ == "__main__":
    unittest.main()
