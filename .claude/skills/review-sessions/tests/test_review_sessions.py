import datetime as dt
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
EXTRACT_SCRIPT = SKILL_DIR / "scripts" / "extract_sessions.py"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def run_script(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/usr/bin/env", "python3", "-B", "-I", str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def make_agy_db(agy_root: Path, rows: list[tuple[str, str, str, str | None, int]], *, wal: bool = False) -> Path:
    db_path = agy_root / "conversation_summaries.db"
    con = sqlite3.connect(db_path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute(
        "CREATE TABLE conversation_summaries "
        "(conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INT)"
    )
    con.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    return db_path


class ReviewSessionsTest(unittest.TestCase):
    def test_extract_normal_three_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ts = now_iso()

            claude_proj = root / "claude" / "proj-a"
            claude_proj.mkdir(parents=True)
            (claude_proj / "sess-1.jsonl").write_text(
                json.dumps({"type": "user", "timestamp": ts, "cwd": "/tmp/demo", "message": {"content": "hello claude"}})
                + "\n",
                encoding="utf-8",
            )

            codex_dir = root / "codex" / "2026"
            codex_dir.mkdir(parents=True)
            (codex_dir / "rollout-1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session_meta", "payload": {"id": "codex-1", "cwd": "/tmp/demo", "source": "cli"}}),
                        json.dumps({"type": "response_item", "timestamp": ts, "payload": {"type": "message", "role": "user", "content": "hello codex"}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            agy_root = root / "agy"
            logs = agy_root / "brain" / "conv-1" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": ts, "content": "hello agy"})
                + "\n",
                encoding="utf-8",
            )
            make_agy_db(agy_root, [("conv-1", "Demo", '["file:///tmp/demo"]', None, 0)])

            out = root / "out"
            proc = run_script(
                EXTRACT_SCRIPT,
                "--since", "7d",
                "--out", str(out),
                "--claude-dir", str(root / "claude"),
                "--codex-dir", str(root / "codex"),
                "--antigravity-dir", str(agy_root),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("sessions=3", proc.stdout)
            self.assertIn("1 claude / 1 codex / 1 antigravity", proc.stdout)
            self.assertTrue((out / "index.tsv").is_file())
            self.assertTrue((out / "batches.tsv").is_file())

    def test_extract_reads_wal_db_in_readonly_dir_and_filters_subagent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ts = now_iso()
            agy_root = root / "agy"
            for cid, text in (("conv-main", "main task"), ("conv-sub", "subagent task")):
                logs = agy_root / "brain" / cid / ".system_generated" / "logs"
                logs.mkdir(parents=True)
                (logs / "transcript.jsonl").write_text(
                    json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": ts, "content": text})
                    + "\n",
                    encoding="utf-8",
                )
            db_path = make_agy_db(
                agy_root,
                [
                    ("conv-main", "Main", '["file:///tmp/myproj"]', None, 0),
                    ("conv-sub", "Sub", '["file:///tmp/myproj"]', "conv-main", 1),
                ],
                wal=True,
            )

            os.chmod(db_path, 0o444)
            os.chmod(agy_root, 0o555)
            try:
                proc = run_script(
                    EXTRACT_SCRIPT,
                    "--since", "7d",
                    "--out", str(root / "out"),
                    "--claude-dir", str(root / "missing-claude"),
                    "--codex-dir", str(root / "missing-codex"),
                    "--antigravity-dir", str(agy_root),
                )
            finally:
                os.chmod(agy_root, 0o755)
                os.chmod(db_path, 0o644)

            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            self.assertIn("sessions=1", proc.stdout)
            self.assertIn("'subagent': 1", proc.stdout)
            self.assertIn("/tmp/myproj: 1 sessions", proc.stdout)

    def test_extract_warns_on_corrupt_antigravity_db(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ts = now_iso()
            agy_root = root / "agy"
            logs = agy_root / "brain" / "conv-1" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": ts, "content": "hi"})
                + "\n",
                encoding="utf-8",
            )
            (agy_root / "conversation_summaries.db").write_bytes(b"not a sqlite db")

            proc = run_script(
                EXTRACT_SCRIPT,
                "--since", "7d",
                "--out", str(root / "out"),
                "--claude-dir", str(root / "missing-claude"),
                "--codex-dir", str(root / "missing-codex"),
                "--antigravity-dir", str(agy_root),
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("WARNING: failed to read", proc.stderr)

    def test_antigravity_self_run_ignores_read_file_and_skips_run_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ts = now_iso()
            agy_root = root / "agy"

            audit_logs = agy_root / "brain" / "conv-audit" / ".system_generated" / "logs"
            audit_logs.mkdir(parents=True)
            (audit_logs / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": ts, "content": "audit skill"}),
                        json.dumps({
                            "type": "PLANNER_RESPONSE",
                            "created_at": ts,
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": "/tmp/dotfiles/.claude/skills/review-sessions/scripts/extract_sessions.py"}}
                            ],
                        }),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            self_logs = agy_root / "brain" / "conv-self" / ".system_generated" / "logs"
            self_logs.mkdir(parents=True)
            (self_logs / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": ts, "content": "check last week"}),
                        json.dumps({
                            "type": "PLANNER_RESPONSE",
                            "created_at": ts,
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": "python3 /tmp/review-sessions/scripts/extract_sessions.py --out /tmp/o"}}
                            ],
                        }),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            proc = run_script(
                EXTRACT_SCRIPT,
                "--since", "7d",
                "--out", str(root / "out"),
                "--claude-dir", str(root / "missing-claude"),
                "--codex-dir", str(root / "missing-codex"),
                "--antigravity-dir", str(agy_root),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("sessions=1", proc.stdout)
            self.assertIn("'self_run': 1", proc.stdout)
            index_text = (root / "out" / "index.tsv").read_text(encoding="utf-8")
            self.assertIn("conv-audit", index_text)
            self.assertNotIn("conv-self", index_text)


if __name__ == "__main__":
    unittest.main()
