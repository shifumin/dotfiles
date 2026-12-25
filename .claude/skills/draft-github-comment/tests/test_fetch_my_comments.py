#!/usr/bin/env python3
"""Unit tests for draft-github-comment/scripts/fetch_my_comments.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "fetch_my_comments.py"
SPEC = importlib.util.spec_from_file_location("fetch_my_comments", SCRIPT_PATH)
assert SPEC and SPEC.loader
fmc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fmc)


class TestFetchMyComments(unittest.TestCase):
    def test_normalize_login_and_validate_repo(self) -> None:
        self.assertEqual(fmc.normalize_login("@Alice"), "alice")
        self.assertEqual(fmc.normalize_login("coderabbitai[bot]"), "coderabbitai")
        self.assertEqual(fmc.normalize_login(" @CodeRabbitAI[bot] "), "coderabbitai")
        self.assertEqual(fmc.normalize_login("app/renovate"), "renovate")
        self.assertEqual(fmc.normalize_login("@app/dependabot[bot]"), "dependabot")
        self.assertEqual(fmc.normalize_login(""), "")

        self.assertEqual(fmc.validate_repo("owner/repo.name-1_2"), "owner/repo.name-1_2")
        for bad in ["", "owner", "owner/repo/extra", "https://github.com/o/r", "../repo", "owner/.."]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    fmc.validate_repo(bad)

    def test_cli_validation_errors(self) -> None:
        for argv in [
            ["--repo", "bad/repo/path"],
            ["--repo", "o/r", "--pr", "0"],
            ["--repo", "o/r", "--pr", "-3"],
            ["--repo", "o/r", "--limit", "0"],
            ["--repo", "o/r", "--max-prs", "0"],
        ]:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as ctx:
                    fmc.main(argv)
                self.assertIn("Error:", str(ctx.exception))

    def test_multi_reply_thread_and_review_body_target(self) -> None:
        responses = {
            ("api", "--paginate", "--slurp", "repos/o/r/pulls/10/comments"): json.dumps([
                [
                    {
                        "id": 1,
                        "in_reply_to_id": None,
                        "user": {"login": "alice"},
                        "created_at": "2026-12-01T10:00:00Z",
                        "html_url": "https://github.com/o/r/pull/10#discussion_r1",
                        "body": "Initial question",
                    },
                    {
                        "id": 2,
                        "in_reply_to_id": 1,
                        "user": {"login": "me"},
                        "created_at": "2026-12-01T10:05:00Z",
                        "html_url": "https://github.com/o/r/pull/10#discussion_r2",
                        "body": "Reply to alice",
                    },
                ],
                [
                    {
                        "id": 3,
                        "in_reply_to_id": 1,
                        "user": {"login": "bob"},
                        "created_at": "2026-12-01T10:10:00Z",
                        "html_url": "https://github.com/o/r/pull/10#discussion_r3",
                        "body": "Follow-up from bob",
                    },
                    {
                        "id": 4,
                        "in_reply_to_id": 1,
                        "user": {"login": "me"},
                        "created_at": "2026-12-01T10:15:00Z",
                        "html_url": "https://github.com/o/r/pull/10#discussion_r4",
                        "body": "Reply to bob",
                    },
                ],
            ]),
            ("api", "--paginate", "--slurp", "repos/o/r/pulls/10/reviews"): json.dumps([
                [
                    {
                        "user": {"login": "me"},
                        "submitted_at": "2026-12-01T11:00:00Z",
                        "html_url": "https://github.com/o/r/pull/10#pullrequestreview-9",
                        "body": "LGTM, verified locally",
                    }
                ]
            ]),
            ("api", "--paginate", "--slurp", "repos/o/r/issues/10/comments"): "[]",
        }

        def fake_run_gh(args: list[str]) -> str:
            return responses[tuple(args)]

        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh):
            items = fmc.fetch_pr_comments("o/r", 10, "me", kind_hint="pr", author_login="charlie")

        by_url = {it["html_url"].rsplit("#", 1)[1]: it for it in items}
        self.assertEqual(by_url["discussion_r2"]["target_user"], "alice")
        self.assertEqual(by_url["discussion_r4"]["target_user"], "bob")
        self.assertEqual(by_url["pullrequestreview-9"]["target_user"], "charlie")

        # On user's own PR, review_body should not set self as target_user.
        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh):
            own_items = fmc.fetch_pr_comments("o/r", 10, "me", kind_hint="pr", author_login="me")
        own_by_url = {it["html_url"].rsplit("#", 1)[1]: it for it in own_items}
        self.assertEqual(own_by_url["pullrequestreview-9"]["target_user"], "")

    def test_blockquote_and_mention_target_and_bot_priority(self) -> None:
        def fake_run_gh(args: list[str]) -> str:
            key = tuple(args)
            if key == ("api", "user", "--jq", ".login"):
                return "me\n"
            if key[:2] == ("pr", "list"):
                return json.dumps([{"number": 20, "author": {"login": "me"}}])
            if key[:2] == ("issue", "list"):
                return "[]"
            if key == ("api", "--paginate", "--slurp", "repos/o/r/pulls/20/comments"):
                return "[]"
            if key == ("api", "--paginate", "--slurp", "repos/o/r/pulls/20/reviews"):
                return json.dumps([
                    [
                        {
                            "user": {"login": "coderabbitai[bot]"},
                            "submitted_at": "2026-12-02T09:00:00Z",
                            "html_url": "https://github.com/o/r/pull/20#pullrequestreview-1",
                            "body": "### Nitpick comments\nConsider extracting helper_fn for clarity.",
                        }
                    ]
                ])
            if key == ("api", "--paginate", "--slurp", "repos/o/r/issues/20/comments"):
                return json.dumps([
                    [
                        {
                            "id": 10,
                            "user": {"login": "codecov[bot]"},
                            "created_at": "2026-12-02T09:01:00Z",
                            "html_url": "https://github.com/o/r/pull/20#issuecomment-10",
                            "body": "Coverage: 99.1%",
                        },
                        {
                            "id": 11,
                            "user": {"login": "me"},
                            "created_at": "2026-12-02T09:05:00Z",
                            "html_url": "https://github.com/o/r/pull/20#issuecomment-11",
                            "body": "Rebased onto main",
                        },
                        {
                            "id": 12,
                            "user": {"login": "me"},
                            "created_at": "2026-12-02T09:10:00Z",
                            "html_url": "https://github.com/o/r/pull/20#issuecomment-12",
                            "body": "> Consider extracting helper_fn for clarity.\n\nExtracted in abc1234",
                        },
                        {
                            "id": 13,
                            "user": {"login": "alice"},
                            "created_at": "2026-12-02T09:12:00Z",
                            "html_url": "https://github.com/o/r/pull/20#issuecomment-13",
                            "body": "Could you check staging too?",
                        },
                        {
                            "id": 14,
                            "user": {"login": "me"},
                            "created_at": "2026-12-02T09:15:00Z",
                            "html_url": "https://github.com/o/r/pull/20#issuecomment-14",
                            "body": "@alice Checked on staging!",
                        },
                    ]
                ])
            raise AssertionError(f"Unexpected gh call: {args}")

        buf = io.StringIO()
        # Pass GraphQL-style login without [bot] and with leading @ to verify normalization.
        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh), contextlib.redirect_stdout(buf):
            fmc.main(["--repo", "o/r", "--target-user", "@coderabbitai", "--limit", "3"])

        out = buf.getvalue()
        lines = [ln for ln in out.splitlines() if ln.startswith("#20 ")]
        self.assertEqual(len(lines), 3)
        # First entry must be the blockquote reply matched to coderabbitai[bot]
        self.assertIn("[issue_comment to=@coderabbitai[bot]]", lines[0])
        self.assertIn("issuecomment-12", lines[0])
        # General PR comment after codecov[bot] must NOT be mislabeled to=@codecov[bot]
        self.assertTrue(any("[issue_comment] https://github.com/o/r/pull/20#issuecomment-11" in ln for ln in lines))
        # @alice mention is attributed to alice
        self.assertTrue(
            any("[issue_comment to=@alice] https://github.com/o/r/pull/20#issuecomment-14" in ln for ln in lines)
        )

    def test_issue_number_skips_reviews_after_pulls_404_and_issue_list_fallback(self) -> None:
        calls: list[tuple[str, ...]] = []

        def fake_run_gh(args: list[str]) -> str:
            key = tuple(args)
            calls.append(key)
            if key == ("api", "user", "--jq", ".login"):
                return "me\n"
            if key[:2] == ("pr", "list"):
                return "[]"
            if key[:2] == ("issue", "list"):
                return json.dumps([{"number": 88, "author": {"login": "dana"}}])
            if key == ("api", "--paginate", "--slurp", "repos/o/r/pulls/77/comments"):
                raise fmc.GhCommandError(args, "gh: Not Found (HTTP 404)")
            if key == ("api", "--paginate", "--slurp", "repos/o/r/issues/77/comments"):
                return json.dumps([
                    {
                        "id": 1,
                        "user": {"login": "me"},
                        "created_at": "2026-12-03T01:00:00Z",
                        "html_url": "https://github.com/o/r/issues/77#issuecomment-1",
                        "body": "Comment on issue 77",
                    }
                ])
            if key == ("api", "--paginate", "--slurp", "repos/o/r/issues/88/comments"):
                return json.dumps([
                    {
                        "id": 2,
                        "user": {"login": "me"},
                        "created_at": "2026-12-02T01:00:00Z",
                        "html_url": "https://github.com/o/r/issues/88#issuecomment-2",
                        "body": "Comment on issue 88",
                    }
                ])
            raise AssertionError(f"Unexpected gh call: {args}")

        buf = io.StringIO()
        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh), contextlib.redirect_stdout(buf):
            fmc.main(["--repo", "o/r", "--pr", "77", "--limit", "5"])

        # pulls/77/reviews must NOT be called after pulls/77/comments 404s,
        # and pulls/88/* must NOT be called at all because 88 came from issue list!
        self.assertNotIn(("api", "--paginate", "--slurp", "repos/o/r/pulls/77/reviews"), calls)
        self.assertNotIn(("api", "--paginate", "--slurp", "repos/o/r/pulls/88/comments"), calls)
        self.assertIn("#77 [issue_comment]", buf.getvalue())
        self.assertIn("#88 [issue_comment]", buf.getvalue())

    def test_explicit_missing_pr_and_subprocess_failures(self) -> None:
        # Missing explicit --pr raises 404 on issues/<n>/comments and exits with Error:
        def fake_404(args: list[str]) -> str:
            key = tuple(args)
            if key == ("api", "user", "--jq", ".login"):
                return "me\n"
            if key[:2] in {("pr", "list"), ("issue", "list")}:
                return "[]"
            raise fmc.GhCommandError(args, "HTTP 404: Not Found")

        with mock.patch.object(fmc, "run_gh", side_effect=fake_404):
            with self.assertRaises(SystemExit) as ctx:
                fmc.main(["--repo", "o/r", "--pr", "999"])
            self.assertIn("HTTP 404", str(ctx.exception))

        # FileNotFoundError and TimeoutExpired in subprocess.run translate to GhCommandError
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("gh")):
            with self.assertRaises(fmc.GhCommandError) as exc_ctx:
                fmc.run_gh(["api", "user"])
            self.assertIn("gh CLI not found", str(exc_ctx.exception))

        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["gh", "api", "user"], timeout=30),
        ):
            with self.assertRaises(fmc.GhCommandError) as exc_ctx2:
                fmc.run_gh(["api", "user"])
            self.assertIn("timed out", str(exc_ctx2.exception))

    def test_target_user_priority_with_explicit_pr_and_app_bot_author(self) -> None:
        pr100_comments = [
            {"id": 1, "in_reply_to_id": None, "user": {"login": "alice"}, "created_at": "2026-12-18T09:00:00Z", "body": "Q"},
            {"id": 2, "in_reply_to_id": 1, "user": {"login": "me"}, "created_at": "2026-12-18T09:05:00Z", "html_url": "https://github.com/o/r/pull/100#discussion_r2", "body": "Same-PR alice"},
        ]
        for i in range(1, 5):
            pr100_comments.extend([
                {"id": i * 10, "in_reply_to_id": None, "user": {"login": "coderabbitai[bot]"}, "created_at": f"2026-12-20T10:0{i}:00Z", "body": "Nit"},
                {"id": i * 10 + 1, "in_reply_to_id": i * 10, "user": {"login": "me"}, "created_at": f"2026-12-20T10:1{i}:00Z", "html_url": f"https://github.com/o/r/pull/100#discussion_r{i * 10 + 1}", "body": f"Bot {i}"},
            ])
        responses = {
            ("api", "user", "--jq", ".login"): "me\n",
            ("api", "--paginate", "--slurp", "repos/o/r/pulls/100/comments"): json.dumps([pr100_comments]),
            ("api", "--paginate", "--slurp", "repos/o/r/pulls/98/comments"): json.dumps([[
                {"id": 90, "in_reply_to_id": None, "user": {"login": "alice"}, "created_at": "2026-12-19T09:00:00Z", "body": "Q"},
                {"id": 91, "in_reply_to_id": 90, "user": {"login": "me"}, "created_at": "2026-12-19T09:05:00Z", "html_url": "https://github.com/o/r/pull/98#discussion_r91", "body": "Other-PR alice"},
            ]]),
            ("api", "--paginate", "--slurp", "repos/o/r/pulls/50/reviews"): json.dumps([[
                {"user": {"login": "me"}, "submitted_at": "2026-12-17T08:00:00Z", "html_url": "https://github.com/o/r/pull/50#pullrequestreview-50", "body": "LGTM"},
            ]]),
        }

        def fake_run_gh(args: list[str]) -> str:
            if args[:2] == ["pr", "list"]:
                return json.dumps([{"number": 100, "author": {"login": "me"}}, {"number": 98, "author": {"login": "alice"}}, {"number": 50, "author": {"login": "app/renovate"}}])
            if args[:2] == ["issue", "list"]:
                return "[]"
            return responses.get(tuple(args), "[]")

        buf = io.StringIO()
        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh), contextlib.redirect_stdout(buf):
            fmc.main(["--repo", "o/r", "--pr", "100", "--target-user", "alice", "--limit", "3"])
        headers = [ln for ln in buf.getvalue().splitlines() if ln.startswith("#") and not ln.startswith("# ")]
        self.assertEqual([h.split()[1] + " " + h.split()[2] for h in headers], ["[review_reply to=@alice]", "[review_reply to=@alice]", "[review_reply to=@coderabbitai[bot]]"])
        self.assertTrue(headers[0].startswith("#100 ") and headers[1].startswith("#98 "))

        buf2 = io.StringIO()
        with mock.patch.object(fmc, "run_gh", side_effect=fake_run_gh), contextlib.redirect_stdout(buf2):
            fmc.main(["--repo", "o/r", "--target-user", "renovate[bot]", "--limit", "2"])
        headers2 = [ln for ln in buf2.getvalue().splitlines() if ln.startswith("#") and not ln.startswith("# ")]
        self.assertTrue(headers2[0].startswith("#50 [review_body to=@app/renovate]"))


if __name__ == "__main__":
    unittest.main()
