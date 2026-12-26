import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "search-sessions.sh"


def make_agy_db(root: Path, rows: list[tuple[str, str, str, str | None, int]], *, wal: bool = False) -> Path:
    db = root / "conversation_summaries.db"
    con = sqlite3.connect(db)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute(
        "CREATE TABLE conversation_summaries "
        "(conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INT)"
    )
    con.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    return db


def write_agy_transcript(root: Path, cid: str, records: list[dict]) -> Path:
    p = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return p


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class SearchSessionsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.proj = self.base / "proj"
        self.other = self.base / "other"
        self.proj.mkdir()
        self.other.mkdir()

    def search(self, *args: str, env_extra: dict[str, str] | None = None) -> list[list[str]]:
        env = {
            **os.environ,
            "SS_CLAUDE_ROOT": str(self.base / "claude"),
            "SS_CODEX_ROOT": str(self.base / "codex"),
            "SS_AGY_ROOTS": f"{self.base / 'agy1'}:{self.base / 'agy2'}",
            "CLAUDE_CODE_SESSION_ID": "",
            "CODEX_THREAD_ID": "",
            "ANTIGRAVITY_CONVERSATION_ID": "",
            **(env_extra or {}),
        }
        res = subprocess.run([str(SCRIPT), *args], capture_output=True, text=True, env=env, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        return [line.split("\t") for line in res.stdout.splitlines() if line]

    def test_searches_agy_with_wal_db_delegation_hits_and_exclusions(self) -> None:
        agy = self.base / "agy1"
        agy.mkdir()
        # Direct user prompt mentioning PR-42 (wrapped in CLI tags whose metadata must not count as prompt_hits)
        write_agy_transcript(
            agy,
            "conv-direct",
            [
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": "<USER_REQUEST>\nFix PR-42 login bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nmeta-noise\n</ADDITIONAL_METADATA>",
                }
            ],
        )
        # Delegated session: prompt only points to brief file, GENERIC read_file holds PR-42
        write_agy_transcript(
            agy,
            "conv-delegated",
            [
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": "<USER_REQUEST>\n次のファイルの依頼を読んで: /tmp/brief.md\n</USER_REQUEST>",
                },
                {"type": "GENERIC", "source": "MODEL", "content": "対象: PR-42"},
            ],
        )
        # Subagent, calling session itself, and another project
        for cid in ("conv-sub", "conv-self", "conv-other"):
            write_agy_transcript(
                agy,
                cid,
                [{"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "PR-42"}],
            )

        db = make_agy_db(
            agy,
            [
                ("conv-direct", "Direct", json.dumps([f"file://{self.proj}"]), "", 0),
                ("conv-delegated", "Delegated", json.dumps([f"file://{self.proj}"]), None, 0),
                ("conv-sub", "Sub", json.dumps([f"file://{self.proj}"]), "conv-direct", 1),
                ("conv-self", "Self", json.dumps([f"file://{self.proj}"]), "", 0),
                ("conv-other", "Other", json.dumps([f"file://{self.other}"]), "", 0),
            ],
            wal=True,
        )

        # Simulate a read-only directory (sandbox) around a WAL database
        os.chmod(db, 0o444)
        os.chmod(agy, 0o555)
        try:
            rows = self.search(
                "--cwd",
                str(self.proj),
                "PR-42",
                env_extra={"ANTIGRAVITY_CONVERSATION_ID": "conv-self"},
            )
            all_rows = self.search(
                "--all",
                "PR-42",
                env_extra={"ANTIGRAVITY_CONVERSATION_ID": "conv-self"},
            )
            meta_rows = self.search("--all", "meta-noise")
        finally:
            os.chmod(agy, 0o755)
            os.chmod(db, 0o644)

        self.assertEqual(
            [(r[0], r[1], r[3], r[4], r[5], r[6]) for r in rows],
            [
                ("agy", "conv-direct", "1", "1", str(self.proj), "Fix PR-42 login bug"),
                ("agy", "conv-delegated", "0", "1", str(self.proj), "次のファイルの依頼を読んで: /tmp/brief.md"),
            ],
        )
        self.assertEqual({r[1] for r in all_rows}, {"conv-direct", "conv-delegated", "conv-other"})
        # Stripped <ADDITIONAL_METADATA> matches raw grep, so prompt_hits and user_hits stay 0
        self.assertEqual([(r[1], r[3], r[4]) for r in meta_rows], [("conv-direct", "0", "0")])

    def test_script_avoids_here_documents(self) -> None:
        self.assertNotIn("<<", SCRIPT.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
