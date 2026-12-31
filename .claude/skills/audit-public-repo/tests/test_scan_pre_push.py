#!/usr/bin/env python3
"""Unit and integration tests for audit-public-repo scan.py (pre-push, allowlist, hooks)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "scan.py"
HISTORY_ONLY_PATH = Path(__file__).resolve().parents[1] / "scripts" / "history_only.py"
HOOKS_DIR = REPO_ROOT / ".config" / "git" / "hooks"
# Fixture pushes must not trigger the pre-push hook installed in the user's global Git config.
NO_GLOBAL_CONFIG = {"GIT_CONFIG_GLOBAL": os.devnull}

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


def run_scan(
    repo: Path,
    *args: str,
    home: Path,
    stdin: str = "",
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-B", "-I", str(SCRIPT_PATH), "--repo", str(repo), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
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

    def test_non_ascii_and_space_paths_with_quotepath(self) -> None:
        fake_gh_token = "ghp_" + ("A1b2C3d4E5" * 3)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo_dir, home_dir = base / "repo", base / "home"
            home_dir.mkdir(parents=True)
            allow_file = base / "allowlist.txt"
            allow_file.write_text("path:日本語 フォルダ/許可 メモ.md\n", encoding="utf-8")

            git(base, "init", "-b", "main", str(repo_dir))
            git(repo_dir, "config", "core.quotepath", "true")
            jp_dir = repo_dir / "日本語 フォルダ"
            jp_dir.mkdir()
            (jp_dir / ".env").write_text("FOO=bar\n", encoding="utf-8")
            (jp_dir / "秘密 メモ.md").write_text(f"token = {fake_gh_token}\n", encoding="utf-8")
            (jp_dir / "許可 メモ.md").write_text(f"token = {fake_gh_token}\n", encoding="utf-8")
            git(repo_dir, "add", ".")

            res_staged = run_scan(repo_dir, "--mode", "staged", "--allowlist", str(allow_file), "--format", "json", home=home_dir)
            self.assertEqual(res_staged.returncode, 1)
            staged_locs = {(f["category"], f["location"]) for f in json.loads(res_staged.stdout)["findings"]}
            self.assertIn(("Sensitive file", "日本語 フォルダ/.env"), staged_locs)
            self.assertIn(("GitHub token", "日本語 フォルダ/秘密 メモ.md:1"), staged_locs)
            self.assertFalse(any("許可 メモ.md" in loc for _, loc in staged_locs))

            git(repo_dir, "commit", "-m", "feat: add non-ascii files")
            head_sha = git(repo_dir, "rev-parse", "HEAD").stdout.strip()
            res_pp = run_scan(
                repo_dir, "--mode", "pre-push", "--remote", "origin", "--remote-url", str(base / "dummy.git"),
                "--allowlist", str(allow_file), "--format", "json",
                home=home_dir, stdin=f"refs/heads/main {head_sha} refs/heads/main {'0' * 40}\n",
            )
            self.assertEqual(res_pp.returncode, 1)
            pp_findings = json.loads(res_pp.stdout)["findings"]
            self.assertIn(("Sensitive file", "日本語 フォルダ/.env"), {(f["category"], f["location"]) for f in pp_findings})
            self.assertTrue(any(f["category"] == "GitHub token" and "日本語 フォルダ/秘密 メモ.md:1" in f["location"] and "\t" not in f["location"] for f in pp_findings))
            self.assertFalse(any("許可 メモ.md" in f["location"] for f in pp_findings))

            git(repo_dir, "rm", "日本語 フォルダ/.env")
            git(repo_dir, "commit", "-m", "fix: remove env")
            res_full = run_scan(repo_dir, "--mode", "full", "--remote-url", str(base / "dummy.git"), "--allowlist", str(allow_file), "--format", "json", home=home_dir)
            self.assertEqual(res_full.returncode, 0, res_full.stderr)
            self.assertTrue(any(f["scope"] == "history" and f["category"] == "Sensitive file" and f["location"] == "日本語 フォルダ/.env" for f in json.loads(res_full.stdout)["findings"]))

    def test_merge_commit_history_and_diff_git_configs(self) -> None:
        fake_gh_token = "ghp_" + ("Z9y8X7w6V5" * 3)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo_dir, home_dir = base / "repo", base / "home"
            home_dir.mkdir(parents=True)
            ext_diff = base / "fake-diff.sh"
            ext_diff.write_text("#!/bin/sh\necho 'CUSTOM DIFF'\n", encoding="utf-8")
            ext_diff.chmod(0o755)

            git(base, "init", "-b", "main", str(repo_dir))
            git(repo_dir, "config", "diff.noprefix", "true")
            git(repo_dir, "config", "diff.external", str(ext_diff))
            (repo_dir / "a.txt").write_text("base\n", encoding="utf-8")
            git(repo_dir, "add", "a.txt")
            git(repo_dir, "commit", "-m", "init")
            git(repo_dir, "checkout", "-b", "feat")
            (repo_dir / "a.txt").write_text("from feat\n", encoding="utf-8")
            git(repo_dir, "add", "a.txt")
            git(repo_dir, "commit", "-m", "feat")
            git(repo_dir, "checkout", "main")
            (repo_dir / "a.txt").write_text("from main\n", encoding="utf-8")
            git(repo_dir, "add", "a.txt")
            git(repo_dir, "commit", "-m", "main")

            git(repo_dir, "merge", "feat", check=False)
            (repo_dir / "a.txt").write_text(f"resolved {fake_gh_token}\n", encoding="utf-8")
            (repo_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
            git(repo_dir, "add", "a.txt", ".env")

            res_staged = run_scan(repo_dir, "--mode", "staged", "--format", "json", home=home_dir)
            self.assertEqual(res_staged.returncode, 1)
            self.assertTrue({"GitHub token", "Sensitive file"} <= {f["category"] for f in json.loads(res_staged.stdout)["findings"]})

            git(repo_dir, "commit", "-m", "merge feat")
            res_range = run_scan(repo_dir, "--mode", "range", "--range", "HEAD~1..HEAD", "--remote-url", str(base / "dummy.git"), "--format", "json", home=home_dir)
            self.assertEqual(res_range.returncode, 0, res_range.stderr)
            rf = json.loads(res_range.stdout)["findings"]
            self.assertTrue(any(f["scope"] == "history" and f["category"] == "Sensitive file" and f["location"] == ".env" for f in rf))
            self.assertTrue(any(f["scope"] == "history" and f["category"] == "GitHub token" and " a.txt " in f["location"] for f in rf))

    def test_json_secret_assignment_and_hyphen_ending_tokens(self) -> None:
        al = scan.Allowlist([], [], [])
        fake_val = "k9Xp" + "2Qm7Wz4Vr8Nt1Yb5"
        self.assertEqual(
            [(f.severity, f.category) for f in scan.scan_text_line(f'  "api_key": "{fake_val}",', "config.json:2", "config.json", "worktree", al, set())],
            [("Critical", "High-entropy secret assignment")],
        )
        fake_gkey = "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6-"
        self.assertEqual([f.category for f in scan.scan_text_line(f'KEY="{fake_gkey}"', "k.txt:1", "k.txt", "worktree", al, set())], ["Google API key"])
        fake_ant = "sk-" + "ant-api03-" + "A1b2C3d4E5f6G7h8I9j0-"
        self.assertEqual([f.category for f in scan.scan_text_line(f'ANT="{fake_ant}"', "k.txt:2", "k.txt", "worktree", al, set())], ["Anthropic API key"])

    def test_unpushed_without_upstream_scans_all_unpushed_commits(self) -> None:
        fake_gh_token = "ghp_" + ("M1n2B3v4C5" * 3)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            remote_dir, work_dir, home_dir = base / "remote.git", base / "work", base / "home"
            home_dir.mkdir(parents=True)

            git(base, "init", "--bare", str(remote_dir))
            git(base, "init", "-b", "main", str(work_dir))
            git(work_dir, "remote", "add", "origin", str(remote_dir))
            (work_dir / "README.md").write_text("hi\n", encoding="utf-8")
            git(work_dir, "add", "README.md")
            git(work_dir, "commit", "-m", "init")
            git(work_dir, "push", "-u", "origin", "main")

            git(work_dir, "checkout", "-b", "feat/no-upstream")
            (work_dir / "s.txt").write_text(f"TOK={fake_gh_token}\n", encoding="utf-8")
            git(work_dir, "add", "s.txt")
            git(work_dir, "commit", "-m", "oops")
            (work_dir / "s.txt").write_text("clean\n", encoding="utf-8")
            git(work_dir, "add", "s.txt")
            git(work_dir, "commit", "-m", "fix")

            res = run_scan(work_dir, "--mode", "unpushed", "--remote-url", str(remote_dir), "--format", "json", home=home_dir)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(any(f["scope"] == "history" and f["category"] == "GitHub token" for f in json.loads(res.stdout)["findings"]))

    def test_false_positive_filters_preserve_real_detections(self) -> None:
        al = scan.Allowlist([], [], [])
        handles = {"octocat"}

        # RFC 2606 / 6761 reserved domains, suffixed no-reply, public Git SSH user, and placeholder paths.
        safe_lines = [
            'from_addr = "Shop <order@shop.example>"',
            'promo_addr = "Sale <news@shop.example>"',
            'sub_example = "person@mail.example.org"',
            'test_tld = "qa@service.test"',
            'npm_user = "GitHub Actions <npm-oidc-no-reply@github.com>"',
            'ssh_remote = "git@github.com:octocat/hello-world.git"',
            'dummy_path = "cat /Users/x/.agents/skills/push/SKILL.md"',
            'macos_shared = "/Users/Shared/config.plist"',
            'reserved_auth = "https://user:secretpass123@api.example.com/v1"',
        ]
        for idx, line in enumerate(safe_lines, start=1):
            with self.subTest(line=line):
                self.assertEqual(
                    scan.scan_text_line(line, f"tests/test_sample.py:{idx}", "tests/test_sample.py", "worktree", al, handles),
                    [],
                )

        # Short real email local parts and 3-char credential-URL usernames must NOT be skipped as placeholders.
        short_email = "ken" + "@" + "gmail.com"
        rep_email = "anna" + "@" + "corp-mail.jp"
        bot_like_real = "talbot" + "@" + "corp-mail.jp"
        self.assertEqual(
            [f.category for f in scan.scan_text_line(short_email, "tests/t.py:1", "tests/t.py", "worktree", al, handles)],
            ["Email address"],
        )
        self.assertEqual(
            [f.category for f in scan.scan_text_line(rep_email, "tests/t.py:2", "tests/t.py", "worktree", al, handles)],
            ["Email address"],
        )
        self.assertEqual(
            [f.category for f in scan.scan_text_line(bot_like_real, "tests/t.py:3", "tests/t.py", "worktree", al, handles)],
            ["Email address"],
        )

        # Real usernames (including 1-letter initials other than 'x') inside tests/ must still be detected.
        real_path = "/Users/" + "taro.yamada" + "/project"
        initial_path = "/Users/" + "k" + "/project"
        self.assertEqual(
            [(f.severity, f.category) for f in scan.scan_text_line(real_path, "tests/t.py:4", "tests/t.py", "worktree", al, handles)],
            [("High", "Local path (non-public username)")],
        )
        self.assertEqual(
            [(f.severity, f.category) for f in scan.scan_text_line(initial_path, "tests/t.py:5", "tests/t.py", "worktree", al, handles)],
            [("High", "Local path (non-public username)")],
        )

        # 3-char username in credential URL must produce Critical 'Credential in URL' (and no duplicate Email finding).
        cred_url = "https://api:" + "Pr0dDbPassw0rd99@" + "db.prod-service.io/app"
        cred_hits = scan.scan_text_line(cred_url, "cfg.yml:9", "cfg.yml", "pre-push", al, handles)
        self.assertEqual([(f.severity, f.category) for f in cred_hits], [("Critical", "Credential in URL")])

    def test_published_vs_local_only_refs_separation_and_history_line_numbers(self) -> None:
        pub_email = "pub.person" + "@" + "corp-mail.jp"
        t3_email = "t3.person" + "@" + "corp-mail.jp"
        branch_email = "wip.person" + "@" + "corp-mail.jp"
        tag_email = "tag.person" + "@" + "corp-mail.jp"
        meta_email = "author.real" + "@" + "corp-mail.jp"

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            remote_dir, work_dir, home_dir = base / "remote.git", base / "work", base / "home"
            home_dir.mkdir(parents=True)

            git(base, "init", "--bare", str(remote_dir))
            git(base, "init", "-b", "main", str(work_dir))
            git(work_dir, "remote", "add", "origin", str(remote_dir))

            author_env = {
                "GIT_AUTHOR_EMAIL": meta_email,
                "GIT_COMMITTER_EMAIL": meta_email,
            }

            # 1. Published commit on origin/main (with deleted .env and an email on line 2).
            (work_dir / "notes.md").write_text(f"title\ncontact: {pub_email}\n", encoding="utf-8")
            (work_dir / ".env").write_text("A=1\n", encoding="utf-8")
            git(work_dir, "add", "notes.md", ".env")
            git(work_dir, "commit", "-m", "feat: initial published", env=author_env)
            git(work_dir, "rm", ".env")
            (work_dir / "notes.md").write_text("title\ncleaned\n", encoding="utf-8")
            git(work_dir, "add", "notes.md")
            git(work_dir, "commit", "-m", "fix: scrub published working tree", env=author_env)
            git(work_dir, "push", "-u", "origin", "main", env=NO_GLOBAL_CONFIG)

            # 2. Tag-only commit not on any branch or remote-tracking ref.
            git(work_dir, "checkout", "--detach", "HEAD")
            (work_dir / "tag.txt").write_text(f"{tag_email}\n", encoding="utf-8")
            git(work_dir, "add", "tag.txt")
            git(work_dir, "commit", "-m", "chore: old release snapshot")
            git(work_dir, "tag", "v0.1.0-old")

            # 3. Local-only checkpoint ref under refs/t3/... (also touches .env — must NOT hide published .env!).
            git(work_dir, "checkout", "--detach", "origin/main")
            (work_dir / "t3.txt").write_text(f"{t3_email}\n", encoding="utf-8")
            (work_dir / ".env").write_text("B=2\n", encoding="utf-8")
            git(work_dir, "add", "t3.txt", ".env")
            git(work_dir, "commit", "-m", "checkpoint: local orchestration", env=author_env)
            t3_sha = git(work_dir, "rev-parse", "HEAD").stdout.strip()
            git(work_dir, "update-ref", "refs/t3/orchestration/ ordinal-0".replace(" ", ""), t3_sha)

            # 4. Unpushed local branch ahead of origin/main.
            git(work_dir, "checkout", "-b", "feat/local-wip", "origin/main")
            (work_dir / "wip.txt").write_text(f"{branch_email}\n", encoding="utf-8")
            git(work_dir, "add", "wip.txt")
            git(work_dir, "commit", "-m", "wip: local branch")
            git(work_dir, "checkout", "main")

            res_json = run_scan(
                work_dir, "--mode", "full", "--remote-url", str(remote_dir), "--format", "json", home=home_dir
            )
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            payload = json.loads(res_json.stdout)

            self.assertEqual(
                payload["history_stats"]["commits_by_reachability"],
                {
                    "published": 2,
                    "tag-only": 1,
                    "local-branch": 1,
                    "local-only (refs/t3)": 1,
                },
            )

            findings = payload["findings"]
            # Exact line number L2 recorded in historical diff location.
            pub_hit = next(f for f in findings if f["category"] == "Email address" and "notes.md" in f["location"])
            self.assertEqual(pub_hit["reachability"], "published")
            self.assertIn("(L2, ", pub_hit["location"])

            t3_hit = next(f for f in findings if f["category"] == "Email address" and "t3.txt" in f["location"])
            self.assertEqual(t3_hit["reachability"], "local-only (refs/t3)")

            wip_hit = next(f for f in findings if f["category"] == "Email address" and "wip.txt" in f["location"])
            self.assertEqual(wip_hit["reachability"], "local-branch")

            tag_hit = next(f for f in findings if f["category"] == "Email address" and "tag.txt" in f["location"])
            self.assertEqual(tag_hit["reachability"], "tag-only")

            # Newer refs/t3 commit touching .env must NOT shadow the published .env history finding.
            env_reaches = {
                f["reachability"]
                for f in findings
                if f["scope"] == "history" and f["category"] == "Sensitive file" and f["location"] == ".env"
            }
            self.assertIn("published", env_reaches)
            self.assertIn("local-only (refs/t3)", env_reaches)

            # Metadata author email is split by reachability rather than lumping published + refs/t3 together.
            meta_author_reaches = {
                f["reachability"]: f["location"]
                for f in findings
                if f["scope"] == "metadata" and f["category"] == "Git author email"
            }
            self.assertTrue(meta_author_reaches["published"].startswith("2 commits"))
            self.assertTrue(meta_author_reaches["local-only (refs/t3)"].startswith("1 commits"))

            # Markdown output renders exposure breakdown and per-finding reachability labels.
            res_md = run_scan(work_dir, "--mode", "full", "--remote-url", str(remote_dir), home=home_dir)
            self.assertEqual(res_md.returncode, 0, res_md.stderr)
            self.assertIn("Findings by exposure", res_md.stdout)
            self.assertIn("[history | published]", res_md.stdout)
            self.assertIn("[history | local-only (refs/t3)]", res_md.stdout)

    def test_history_only_extracts_dotfiles_and_skips_current_lines_and_t3_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            remote_dir, work_dir = base / "remote.git", base / "work"
            git(base, "init", "--bare", str(remote_dir))
            git(base, "init", "-b", "main", str(work_dir))
            git(work_dir, "remote", "add", "origin", str(remote_dir))

            dot_skill = work_dir / ".claude" / "skills" / "demo"
            dot_skill.mkdir(parents=True)
            (dot_skill / "SKILL.md").write_text(
                "still-present-dotfile-line\nremoved-doc-id: DOC-9988\n",
                encoding="utf-8",
            )
            (work_dir / ".claude" / "private_notes.md").write_text("old-place-name-line\n", encoding="utf-8")
            git(work_dir, "add", ".claude/skills/demo/SKILL.md", ".claude/private_notes.md")
            git(work_dir, "commit", "-m", "feat: initial\n\nRefs internal PR #4321")

            (dot_skill / "SKILL.md").write_text("still-present-dotfile-line\nclean-replacement\n", encoding="utf-8")
            git(work_dir, "rm", ".claude/private_notes.md")
            git(work_dir, "add", ".claude/skills/demo/SKILL.md")
            git(work_dir, "commit", "-m", "fix: remove internal example")
            git(work_dir, "push", "-u", "origin", "main", env=NO_GLOBAL_CONFIG)

            # Add a local-only refs/t3 commit that should be skipped by default (--refs standard).
            git(work_dir, "checkout", "--detach", "origin/main")
            (dot_skill / "SKILL.md").write_text("still-present-dotfile-line\nt3-only-secret-line\n", encoding="utf-8")
            git(work_dir, "add", ".claude/skills/demo/SKILL.md")
            git(work_dir, "commit", "-m", "checkpoint")
            t3_sha = git(work_dir, "rev-parse", "HEAD").stdout.strip()
            git(work_dir, "update-ref", "refs/t3/checkpoints/0", t3_sha)
            git(work_dir, "checkout", "main")

            res = subprocess.run(
                [sys.executable, "-B", "-I", str(HISTORY_ONLY_PATH), "--repo", str(work_dir), "--section", "all"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = res.stdout
            self.assertIn("Skipped non-branch local refs**: `1` commit(s)", out)
            self.assertIn("[published] `.claude/private_notes.md`", out)
            self.assertIn("Refs internal PR #4321", out)
            self.assertIn("L2: removed-doc-id: DOC-9988", out)
            self.assertIn("L1: old-place-name-line", out)
            self.assertNotIn("still-present-dotfile-line", out)
            self.assertNotIn("clean-replacement", out)
            self.assertNotIn("t3-only-secret-line", out)

            # With --refs all, local-only refs/t3 lines are included and labeled.
            res_all = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-I",
                    str(HISTORY_ONLY_PATH),
                    "--repo",
                    str(work_dir),
                    "--refs",
                    "all",
                    "--section",
                    "lines",
                    "--path",
                    "*.md",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_all.returncode, 0, res_all.stderr)
            self.assertIn("[local-only (refs/t3)]", res_all.stdout)
            self.assertIn("L2: t3-only-secret-line", res_all.stdout)


if __name__ == "__main__":
    unittest.main()
