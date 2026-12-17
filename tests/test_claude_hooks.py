#!/usr/bin/env python3
"""Public-interface tests for .claude/hooks/{mise-exec-guard.sh,git-guard.sh}."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MISE_HOOK = REPO_ROOT / ".claude" / "hooks" / "mise-exec-guard.sh"
GIT_HOOK = REPO_ROOT / ".claude" / "hooks" / "git-guard.sh"


def run_hook(hook: Path, command: str) -> tuple[str, str]:
    """Invoke a PreToolUse(Bash) hook and return (decision, reason).

    decision is 'allow' when the hook emits no JSON deny decision, else the
    returned permissionDecision string ('deny').
    """
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    proc = subprocess.run(
        ["/bin/bash", str(hook)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    out = proc.stdout.strip()
    if not out:
        return "allow", ""
    parsed = json.loads(out)
    info = parsed.get("hookSpecificOutput", {})
    return info.get("permissionDecision", "allow"), info.get("permissionDecisionReason", "")


class TestMiseExecGuard(unittest.TestCase):
    def test_blocks_bare_mise_runtimes_across_compound_segments(self) -> None:
        for cmd in (
            "ruby -v",
            "RAILS_ENV=test bundle exec rspec",
            "cd app && pnpm test",
            "git status; node script.js",
        ):
            with self.subTest(cmd=cmd):
                decision, reason = run_hook(MISE_HOOK, cmd)
                self.assertEqual(decision, "deny", cmd)
                self.assertIn("mise exec --", reason)

    def test_allows_mise_exec_and_quoted_runtime_names(self) -> None:
        for cmd in (
            "mise exec -- ruby -v",
            "mise exec -- bundle install && mise exec -- bundle exec rspec",
            "mise x -- node -e 'console.log(1)'",
            "grep -E 'ruby|node|pnpm' README.md",
            'git commit -m "ruby and node notes"',
        ):
            with self.subTest(cmd=cmd):
                decision, _ = run_hook(MISE_HOOK, cmd)
                self.assertEqual(decision, "allow", cmd)


class TestGitGuard(unittest.TestCase):
    def test_blocks_no_verify_and_commit_short_n(self) -> None:
        for cmd in (
            'git commit --no-verify -m "wip"',
            'git commit -n -m "wip"',
            'git commit -am "wip" -n',
            'git commit -nm "wip"',
            "git push --no-verify origin feat",
            "git merge --no-verify feat",
            'mise exec -- git -C /tmp/repo commit --no-verify -m "wip"',
        ):
            with self.subTest(cmd=cmd):
                decision, reason = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "deny", cmd)
                self.assertIn("hook", reason.lower())

    def test_allows_legitimate_short_n_and_quoted_no_verify(self) -> None:
        for cmd in (
            'git commit -m "feat: block --no-verify and git add -A"',
            "git commit -m -n",
            "git log -n 20 --oneline",
            "git push -n origin feat",
            "git clean -n",
            'git grep "--no-verify"',
        ):
            with self.subTest(cmd=cmd):
                decision, _ = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "allow", cmd)

    def test_blocks_blanket_git_add(self) -> None:
        for cmd in (
            "git add .",
            "git add ./",
            'git add "."',
            "git add -- .",
            "git add -A",
            "git add -uA",
            "git add --all",
            "(cd sub && git add .)",
        ):
            with self.subTest(cmd=cmd):
                decision, reason = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "deny", cmd)
                self.assertIn("Stage target paths explicitly", reason)

    def test_allows_explicit_git_add_paths_and_intent_to_add(self) -> None:
        for cmd in (
            "git add .claude/settings.json ./scripts/check.sh",
            'git add -N -- "$f"',
            "git add -p README.md",
        ):
            with self.subTest(cmd=cmd):
                decision, _ = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "allow", cmd)

    def test_blocks_force_and_delete_git_push_variants(self) -> None:
        for cmd in (
            "git push --force origin feat",
            "git -C /tmp/repo push --force-with-lease origin feat",
            "git push -f origin feat",
            "git push -uf origin feat",
            "git push origin +main",
            "git push origin +HEAD:main",
            "git push origin :old-branch",
            "git push origin --delete old-branch",
            "git push origin -d old-branch",
        ):
            with self.subTest(cmd=cmd):
                decision, _ = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "deny", cmd)

    def test_allows_normal_git_push(self) -> None:
        for cmd in (
            "git push",
            "git push -u origin feat",
            "git push origin HEAD:refs/heads/feat",
        ):
            with self.subTest(cmd=cmd):
                decision, _ = run_hook(GIT_HOOK, cmd)
                self.assertEqual(decision, "allow", cmd)

    def test_blocks_gh_pr_merge_and_repo_delete_without_blocking_read_queries(self) -> None:
        for blocked in (
            "gh pr merge 42 --squash",
            "gh -R owner/repo pr merge 42",
            "gh repo delete owner/repo --yes",
            'gh api -X PUT "repos/owner/repo/pulls/42/merge"',
            "gh api --method PUT repos/owner/repo/pulls/42/merge -f merge_method=squash",
        ):
            with self.subTest(cmd=blocked):
                decision, _ = run_hook(GIT_HOOK, blocked)
                self.assertEqual(decision, "deny", blocked)

        for allowed in (
            "gh pr view 42 --json mergeable,mergeStateStatus",
            'gh api "repos/owner/repo/pulls/42" --jq ".mergeable"',
            'gh api "repos/owner/repo/pulls/42/merge"',
        ):
            with self.subTest(cmd=allowed):
                decision, _ = run_hook(GIT_HOOK, allowed)
                self.assertEqual(decision, "allow", allowed)


if __name__ == "__main__":
    unittest.main()
