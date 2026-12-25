#!/usr/bin/env python3
"""Tests for scripts/inbox.py.

Run with: /usr/bin/env python3 -B -I .claude/skills/cleanup-inbox-mail/tests/test_inbox.py
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inbox  # noqa: E402


def completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gws"], returncode, stdout, stderr)


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = inbox.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def is_verify_list_cmd(cmd: list[str]) -> bool:
    return "users" in cmd and "messages" in cmd and "list" in cmd


def list_params(cmd: list[str]) -> dict:
    return json.loads(cmd[cmd.index("--params") + 1])


class TestInbox(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "last.json"
        patcher = mock.patch.object(inbox, "STATE", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fetch_formats_tables_escapes_cells_and_saves_state(self) -> None:
        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            query = cmd[cmd.index("--query") + 1]
            if query == "in:spam":
                return completed(
                    0,
                    json.dumps(
                        {
                            "messages": [
                                {
                                    "id": "s1",
                                    "from": '"Spam | Co" <spam@example.com>',
                                    "subject": "Win\r\nBig | Now",
                                    "date": "Fri, 20 Nov 2026 01:00:00 +0000",
                                },
                                {
                                    "id": "s2",
                                    "from": "<raw@example.com>",
                                    "subject": "   ",
                                    "date": "Fri, 20 Nov 2026 03:00:00 +0000",
                                },
                            ]
                        }
                    ),
                )
            return completed(0, "", "Using keyring backend: keyring\nNo messages found matching query")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("fetch", "spam", "promotions")

        self.assertEqual(code, 0, err)
        self.assertIn("## 削除対象（迷惑メール 2件）", out)
        # s2 (12:00 JST) sorted before s1 (10:00 JST)
        self.assertLess(out.index("s2"), out.index("s1"))
        self.assertIn("| 1 | raw@example.com | (件名なし) | 2026-11-20 12:00 | [開く](https://mail.google.com/mail/u/0/#trash/s2) |", out)
        self.assertIn("| 2 | Spam \\| Co | Win Big \\| Now | 2026-11-20 10:00 | [開く](https://mail.google.com/mail/u/0/#trash/s1) |", out)
        self.assertIn("### プロモーション（0件）\n\n対象のメールはありません", out)
        self.assertTrue(out.strip().endswith("COUNTS spam=2 promotions=0"))
        self.assertEqual(json.loads(self.state.read_text()), {"spam": ["s2", "s1"], "promotions": []})

    def test_fetch_warns_when_hitting_max_fetch_limit(self) -> None:
        msgs = [
            {"id": f"m{i}", "from": "a@example.com", "subject": f"S{i}", "date": "Fri, 20 Nov 2026 01:00:00 +0000"}
            for i in range(inbox.MAX_FETCH)
        ]
        with mock.patch.object(inbox.subprocess, "run", return_value=completed(0, json.dumps({"messages": msgs}))):
            code, out, _ = run_cli("fetch", "purchases")

        self.assertEqual(code, 0)
        self.assertIn("取得上限（100件）に達しているため", out)
        self.assertIn("#all/m0", out)

    def test_fetch_auth_error_exits_1_and_removes_stale_state(self) -> None:
        self.state.write_text(json.dumps({"spam": ["stale_id"]}))
        err_json = json.dumps({"error": {"code": 401, "message": "Failed to get token"}})
        with mock.patch.object(inbox.subprocess, "run", return_value=completed(2, err_json)):
            code, _, err = run_cli("fetch", "spam")

        self.assertEqual(code, 1)
        self.assertIn("gws error (in:spam)", err)
        self.assertFalse(self.state.exists())

    def test_fetch_timeout_exits_1_cleanly(self) -> None:
        with mock.patch.object(inbox.subprocess, "run", side_effect=subprocess.TimeoutExpired("gws", 60)):
            code, _, err = run_cli("fetch", "spam")

        self.assertEqual(code, 1)
        self.assertIn("gws timeout", err)

    def test_apply_normal_and_skips_requery_for_empty_categories(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1"], "purchases": ["p1", "p2"], "social": []}))
        verify_calls: list[dict] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            if is_verify_list_cmd(cmd):
                params = list_params(cmd)
                verify_calls.append(params)
                if params["q"] == "in:spam":
                    return completed(0, json.dumps({"resultSizeEstimate": 0}))
                # One brand-new message arrived during apply
                return completed(0, json.dumps({"messages": [{"id": "p_new"}]}))
            # Write call returning a message body containing the literal word "error" must not false-positive
            return completed(0, json.dumps({"id": "s1", "snippet": 'fixing "error" in logs'}))

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("apply")

        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(p["q"] for p in verify_calls), ["category:purchases is:unread", "in:spam"])
        spam_params = next(p for p in verify_calls if p["q"] == "in:spam")
        purchases_params = next(p for p in verify_calls if p["q"] == "category:purchases is:unread")
        self.assertIs(spam_params.get("includeSpamTrash"), True)
        self.assertNotIn("includeSpamTrash", purchases_params)
        self.assertIn("- **迷惑メール削除**: 1件 ✅", out)
        self.assertIn("- **購入アーカイブ**: 2件 ✅（処理中に新着 1件、未処理）", out)
        self.assertIn("- **ソーシャル**: 対象なし", out)
        self.assertNotIn("## gwsエラー", out)
        self.assertFalse(self.state.exists())

    def test_apply_partial_failure_returns_exit_1_and_cleans_state(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1", "s2"]}))

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            if is_verify_list_cmd(cmd):
                return completed(0, json.dumps({"messages": [{"id": "s2"}]}))
            if "s2" in " ".join(cmd):
                return completed(1, "", "Using keyring backend: keyring\npermission failure on message")
            return completed(0, "{}")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, _ = run_cli("apply")

        self.assertEqual(code, 1)
        self.assertIn("1件 ✅ / 失敗 1件 ❌ (s2)", out)
        self.assertIn("## gwsエラー", out)
        self.assertIn("permission failure on message", out)
        self.assertNotIn("Using keyring backend", out)
        self.assertFalse(self.state.exists())

    def test_apply_paginates_ndjson_verification_and_detects_failures_past_first_page(self) -> None:
        fetched = [f"m{i}" for i in range(inbox.MAX_FETCH)]
        self.state.write_text(json.dumps({"promotions": fetched}))
        page1 = json.dumps({
            "messages": [{"id": f"new_{i}"} for i in range(100)],
            "nextPageToken": "tok2",
        })
        # Failed ID m99 sits on page 2 along with 20 older unread messages; page 2 also has nextPageToken
        page2 = json.dumps({
            "messages": [{"id": "m99"}, *[{"id": f"old_{i}"} for i in range(20)]],
            "nextPageToken": "tok3",
        })

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            if is_verify_list_cmd(cmd):
                self.assertIn("--page-all", cmd)
                return completed(0, f"{page1}\n{page2}\n")
            return completed(1, json.dumps({"error": {"code": 500, "message": "Backend Error"}}))

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, _ = run_cli("apply")

        self.assertEqual(code, 1)
        self.assertIn("- **プロモーションアーカイブ**: 99件 ✅ / 失敗 1件 ❌ (m99)（上限外・新着 120件以上、未処理）", out)
        self.assertIn("## gwsエラー", out)

    def test_apply_stops_immediately_on_first_auth_error_and_preserves_state(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1", "s2", "s3"], "promotions": ["m1"]}))
        calls = 0

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            nonlocal calls
            calls += 1
            return completed(2, json.dumps({"error": {"code": 403, "message": "Request had insufficientPermissions"}}))

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("apply")

        self.assertEqual(code, 1)
        self.assertEqual(calls, 1)
        self.assertEqual(out, "")
        self.assertIn("gws auth error", err)
        self.assertTrue(self.state.exists())

    def test_apply_dry_run_preserves_state_and_does_not_call_gws(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1"], "social": ["c1"]}))
        with mock.patch.object(inbox.subprocess, "run") as mock_run:
            code, out, _ = run_cli("apply", "--dry-run")

        self.assertEqual(code, 0)
        mock_run.assert_not_called()
        self.assertIn("DRY trash", out)
        self.assertIn("DRY batchModify", out)
        self.assertTrue(self.state.exists())

    def test_apply_missing_or_corrupt_state_returns_exit_1(self) -> None:
        code, _, err = run_cli("apply")
        self.assertEqual(code, 1)
        self.assertIn("state file not found", err)

        self.state.write_text(json.dumps({"spam": "not-a-list"}))
        code_bad, _, err_bad = run_cli("apply")
        self.assertEqual(code_bad, 1)
        self.assertIn("invalid state format", err_bad)

    def test_apply_empty_state_does_not_crash(self) -> None:
        self.state.write_text("{}")
        with mock.patch.object(inbox.subprocess, "run") as mock_run:
            code, out, err = run_cli("apply")

        self.assertEqual(code, 0, err)
        mock_run.assert_not_called()
        self.assertIn("## クリーンアップ完了", out)
        self.assertFalse(self.state.exists())

    def test_gws_cmd_falls_back_to_mise_when_gws_not_on_path(self) -> None:
        with mock.patch.object(inbox.shutil, "which", return_value=None):
            self.assertEqual(inbox.gws_cmd(["gmail", "+triage"]), ["mise", "exec", "--", "gws", "gmail", "+triage"])
        with mock.patch.object(inbox.shutil, "which", return_value="/opt/bin/gws"):
            self.assertEqual(inbox.gws_cmd(["gmail", "+triage"]), ["gws", "gmail", "+triage"])

    def test_malformed_dates_naive_utc_unquoted_comma_and_angle_bracket_senders(self) -> None:
        msgs = [
            {
                "id": "m_bad",
                "from": '"<Support>" <support@example.com>',
                "subject": "Bad date",
                "date": "Yesterday | Urgent\nLine",
            },
            {
                "id": "m_naive",
                "from": "Acme, Inc. <plain@example.com>",
                "subject": "Naive UTC",
                "date": "Fri, 20 Nov 2026 01:00:30",
            },
            {
                "id": "m_earlier_sec",
                "from": "plain@example.com",
                "subject": "Same minute earlier second",
                "date": "Fri, 20 Nov 2026 01:00:05 +0000",
            },
        ]
        with mock.patch.object(inbox.subprocess, "run", return_value=completed(0, json.dumps({"messages": msgs}))):
            code, out, err = run_cli("fetch", "spam")

        self.assertEqual(code, 0, err)
        # Valid dates sort newest-first (01:00:30 before 01:00:05), and unparseable "Yesterday..." sinks last
        self.assertLess(out.index("m_naive"), out.index("m_earlier_sec"))
        self.assertLess(out.index("m_earlier_sec"), out.index("m_bad"))
        self.assertIn("| 1 | Acme, Inc. | Naive UTC | 2026-11-20 10:00 |", out)
        self.assertIn("| 3 | <Support> | Bad date | Yesterday \\| Urgent Line |", out)

    def test_apply_subset_categories_and_multi_exclude_ids_without_false_new_count(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1"], "purchases": ["p1"], "promotions": ["m1", "m2", "m3"]}))
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if is_verify_list_cmd(cmd):
                # m2 and m3 remain unread because they were intentionally excluded
                return completed(0, json.dumps({"messages": [{"id": "m2"}, {"id": "m3"}]}))
            return completed(0, "{}")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("apply", "--exclude", "m2", "m3", "promotions")

        self.assertEqual(code, 0, err)
        self.assertIn("- **プロモーションアーカイブ**: 1件 ✅（除外 2件）", out)
        self.assertNotIn("新着", out)
        self.assertNotIn("迷惑メール", out)
        self.assertNotIn("購入", out)
        write_cmds = [" ".join(c) for c in calls if not is_verify_list_cmd(c)]
        self.assertEqual(len(write_cmds), 1)
        self.assertIn('"ids": ["m1"]', write_cmds[0])

    def test_apply_backlog_over_max_fetch_is_not_mislabeled_as_pure_new_mail(self) -> None:
        fetched = [f"m{i}" for i in range(inbox.MAX_FETCH)]
        remaining_older = [{"id": f"old_{i}"} for i in range(50)]
        self.state.write_text(json.dumps({"promotions": fetched}))

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            if is_verify_list_cmd(cmd):
                return completed(0, json.dumps({"messages": remaining_older}))
            return completed(0, "{}")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("apply")

        self.assertEqual(code, 0, err)
        self.assertIn("- **プロモーションアーカイブ**: 100件 ✅（上限外・新着 50件、未処理）", out)

    def test_apply_rejects_unknown_args_unfetched_categories_and_unmatched_excludes(self) -> None:
        self.state.write_text(json.dumps({"spam": ["s1"], "promotions": ["m1"]}))
        code_bad_arg, _, err_bad_arg = run_cli("apply", "--bogus")
        self.assertEqual(code_bad_arg, 2)
        self.assertIn("unknown apply argument", err_bad_arg)

        code_cat_excl, _, err_cat_excl = run_cli("apply", "--exclude", "promotions")
        self.assertEqual(code_cat_excl, 2)
        self.assertIn("--exclude requires a message ID", err_cat_excl)

        code_unfetched, _, err_unfetched = run_cli("apply", "purchases")
        self.assertEqual(code_unfetched, 1)
        self.assertIn("category not in last fetch state", err_unfetched)

        # Excluding a row number or an ID from a non-targeted category must fail before touching mail
        with mock.patch.object(inbox.subprocess, "run") as mock_run:
            code_wrong_id, _, err_wrong_id = run_cli("apply", "promotions", "--exclude", "s1")
        self.assertEqual(code_wrong_id, 1)
        self.assertIn("excluded message ID not in target categories", err_wrong_id)
        mock_run.assert_not_called()
        # State is preserved when rejected before running jobs
        self.assertTrue(self.state.exists())

    def test_cross_category_overlap_is_not_double_counted_or_archived_when_keeping_purchases(self) -> None:
        shared = {
            "id": "p_shared",
            "from": "Shop <order@shop.example>",
            "subject": "Order receipt",
            "date": "Fri, 20 Nov 2026 02:00:00 +0000",
        }
        promo_only = {
            "id": "m_only",
            "from": "Sale <news@shop.example>",
            "subject": "Winter sale",
            "date": "Fri, 20 Nov 2026 03:00:00 +0000",
        }

        def fake_fetch(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            query = cmd[cmd.index("--query") + 1]
            if query == "category:purchases is:unread":
                return completed(0, json.dumps({"messages": [shared]}))
            if query == "category:promotions is:unread":
                return completed(0, json.dumps({"messages": [promo_only, shared]}))
            return completed(0, "", "No messages found")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_fetch):
            code_f, out_f, err_f = run_cli("fetch")

        self.assertEqual(code_f, 0, err_f)
        self.assertTrue(out_f.strip().endswith("COUNTS spam=0 purchases=1 social=0 promotions=1"))
        self.assertEqual(
            json.loads(self.state.read_text()),
            {"spam": [], "purchases": ["p_shared"], "social": [], "promotions": ["m_only"]},
        )

        calls: list[list[str]] = []

        def fake_apply(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if is_verify_list_cmd(cmd):
                # p_shared was kept via omitted `purchases`, so Gmail still returns it in promotions unread list
                return completed(0, json.dumps({"messages": [{"id": "p_shared"}]}))
            return completed(0, "{}")

        with mock.patch.object(inbox.subprocess, "run", side_effect=fake_apply):
            code_a, out_a, err_a = run_cli("apply", "spam", "social", "promotions")

        self.assertEqual(code_a, 0, err_a)
        write_cmds = [" ".join(c) for c in calls if not is_verify_list_cmd(c)]
        self.assertEqual(len(write_cmds), 1)
        self.assertIn('"ids": ["m_only"]', write_cmds[0])
        self.assertNotIn("p_shared", write_cmds[0])
        self.assertIn("- **プロモーションアーカイブ**: 1件 ✅", out_a)
        self.assertNotIn("新着", out_a)

    def test_help_exits_0(self) -> None:
        code, out, err = run_cli("--help")
        self.assertEqual(code, 0, err)
        self.assertIn("fetch [<cat>...]", out)


if __name__ == "__main__":
    unittest.main()
