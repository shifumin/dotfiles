#!/usr/bin/env python3
"""Public-interface tests for .claude/hooks/git-guard.sh."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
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


class TestGitGuard(unittest.TestCase):
    def test_blocks_no_verify_and_commit_short_n(self) -> None:
        for cmd in (
            'git commit --no-verify -m "wip"',
            'git commit -n -m "wip"',
            'git commit -am "wip" -n',
            'git commit -nm "wip"',
            "git push --no-verify origin feat",
            "git merge --no-verify feat",
            'git commit -u --no-verify -m "wip"',
            '{ git commit --no-verify -m "wip"; }',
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
            "git add -A --",
            "git add -A -- .",
            'git add -A -- ":/"',
            'git add -A -- ":!README.md"',
            "git add :/",
            "git add '*'",
            "(cd sub && git add .)",
            "if [ -d .git ]; then git add .; fi",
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
            'git add -A -- "notes/old title.md" "notes/new title.md"',
            "git add --all docs/guide.md",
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
            'git push origin "+main"',
            "git push origin ':old-branch'",
            "git push --prune origin",
            "for r in a b; do git push -f $r feat; done",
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

    def test_ignores_heredoc_text_but_checks_shell_heredocs_and_later_commands(self) -> None:
        for cmd in (
            "cat > \"$d/brief.md\" <<'EOF'\nDon't use `git add .` or git add -A.\ngit push --force\nEOF",
            "cat > /tmp/run.sh <<'EOF'\ngit add .\nEOF",
            "while IFS='|' read -r n re; do echo $n\ngit log -G\"$re\"; done <<'EOF'\nx|git add .\n(git add .)\nEOF",
            "bash <<'SCRIPT'\ncat > /tmp/note.md <<'EOF'\ngit add .\nEOF\ngit status\nSCRIPT",
            'git commit -m "$(cat <<\'EOF\'\nfix: say "no" to\ngit add .\nEOF\n)"',
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(run_hook(GIT_HOOK, cmd)[0], "allow", cmd)

        for cmd in (
            "bash <<'SCRIPT'\ngit add .\nSCRIPT",
            "cat > /tmp/note.md <<'EOF'\ntext\nEOF\ngit add .",
            "cat > /tmp/note.md <<'EOF' && git push -f origin feat\ntext\nEOF",
            "cat <<'EOF' | bash\ngit add .\nEOF",
            "eval $(cat <<'EOF'\ngit add .\nEOF\n)",
            "cat > /tmp/out.txt <<EOF\n$(git push --force origin feat)\nEOF",
            "$RUNNER <<'EOF'\ngit add .\nEOF",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(run_hook(GIT_HOOK, cmd)[0], "deny", cmd)


if __name__ == "__main__":
    unittest.main()
