#!/usr/bin/env python3
"""Public-interface tests for scripts/scan_agent_config.py and scripts/skill_inventory.py.

Run with:
  /usr/bin/env python3 -B -I .claude/skills/audit-agent-config/tests/test_audit_agent_config.py
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import scan_agent_config  # noqa: E402
import skill_inventory  # noqa: E402


def run_scan(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = scan_agent_config.main(list(argv))
        except SystemExit as exc:
            if isinstance(exc.code, str):
                err.write(exc.code + "\n")
                code = 1
            else:
                code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


def run_inventory(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = skill_inventory.main(["--history-note", os.devnull, *argv])
    return code, out.getvalue(), err.getvalue()


def write_skill(root: Path, name: str, desc: str = "Short skill description.", body: str = "## Steps\nRun tool.\n") -> Path:
    skill_md = root / ".claude" / "skills" / name / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(f'---\nname: {name}\ndescription: "{desc}"\n---\n\n{body}', encoding="utf-8")
    return skill_md


class TestScanAgentConfig(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.claude_home = self.base / "claude_home"
        self.agents_home = self.base / "agents_home"
        self.codex_home = self.base / "codex_home"
        self.gemini_home = self.base / "gemini_home"
        self.state_file = self.base / "cache" / "state.json"
        for d in (self.claude_home, self.agents_home, self.codex_home, self.gemini_home):
            d.mkdir(parents=True, exist_ok=True)

    def _base_flags(self) -> list[str]:
        return [
            "--claude-home",
            str(self.claude_home),
            "--agents-home",
            str(self.agents_home),
            "--codex-home",
            str(self.codex_home),
            "--gemini-home",
            str(self.gemini_home),
            "--state-file",
            str(self.state_file),
            "--history-note",
            os.devnull,
            "--no-memory",
        ]

    def test_static_signals_tool_leak_scoping_and_frontmatter_checks(self) -> None:
        ws = self.base / "ws"
        ws.mkdir()

        # Shared AGENTS.md (including backticked tool names) vs Claude-only CLAUDE.local.md and .claude/rules/*.md
        (ws / "AGENTS.md").write_text("# Shared\nUse `AskUserQuestion` and `Read` ツール and `scratchpad` here.\n", encoding="utf-8")
        (ws / "CLAUDE.local.md").write_text("# Local\nUse AskUserQuestion here.\n", encoding="utf-8")
        rules_dir = ws / ".claude" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "only-claude.md").write_text("Use WebFetch and Edit ツール.\n", encoding="utf-8")
        # Global ~/.codex/AGENTS.md direct file is also scanned
        (self.codex_home / "AGENTS.md").write_text("# Codex Global\nUse `WebFetch` here.\n", encoding="utf-8")

        # Output style is shared across Codex/Antigravity -> tool_leak MUST fire
        os_dir = ws / ".claude" / "output-styles"
        os_dir.mkdir(parents=True)
        (os_dir / "persona.md").write_text("---\nname: p\n---\nReadツールを使う。絶対に守る（絶対パスはOK）。\n", encoding="utf-8")

        # Large agent_docs should be [agent-doc] and NOT trigger large_always_on
        adocs = ws / ".claude" / "agent_docs"
        adocs.mkdir(parents=True)
        (adocs / "ref.md").write_text("\n".join(["line"] * 260) + "\n", encoding="utf-8")

        # Skill with unquoted colon, mismatched name, multiline block desc, and $1 slash expansion
        bad_skill = ws / ".claude" / "skills" / "my-skill" / "SKILL.md"
        bad_skill.parent.mkdir(parents=True)
        bad_skill.write_text(
            "---\n"
            "name: wrong-name\n"
            "description: >\n"
            "  Single folded line.\n"
            "note: foo: bar\n"
            "---\n\n"
            "Claude Code では `Edit` ツールや `scratchpad` を使う。\n"
            "```bash\n"
            "echo $1 $(1) $10\n"
            "```\n",
            encoding="utf-8",
        )

        # Column-0 multiline quoted description must be flagged as multiline_description, not unclosed_quote
        col0_skill = ws / ".claude" / "skills" / "col0-skill" / "SKILL.md"
        col0_skill.parent.mkdir(parents=True)
        col0_skill.write_text(
            "---\n"
            "name: col0-skill\n"
            'description: "First line\n'
            'second line"\n'
            "---\n\n"
            "Body.\n",
            encoding="utf-8",
        )

        code, out, err = run_scan("--workspace", str(ws), "--since", "2099-01-01", "--json", *self._base_flags())
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        by_path = {Path(item["path"]): item for item in data["items"]}
        by_name = {Path(item["path"]).name: item for item in data["items"]}

        self.assertIn("tool_leak(3)", by_path[(ws / "AGENTS.md").resolve()]["signals"])
        self.assertIn("tool_leak(1)", by_path[(self.codex_home / "AGENTS.md").resolve()]["signals"])
        self.assertNotIn("CLAUDE.local.md", by_name)
        self.assertNotIn("only-claude.md", by_name)
        self.assertNotIn("ref.md", by_name)

        persona_sigs = by_name["persona.md"]["signals"]
        self.assertIn("tool_leak(1)", persona_sigs)
        self.assertIn("strong_emphasis(絶対)", persona_sigs)

        skill_sigs = by_path[bad_skill.resolve()]["signals"]
        self.assertTrue(any(s.startswith("frontmatter_error(unquoted_colon") for s in skill_sigs), skill_sigs)
        self.assertIn("bad_name(wrong-name!=my-skill)", skill_sigs)
        self.assertIn("multiline_description(19ch)", skill_sigs)
        self.assertIn("slash_arg_expansion($1)", skill_sigs)
        # Explicit "Claude Code では `Edit` ツールや `scratchpad`" must not trigger tool_leak
        self.assertFalse(any(s.startswith("tool_leak") for s in skill_sigs), skill_sigs)

        col0_sigs = by_path[col0_skill.resolve()]["signals"]
        self.assertIn("multiline_description(22ch)", col0_sigs)
        self.assertFalse(any(s.startswith("frontmatter_error") for s in col0_sigs), col0_sigs)

    def test_skips_third_party_vendored_and_generated_by_default(self) -> None:
        ws = self.base / "ws"
        ws.mkdir()
        write_skill(ws, "clean-own", desc="Clean own skill.")
        # Vendored skill with >240ch description
        write_skill(ws, "herdr", desc="x" * 300)
        # Non-git third-party skill installed in ~/.agents/skills/tp-tool
        tp_md = self.agents_home / "skills" / "tp-tool" / "SKILL.md"
        tp_md.parent.mkdir(parents=True)
        tp_md.write_text(f'---\nname: tp-tool\ndescription: "{"y" * 300}"\n---\nBody\n', encoding="utf-8")
        # Generated file
        (ws / "GEMINI.md").write_text("<!-- GENERATED FILE -->\n# Persona\n", encoding="utf-8")

        code, out, _ = run_scan("--workspace", str(ws), "--since", "2099-01-01", *self._base_flags())
        self.assertEqual(code, 0)
        self.assertIn("skipped_third_party=2", out)
        self.assertIn("CLEAN:", out)

        code2, out2, _ = run_scan(
            "--workspace",
            str(ws),
            "--include-third-party",
            "--include-generated",
            "--all",
            *self._base_flags(),
        )
        self.assertEqual(code2, 0)
        self.assertIn("[skill:vendored]", out2)
        self.assertIn("[skill:third-party]", out2)
        self.assertIn("[rule:generated]", out2)

    def test_per_root_mark_done_and_scripts_or_references_change_tracking(self) -> None:
        repo_a = self.base / "repo_a"
        repo_b = self.base / "repo_b"
        for r in (repo_a, repo_b):
            r.mkdir()
            subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)

        skill_a = write_skill(repo_a, "alpha")
        script_a = skill_a.parent / "scripts" / "run.py"
        script_a.parent.mkdir()
        script_a.write_text("print('v1')\n", encoding="utf-8")
        ref_a = skill_a.parent / "references" / "guide.md"
        ref_a.parent.mkdir()
        ref_a.write_text("## Guide\nClean text.\n", encoding="utf-8")

        skill_b = write_skill(repo_b, "beta")

        # Seed legacy plain-text timestamp older than both repos
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("2020-01-01T00:00:00\n", encoding="utf-8")

        # Mark ONLY repo_a done
        code, mark_out, _ = run_scan("--workspace", str(repo_a), "--mark-done", *self._base_flags())
        self.assertEqual(code, 0)
        self.assertIn("MARKED_DONE:", mark_out)

        # repo_a is now CLEAN, while unaudited repo_b STILL shows CHANGED!
        _, out_a, _ = run_scan("--workspace", str(repo_a), *self._base_flags())
        self.assertIn("CLEAN:", out_a)

        _, out_b, _ = run_scan("--workspace", str(repo_b), *self._base_flags())
        self.assertIn(str(skill_b), out_b)
        self.assertIn("CHANGED", out_b)

        # Gitignored runtime files under scripts/ MUST NOT trigger CHANGED(scripts)
        (skill_a.parent / ".gitignore").write_text("scripts/shots/\n", encoding="utf-8")
        ignored_shot = skill_a.parent / "scripts" / "shots" / "cap.png"
        ignored_shot.parent.mkdir()
        future_ignored = time.time() + 60
        ignored_shot.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
        os.utime(ignored_shot, (future_ignored, future_ignored))
        _, out_ignored, _ = run_scan("--workspace", str(repo_a), *self._base_flags())
        self.assertIn("CLEAN:", out_ignored)

        # Modify ONLY scripts/run.py and references/guide.md in repo_a (touch with future mtime)
        future = time.time() + 120
        script_a.write_text("print('v2')\n", encoding="utf-8")
        ref_a.write_text("## Guide\n2026-01-01 に修正済み。\n", encoding="utf-8")
        os.utime(script_a, (future, future))
        os.utime(ref_a, (future, future))

        _, out_a2, _ = run_scan("--workspace", str(repo_a), *self._base_flags())
        self.assertIn("CHANGED(scripts)", out_a2)
        self.assertIn("[skill-ref]", out_a2)
        self.assertIn("date_diary", out_a2)

    def test_history_note_dates_limit_changes_to_what_was_not_audited(self) -> None:
        repo = self.base / "my-repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        alpha = write_skill(repo, "alpha")
        (alpha.parent / "references").mkdir()
        (alpha.parent / "references" / "guide.md").write_text("## Guide\nClean text.\n", encoding="utf-8")
        beta = write_skill(repo, "beta")
        (repo / "AGENTS.md").write_text("# Rules\nClean text.\n", encoding="utf-8")

        note = self.base / "history.md"
        today = dt.date.today().isoformat()
        flags = ["--workspace", str(repo), *self._base_flags(), "--history-note", str(note)]

        # Audited today: alpha with its references. An old audit of beta and names outside the heading do not count.
        note.write_text(
            f"## 履歴\n\n- [[{today}]]\n"
            "  - 単発リファクタ: `alpha`（`my-repo` `abc1234`、変更なし）\n"
            "    - 見送り: `beta`\n"
            "- [[2020-01-01]]\n"
            "  - 単発リファクタ（再点検）: `beta`\n",
            encoding="utf-8",
        )
        code, out, err = run_scan(*flags)
        self.assertEqual(code, 0, err)
        self.assertIn(f"history-note:{today}", out)
        self.assertNotIn("/alpha/", out)
        self.assertIn(str(beta), out)
        self.assertIn("AGENTS.md", out)

        # An explicit --since ignores the note
        _, out_since, _ = run_scan(*flags, "--since", "2020-01-01")
        self.assertIn(str(alpha), out_since)

        # A repository-wide audit covers every file in the repository
        note.write_text(f"- [[{today}]]\n  - 定期横断監査: `my-repo`（`CLEAN`）\n", encoding="utf-8")
        _, out_repo, _ = run_scan(*flags)
        self.assertIn("CLEAN:", out_repo)

        # Single-file and multi-path entries match only (repo, relative_path); pathless headings stay ignored
        other = self.base / "other-repo"
        other.mkdir()
        subprocess.run(["git", "-C", str(other), "init", "-q"], check=True)
        for r in (repo, other):
            (r / ".claude" / "rules").mkdir(parents=True, exist_ok=True)
            (r / ".claude" / "rules" / "shell.md").write_text("# Shell\nClean.\n", encoding="utf-8")
        (other / "AGENTS.md").write_text("# Other\nClean.\n", encoding="utf-8")

        note.write_text(
            f"- [[{today}]]\n"
            "  - 単発リファクタ: `my-repo` `AGENTS.md`（`111aaaa`）\n"
            "  - 単発リファクタ: `my-repo` `.claude/settings.json`・`.claude/rules/shell.md`（`222bbbb`）\n"
            "  - 単発リファクタ: `other-repo` の hooks 3 本（`333cccc`）\n",
            encoding="utf-8",
        )
        code_f, out_f, err_f = run_scan(*flags, "--extra-root", str(other), "--json")
        self.assertEqual(code_f, 0, err_f)
        changed_paths = {Path(item["path"]) for item in json.loads(out_f)["items"] if item["changed"]}
        self.assertNotIn((repo / "AGENTS.md").resolve(), changed_paths)
        self.assertNotIn((repo / ".claude" / "rules" / "shell.md").resolve(), changed_paths)
        self.assertIn((other / "AGENTS.md").resolve(), changed_paths)
        self.assertIn((other / ".claude" / "rules" / "shell.md").resolve(), changed_paths)

    def test_memory_hints_and_invalid_since_error(self) -> None:
        mem_dir = self.claude_home / "projects" / "proj-a" / "memory"
        mem_dir.mkdir(parents=True)
        (mem_dir / "MEMORY.md").write_text("- [Missing](gone.md) — hook\n", encoding="utf-8")
        (mem_dir / "orphan.md").write_text("---\nname: orphan\n---\n絶対に忘れない。\n", encoding="utf-8")

        ws = self.base / "empty_ws"
        ws.mkdir()
        code, out, _ = run_scan(
            "--workspace",
            str(ws),
            "--claude-home",
            str(self.claude_home),
            "--agents-home",
            str(self.agents_home),
            "--codex-home",
            str(self.codex_home),
            "--gemini-home",
            str(self.gemini_home),
            "--state-file",
            str(self.state_file),
        )
        self.assertEqual(code, 0)
        self.assertIn("MEMORY_HINT:", out)
        self.assertIn("broken_links(gone.md)", out)
        self.assertIn("orphan_files(orphan.md)", out)
        self.assertIn("prose_signals(1files)", out)

        bad_code, _, bad_err = run_scan("--workspace", str(ws), "--since", "not-a-date", *self._base_flags())
        self.assertNotEqual(bad_code, 0)
        self.assertIn("invalid --since", bad_err)

    def test_settings_hints_and_review_md_discovery(self) -> None:
        ws = self.base / "ws_settings"
        (ws / ".claude").mkdir(parents=True)
        (ws / "REVIEW.md").write_text("# Review instructions\nUse `WebFetch`.\n", encoding="utf-8")

        # User settings with classifier-bypassing allow rules
        (self.claude_home / "settings.json").write_text(
            json.dumps(
                {
                    "permissions": {
                        "allow": [
                            "Bash(git add:*)",
                            "Bash(git push:*)",
                            "Edit(**)",
                            "mcp__plugin_discord_discord__reply",
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        # Local repo settings with legacy allow-rule bloat (>15 rules)
        (ws / ".claude" / "settings.local.json").write_text(
            json.dumps({"permissions": {"allow": [f"Bash(echo {i}:*)" for i in range(18)]}}),
            encoding="utf-8",
        )

        code, out, err = run_scan("--workspace", str(ws), "--json", *self._base_flags())
        self.assertEqual(code, 0, err)
        data = json.loads(out)

        by_name = {Path(item["path"]).name: item for item in data["items"]}
        self.assertIn("REVIEW.md", by_name)
        self.assertIn("tool_leak(1)", by_name["REVIEW.md"]["signals"])

        shints = {Path(h["settings_file"]).name: h["signals"] for h in data["settings_hints"]}
        self.assertEqual(
            shints["settings.json"],
            ["risky_allow(Bash(git push:*),Edit(**),mcp__plugin_discord_discord__reply)"],
        )
        self.assertEqual(shints["settings.local.json"], ["local_allow_bloat(18rules)"])

        # --no-settings suppresses SETTINGS_HINT lines
        code2, text_out, _ = run_scan("--workspace", str(ws), "--since", "2099-01-01", "--no-settings", *self._base_flags())
        self.assertEqual(code2, 0)
        self.assertNotIn("SETTINGS_HINT:", text_out)


class TestSkillInventory(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        alpha_md = write_skill(
            self.repo,
            "alpha",
            desc="Alpha skill",
            body="Calls /push when asked; inspects https://github.com/org/repo/pull/12 and commit・push flow.\n",
        )
        alpha_refs = alpha_md.parent / "references"
        alpha_refs.mkdir()
        (alpha_refs / "detail.md").write_text("## Detail\nLine 1\nLine 2\n", encoding="utf-8")
        (alpha_refs / ".hidden.md").write_text("ignored\n", encoding="utf-8")
        write_skill(self.repo, "beta-helper", desc="Helper skill")
        alpha_scripts = alpha_md.parent / "scripts"
        alpha_scripts.mkdir()
        (alpha_scripts / "invoke.py").write_text(
            "# comment mentioning $herdr is ignored\nTARGET = 'beta-helper'\n",
            encoding="utf-8",
        )
        write_skill(self.repo, "pull", desc="Pull changes")
        write_skill(self.repo, "push", desc="Push changes")
        # Vendored skill prose ("pull request", "push access") must NEVER count as referencing own skills
        write_skill(self.repo, "herdr", desc="Vendored herdr skill", body="Open a pull request with push access.\n")
        (self.repo / "AGENTS.md").write_text("Run git push normally, After a pull check status, or invoke alpha shortcut.\n", encoding="utf-8")
        hooks_dir = self.repo / ".claude" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "remind.sh").write_text("#!/bin/sh\necho 'use herdr or Run the pull skill'\n", encoding="utf-8")

    def test_counts_claude_codex_antigravity_deduplicates_turns_and_skips_subagents(self) -> None:
        # 1. Claude logs (top-level + subagent directory that must be ignored)
        claude_proj = self.base / "claude_projects" / "-repo"
        claude_proj.mkdir(parents=True)
        (claude_proj / "sess1.jsonl").write_text(
            "\n".join(
                [
                    # Turn 1: "$alpha $push" -> manual alpha=1 (push is argument, NOT invoked); tool_result + Skill(alpha) must not double-count
                    json.dumps({"type": "user", "message": {"content": "$alpha $push を点検して"}}),
                    json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}),
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "alpha"}}]},
                        }
                    ),
                    # Sidechain record inside top-level file -> ignored
                    json.dumps(
                        {
                            "type": "assistant",
                            "isSidechain": True,
                            "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "push"}}]},
                        }
                    ),
                    # Turn 2: plain user message -> auto Skill(push)=1
                    json.dumps({"type": "user", "message": {"content": "変更を反映して"}}),
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "push"}}]},
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        sub_dir = claude_proj / "sess1" / "subagents"
        sub_dir.mkdir(parents=True)
        (sub_dir / "agent-1.jsonl").write_text(
            json.dumps({"type": "user", "message": {"content": "<command-name>push</command-name>"}}) + "\n",
            encoding="utf-8",
        )

        # 2. Codex logs (normal rollout + subagent rollout with non-str source)
        codex_dir = self.base / "codex_sessions" / "2026" / "12"
        codex_dir.mkdir(parents=True)
        (codex_dir / "rollout-main.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "c1", "source": "cli"}}),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {"type": "message", "role": "user", "content": "これ終わったら $push して"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "function_call",
                                "name": "shell",
                                "arguments": "cat /Users/x/.agents/skills/push/SKILL.md",
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {"type": "message", "role": "user", "content": "状態を見て"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "function_call",
                                "name": "shell",
                                "arguments": "cat /Users/x/.agents/skills/alpha/SKILL.md",
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (codex_dir / "rollout-sub.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "c2", "source": {"subagent": "c1"}}}),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {"type": "message", "role": "user", "content": "$alpha"},
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        # 3. Antigravity logs (main conv + subagent conv in conversation_summaries.db)
        agy_root = self.base / "agy"
        agy_root.mkdir()
        con = sqlite3.connect(str(agy_root / "conversation_summaries.db"))
        con.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INT)"
        )
        con.execute("INSERT INTO conversation_summaries VALUES ('main-conv', 't', '[]', '', 0)")
        con.execute("INSERT INTO conversation_summaries VALUES ('sub-conv', 't', '[]', 'main-conv', 1)")
        con.commit()
        con.close()

        main_log = agy_root / "brain" / "main-conv" / ".system_generated" / "logs" / "transcript.jsonl"
        main_log.parent.mkdir(parents=True)
        main_log.write_text(
            "\n".join(
                [
                    # Turn 1: manual $alpha + read_file(.agents/skills/alpha/SKILL.md) -> manual=1, auto=0; plus SSOT edit read of .claude/skills/push/SKILL.md -> ignored!
                    json.dumps(
                        {
                            "type": "USER_INPUT",
                            "source": "USER_EXPLICIT",
                            "content": "<USER_REQUEST><runtime_info>ignore $push</runtime_info><user_request>$alpha 改善</user_request></USER_REQUEST>",
                        }
                    ),
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": '"/u/.agents/skills/alpha/SKILL.md"'}},
                                {"name": "read_file", "args": {"Path": '"/u/repo/.claude/skills/push/SKILL.md"'}},
                            ],
                        }
                    ),
                    # Turn 2: plain prompt + two paginated reads of .agents/skills/push/SKILL.md -> auto=1
                    json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<user_request>送って</user_request>"}),
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": '"/u/.agents/skills/push/SKILL.md"'}},
                                {"name": "read_file", "args": {"Path": '"/u/.agents/skills/push/SKILL.md"'}},
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        sub_log = agy_root / "brain" / "sub-conv" / ".system_generated" / "logs" / "transcript.jsonl"
        sub_log.parent.mkdir(parents=True)
        sub_log.write_text(
            json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "$push"}) + "\n",
            encoding="utf-8",
        )

        code, out, err = run_inventory(
            "--root",
            str(self.repo),
            "--claude-projects-dir",
            str(self.base / "claude_projects"),
            "--codex-sessions-dir",
            str(self.base / "codex_sessions"),
            "--antigravity-dir",
            str(agy_root),
            "--json",
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["own_skills"], 4)
        self.assertEqual(payload["vendored_skills"], 1)
        self.assertEqual(payload["logs"]["claude"]["log_files"], 1)
        self.assertEqual(payload["logs"]["codex"]["log_files"], 1)
        self.assertEqual(payload["logs"]["antigravity"]["log_files"], 1)

        by_skill = {s["name"]: s for s in payload["skills"]}

        # alpha: claude 1/0, codex 0/1, agy 1/0 -> manual=2, auto=1, referenced by AGENTS.md, 6L SKILL.md + 3L references
        self.assertEqual(by_skill["alpha"]["lines"], 6)
        self.assertEqual(by_skill["alpha"]["ref_lines"], 3)
        self.assertEqual(by_skill["alpha"]["by_tool"]["claude"], {"manual": 1, "auto": 0})
        self.assertEqual(by_skill["alpha"]["by_tool"]["codex"], {"manual": 0, "auto": 1})
        self.assertEqual(by_skill["alpha"]["by_tool"]["antigravity"], {"manual": 1, "auto": 0})
        self.assertEqual(by_skill["alpha"]["total_count"], 3)
        self.assertEqual(by_skill["alpha"]["referenced_by"], ["AGENTS.md"])

        # push: claude 0/1, codex 1/0, agy 0/1 -> manual=1, auto=2; "git push", "commit・push", and vendored "push access" NOT counted!
        self.assertEqual(by_skill["push"]["lines"], 7)
        self.assertEqual(by_skill["push"]["ref_lines"], 0)
        self.assertEqual(by_skill["push"]["by_tool"]["claude"], {"manual": 0, "auto": 1})
        self.assertEqual(by_skill["push"]["by_tool"]["codex"], {"manual": 1, "auto": 0})
        self.assertEqual(by_skill["push"]["by_tool"]["antigravity"], {"manual": 0, "auto": 1})
        self.assertEqual(by_skill["push"]["total_count"], 3)
        self.assertEqual(by_skill["push"]["referenced_by"], ["alpha"])

        # pull: only hooks/remind.sh ("Run the pull skill") matches; "/pull/12", "After a pull", and vendored "pull request" ignored!
        self.assertEqual(by_skill["pull"]["referenced_by"], ["hooks/remind.sh"])

        # beta-helper: referenced from alpha/scripts/invoke.py
        self.assertEqual(by_skill["beta-helper"]["referenced_by"], ["alpha"])

        # herdr: vendored, referenced by hooks/remind.sh (script comment "# ... $herdr" ignored)
        self.assertEqual(by_skill["herdr"]["scope"], "vendored")
        self.assertEqual(by_skill["herdr"]["referenced_by"], ["hooks/remind.sh"])

        # Markdown output formats Lines as N+M when references/*.md exist and N otherwise
        md_code, md_out, md_err = run_inventory(
            "--root",
            str(self.repo),
            "--claude-projects-dir",
            str(self.base / "claude_projects"),
            "--codex-sessions-dir",
            str(self.base / "codex_sessions"),
            "--antigravity-dir",
            str(agy_root),
        )
        self.assertEqual(md_code, 0, md_err)
        self.assertIn("| Desc | Lines | Claude |", md_out)
        self.assertIn("| repo | alpha | own | 11 | 6+3 |", md_out)
        self.assertIn("| repo | push | own | 12 | 7 |", md_out)

    def test_audit_queue_lists_own_skills_with_the_longest_unaudited_first(self) -> None:
        note = self.base / "history.md"
        note.write_text(
            "- [[2026-12-20]]\n"
            "  - 単発リファクタ: `alpha`・`pull`（`repo` `abc1234`）\n"
            "  - 単発リファクタ: `repo` `AGENTS.md`（`def5678`）\n"
            "    - 見送り: `push`\n"
            "- [[2026-12-01]]\n"
            "  - 単発リファクタ: `beta-helper`（変更なし）\n"
            "  - 単発リファクタ: `alpha`\n",
            encoding="utf-8",
        )
        code, out, err = run_inventory(
            "--root",
            str(self.repo),
            "--claude-projects-dir",
            str(self.base / "none"),
            "--codex-sessions-dir",
            str(self.base / "none"),
            "--antigravity-dir",
            "",
            "--history-note",
            str(note),
            "--audit-queue",
        )
        self.assertEqual(code, 0, err)
        rows = [[c.strip() for c in line.strip("|").split("|")] for line in out.splitlines() if line.startswith("| repo |")]
        self.assertEqual(
            [(r[1], r[-1]) for r in rows],
            [("push", "-"), ("beta-helper", "2026-12-01"), ("alpha", "2026-12-20"), ("pull", "2026-12-20")],
        )

    def test_missing_roots_exits_nonzero(self) -> None:
        with mock.patch.object(skill_inventory, "discover_default_roots", return_value=[]):
            code, _, err = run_inventory("--antigravity-dir", "")
        self.assertEqual(code, 1)
        self.assertIn("no skill repository roots found", err)


if __name__ == "__main__":
    unittest.main()
