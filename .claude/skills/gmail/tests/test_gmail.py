#!/usr/bin/env python3
"""Tests for scripts/gmail.py.

Run with: python3 -B .claude/skills/gmail/tests/test_gmail.py
"""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import gmail  # noqa: E402


def completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gws"], returncode, stdout, stderr)


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = gmail.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TestGmail(unittest.TestCase):
    def test_mail_content_with_auth_keywords_does_not_false_positive_auth_error(self) -> None:
        payload = {
            "messages": [
                {
                    "id": "m1",
                    "from": "alerts@example.com",
                    "subject": "CI failed: 401 Unauthorized / token expired / invalid_grant",
                    "date": "Fri, 20 Nov 2026 01:00:00 +0000",
                }
            ],
            "resultSizeEstimate": 1,
        }
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, json.dumps(payload))):
            code, out, err = run_cli("search", "--query", "from:alerts")

        self.assertEqual(code, 0, err)
        self.assertIn("token expired", out)
        self.assertEqual(err, "")

        # Hex message ID containing "403" + "author" on exit 1 must not false-positive as AUTH_ERROR.
        with mock.patch.object(
            gmail.subprocess,
            "run",
            return_value=completed(1, "", "Error: message 19403a8b2c1d4e5f not found for author@example.com"),
        ):
            code_nf, _, err_nf = run_cli("get", "19403a8b2c1d4e5f")
        self.assertEqual(code_nf, 1)
        self.assertNotIn("AUTH_ERROR", err_nf)

        # Malformed/NDJSON output on exit 0 with mail subject keywords must report parse error, not AUTH_ERROR.
        ndjson = '{"messages":[{"id":"m1","subject":"token expired"}]}\n{"messages":[]}\n'
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, ndjson)):
            code_nd, _, err_nd = run_cli("search", "--query", "from:alerts")
        self.assertEqual(code_nd, 1)
        self.assertNotIn("AUTH_ERROR", err_nd)

    def test_real_auth_errors_return_exit_2(self) -> None:
        err_json = json.dumps({"error": {"code": 403, "message": "Request had insufficientPermissions"}})
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(2, err_json)):
            code, _, err = run_cli("search", "--query", "is:unread")
        self.assertEqual(code, 2)
        self.assertIn("AUTH_ERROR", err)

        with mock.patch.object(gmail.subprocess, "run", return_value=completed(1, "", "Error: Failed to get token")):
            code2, _, err2 = run_cli("search", "--query", "is:unread")
        self.assertEqual(code2, 2)
        self.assertIn("AUTH_ERROR", err2)

    def test_search_table_escapes_cells_and_handles_zero_hits(self) -> None:
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, "No messages found")):
            code0, out0, _ = run_cli("search", "--query", "in:spam", "--format", "table")
        self.assertEqual(code0, 0)
        self.assertEqual(out0.strip(), "対象のメールはありません。")

        # gws >=0.22 prints "No messages found" to stderr with empty stdout.
        with mock.patch.object(
            gmail.subprocess,
            "run",
            return_value=completed(0, "", "Using keyring backend: keyring\nNo messages found matching query"),
        ):
            code0_json, out0_json, _ = run_cli("search", "--query", "in:spam", "--format", "json")
        self.assertEqual(code0_json, 0)
        self.assertEqual(json.loads(out0_json)["resultSizeEstimate"], 0)

        payload = {
            "messages": [
                {
                    "id": "m1",
                    "from": '"Shop | Official" <shop@example.com>',
                    "subject": "Sale\nNow | 50%",
                    "date": "Bad | Date",
                }
            ],
            "resultSizeEstimate": 80,
        }
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, json.dumps(payload))):
            code, out, _ = run_cli("search", "--query", "in:spam", "--format", "table", "--heading", "迷惑メール")

        self.assertEqual(code, 0)
        self.assertIn("## 迷惑メール", out)
        self.assertIn(r"| 1 | \"Shop \| Official\" <shop@example.com> | Sale Now \| 50% | Bad \| Date | `m1` |".replace(r"\"", '"'), out)
        self.assertIn("（全 80 件中、最新 1 件を表示）", out)

        # Warn when hitting --max even if resultSizeEstimate is omitted or not > shown.
        capped = {"messages": [{"id": "m1", "subject": "   "}, {"id": "m2", "subject": "B"}]}
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, json.dumps(capped))):
            code_cap, out_cap, _ = run_cli("search", "--query", "is:unread", "--max", "2", "--format", "table")
        self.assertEqual(code_cap, 0)
        self.assertIn("| (件名なし) |", out_cap)
        self.assertIn("（取得上限 2 件に達したため、未表示のメールがある可能性があります）", out_cap)

    def test_search_resolves_custom_user_labels_only_when_needed(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "+triage" in cmd:
                return completed(
                    0,
                    json.dumps({
                        "messages": [
                            {
                                "id": "m1",
                                "from": "billing@example.com",
                                "subject": "Invoice",
                                "date": "Fri, 20 Nov 2026 01:00:00",
                                "labels": ["INBOX", "Label_42"],
                            }
                        ],
                        "resultSizeEstimate": 1,
                    }),
                )
            return completed(
                0,
                json.dumps({"labels": [{"id": "Label_42", "name": "Receipts/2026", "type": "user"}]}),
            )

        with mock.patch.object(gmail.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli("search", "--query", "invoice", "--labels")

        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 2)
        self.assertIn("受信トレイ, Receipts/2026", out)
        self.assertIn("2026-11-20 10:00", out)

    def test_get_html_strips_head_and_does_not_inline_attached_eml_body(self) -> None:
        msg = {
            "id": "m1",
            "labelIds": ["INBOX", "UNREAD"],
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "   "},
                    {"name": "From", "value": "sender@example.com"},
                    {"name": "To", "value": "recipient@example.com"},
                    {"name": "Date", "value": "Fri, 20 Nov 2026 00:00:00 +0000"},
                ],
                "mimeType": "multipart/mixed",
                "parts": [
                    {
                        "mimeType": "text/plain",
                        "body": {"data": b64url("  \r\n  ")},
                    },
                    {
                        "mimeType": "text/html",
                        "body": {
                            "data": b64url("<html><head><title>HiddenTitle</title><style>.x{}</style></head><body><p>Hello</p><p>World</p></body></html>"),
                        },
                    },
                    {
                        "filename": "forwarded.eml",
                        "mimeType": "message/rfc822",
                        "body": {"size": 2048},
                        "parts": [
                            {
                                "mimeType": "text/plain",
                                "body": {"data": b64url("LEAKED_ATTACHED_EML_BODY")},
                            }
                        ],
                    },
                ],
            },
        }
        with mock.patch.object(gmail.subprocess, "run", return_value=completed(0, json.dumps(msg))):
            code, out, err = run_cli("get", "m1", "--max-body", "5")

        self.assertEqual(code, 0, err)
        self.assertIn("- **件名**: (件名なし)", out)
        self.assertNotIn("HiddenTitle", out)
        self.assertNotIn("LEAKED_ATTACHED_EML_BODY", out)
        self.assertIn("Hello\n...(省略)", out)
        self.assertIn("| forwarded.eml | message/rfc822 | 2.0 KB |", out)

    def test_modify_resolves_user_label_names_chunks_and_deduplicates(self) -> None:
        sent_bodies: list[dict] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            if "labels" in cmd and "list" in cmd:
                return completed(
                    0,
                    json.dumps({"labels": [{"id": "Label_99", "name": "領収書", "type": "user"}]}),
                )
            if "batchModify" in cmd:
                body = json.loads(cmd[cmd.index("--json") + 1])
                sent_bodies.append(body)
                return completed(0, "")
            raise AssertionError(f"unexpected cmd: {cmd}")

        ids = [f"id_{i}" for i in range(105)] + ["id_0"]
        with mock.patch.object(gmail.subprocess, "run", side_effect=fake_run):
            code, out, err = run_cli(
                "modify",
                "--ids",
                *ids,
                "--add",
                "領収書",
                "--remove",
                "INBOX",
                "--remove",
                "未読",
            )

        self.assertEqual(code, 0, err)
        self.assertEqual(len(sent_bodies), 2)
        self.assertEqual(len(sent_bodies[0]["ids"]), 100)
        self.assertEqual(len(sent_bodies[1]["ids"]), 5)
        self.assertEqual(sent_bodies[0]["addLabelIds"], ["Label_99"])
        self.assertEqual(sent_bodies[0]["removeLabelIds"], ["INBOX", "UNREAD"])
        self.assertIn("- **対象件数**: 105件", out)

    def test_modify_rejects_unknown_label_with_exit_2(self) -> None:
        with mock.patch.object(
            gmail.subprocess,
            "run",
            return_value=completed(0, json.dumps({"labels": []})),
        ):
            code, _, err = run_cli("modify", "--ids", "m1", "--add", "NonExistentLabel")
        self.assertEqual(code, 2)
        self.assertIn("不明なラベル", err)

    def test_trash_stops_immediately_on_first_auth_error_and_reports_partial_failures(self) -> None:
        calls = 0

        def auth_fail_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            nonlocal calls
            calls += 1
            return completed(2, "", "Using keyring backend: keyring\nError: Gmail auth failed")

        with mock.patch.object(gmail.subprocess, "run", side_effect=auth_fail_run):
            code, _, err_auth = run_cli("trash", "s1", "s2", "s3")
        self.assertEqual(code, 2)
        self.assertEqual(calls, 1)
        self.assertIn("AUTH_ERROR", err_auth)

        def partial_fail_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            params = json.loads(cmd[cmd.index("--params") + 1])
            if params["id"] == "s2":
                return completed(1, "", "not found")
            return completed(0, "{}")

        with mock.patch.object(gmail.subprocess, "run", side_effect=partial_fail_run):
            code2, out2, _ = run_cli("trash", "s1", "s2", "s1")
        self.assertEqual(code2, 1)
        self.assertIn("- **対象件数**: 2件", out2)
        self.assertIn("- **処理成功**: 1件", out2)
        self.assertIn("- **失敗ID**: s2", out2)

    def test_validation_and_gws_cmd_fallback(self) -> None:
        code_max, _, _ = run_cli("search", "--query", "x", "--max", "0")
        self.assertEqual(code_max, 2)
        code_body, _, _ = run_cli("get", "m1", "--max-body", "-1")
        self.assertEqual(code_body, 2)

        with mock.patch.object(gmail.shutil, "which", return_value=None):
            self.assertEqual(gmail.gws_cmd(["auth", "status"]), ["mise", "exec", "--", "gws", "auth", "status"])


if __name__ == "__main__":
    unittest.main()
