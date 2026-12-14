#!/usr/bin/env python3
"""Unit tests for review-pr-comments/scripts/pr_comments.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "pr_comments.py"
SPEC = importlib.util.spec_from_file_location("pr_comments", SCRIPT_PATH)
assert SPEC and SPEC.loader
pc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pc)


class TestPrComments(unittest.TestCase):
    def test_parse_target_url_variants_and_errors(self) -> None:
        self.assertEqual(
            pc.parse_target_url("https://github.com/octo/repo.name/pull/42?notification_referrer_id=NT_1#discussion_r99"),
            {"owner": "octo", "repo": "repo.name", "number": 42, "mode": "discussion_comment", "target_id": 99},
        )
        self.assertEqual(
            pc.parse_target_url("https://github.com/octo/repo/pull/42/files?w=1#r12345"),
            {"owner": "octo", "repo": "repo", "number": 42, "mode": "discussion_comment", "target_id": 12345},
        )
        self.assertEqual(
            pc.parse_target_url("https://github.com/octo/repo/pull/7#issuecomment-555"),
            {"owner": "octo", "repo": "repo", "number": 7, "mode": "issue_comment", "target_id": 555},
        )
        self.assertEqual(
            pc.parse_target_url("https://github.com/octo/repo/pull/7#pullrequestreview-888"),
            {"owner": "octo", "repo": "repo", "number": 7, "mode": "review", "target_id": 888},
        )
        self.assertEqual(
            pc.parse_target_url("https://github.com/octo/repo/pull/7/commits"),
            {"owner": "octo", "repo": "repo", "number": 7, "mode": "pr", "target_id": None},
        )

        for bad in [
            "https://example.com/octo/repo/pull/1",
            "https://github.com/octo/repo/issues/1",
            "https://github.com/-flag/repo/pull/1",
            "https://github.com/octo/../pull/1",
            "https://github.com/octo/repo/pull/0",
            "https://github.com/octo/repo/pull/1#pullrequestreview_999",
            "https://github.com/octo/repo/pull/1/files#diff-abcdef",
        ]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pc.parse_target_url(bad)

    def test_fetch_pr_mode_with_resolved_toggle_and_thread_comment_pagination(self) -> None:
        pr_view = {
            "title": "Fix bug",
            "body": "desc",
            "state": "OPEN",
            "author": {"login": "author1"},
            "headRefName": "feat/x",
            "headRefOid": "headsha123",
            "baseRefName": "main",
            "baseRefOid": "basesha000",
            "url": "https://github.com/o/r/pull/10",
        }
        gql_threads = {
            "data": {
                "viewer": {"login": "reviewer1"},
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "PRRT_unresolved",
                                    "isResolved": False,
                                    "isOutdated": False,
                                    "path": "a.py",
                                    "line": 12,
                                    "originalLine": 12,
                                    "comments": {
                                        "pageInfo": {"hasNextPage": True, "endCursor": "CUR_C1"},
                                        "nodes": [
                                            {
                                                "databaseId": 101,
                                                "author": {"__typename": "Bot", "login": "coderabbitai"},
                                                "body": "nit",
                                                "createdAt": "2026-12-01T00:00:00Z",
                                                "path": "a.py",
                                                "line": 12,
                                                "originalLine": 12,
                                                "originalCommit": {"oid": "oldsha"},
                                                "pullRequestReview": {"databaseId": 500},
                                            }
                                        ],
                                    },
                                },
                                {
                                    "id": "PRRT_resolved",
                                    "isResolved": True,
                                    "isOutdated": True,
                                    "path": "b.py",
                                    "line": None,
                                    "originalLine": 5,
                                    "comments": {
                                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                                        "nodes": [
                                            {
                                                "databaseId": 102,
                                                "author": {"__typename": "User", "login": "reviewer1"},
                                                "body": None,
                                                "createdAt": "2026-12-01T00:00:00Z",
                                                "path": "b.py",
                                                "line": None,
                                                "originalLine": 5,
                                                "originalCommit": {"oid": "oldsha"},
                                                "pullRequestReview": {"databaseId": 501},
                                            }
                                        ],
                                    },
                                },
                            ],
                        }
                    }
                },
            }
        }
        gql_extra_comments = {
            "data": {
                "node": {
                    "comments": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "databaseId": 103,
                                "author": {"__typename": "User", "login": "author1"},
                                "body": "fixed in headsha123",
                                "createdAt": "2026-12-01T01:00:00Z",
                                "path": "a.py",
                                "line": 12,
                                "originalLine": 12,
                                "originalCommit": {"oid": "headsha123"},
                                "pullRequestReview": {"databaseId": 502},
                            }
                        ],
                    }
                }
            }
        }
        rest_issue_comments = [
            [{"id": 201, "user": {"login": "coderabbitai[bot]", "type": "Bot"}, "created_at": "2026-12-01T00:00:00Z", "body": None}]
        ]
        rest_reviews = [
            [
                {
                    "id": 500,
                    "user": {"login": "coderabbitai[bot]", "type": "Bot"},
                    "state": "COMMENTED",
                    "submitted_at": "2026-12-01T00:00:00Z",
                    "commit_id": "headsha123",
                    "body": None,
                },
                {
                    "id": 501,
                    "user": {"login": "reviewer1", "type": "User"},
                    "state": "CHANGES_REQUESTED",
                    "submitted_at": "2026-12-01T00:00:00Z",
                    "commit_id": "oldsha",
                    "body": "Outside diff finding",
                },
            ]
        ]

        def fake_run_gh_json(args: list[str], *, timeout: int = 45):
            if args[:2] == ["pr", "view"]:
                return pr_view, None
            if args[:2] == ["api", "graphql"]:
                joined = " ".join(args)
                if "id=PRRT_unresolved" in joined:
                    return gql_extra_comments, None
                return gql_threads, None
            if "issues/10/comments" in args[-1]:
                return rest_issue_comments, None
            if "pulls/10/reviews" in args[-1]:
                return rest_reviews, None
            raise AssertionError(f"unexpected gh call: {args}")

        with mock.patch.object(pc, "run_gh_json", side_effect=fake_run_gh_json):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = pc.main(["fetch", "https://github.com/o/r/pull/10"])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["viewer"], "reviewer1")
            self.assertEqual(len(out["unresolved_threads"]), 1)
            self.assertEqual(out["resolved_thread_count"], 1)
            self.assertNotIn("resolved_threads", out)
            self.assertEqual([c["id"] for c in out["unresolved_threads"][0]["comments"]], [101, 103])
            self.assertTrue(out["unresolved_threads"][0]["comments"][0]["is_bot"])
            self.assertFalse(out["unresolved_threads"][0]["comments"][1]["is_bot"])
            self.assertEqual(len(out["reviews_with_body"]), 1)
            self.assertEqual(len(out["bot_reviews"]), 1)
            self.assertEqual(out["bot_reviews"][0]["commit_id"], "headsha123")
            self.assertEqual(out["issue_comments"][0]["body"], "")
            self.assertTrue(out["issue_comments"][0]["is_bot"])

            buf_res = io.StringIO()
            with contextlib.redirect_stdout(buf_res):
                rc2 = pc.main(["fetch", "--include-resolved", "https://github.com/o/r/pull/10"])
            self.assertEqual(rc2, 0)
            out_res = json.loads(buf_res.getvalue())
            self.assertEqual(len(out_res["resolved_threads"]), 1)
            self.assertEqual(out_res["resolved_threads"][0]["thread_id"], "PRRT_resolved")
            self.assertEqual(out_res["resolved_threads"][0]["comments"][0]["body"], "")

    def test_discussion_mode_skips_unused_rest_endpoints(self) -> None:
        calls: list[list[str]] = []

        def fake_run_gh_json(args: list[str], *, timeout: int = 45):
            calls.append(args)
            if args[:2] == ["pr", "view"]:
                return {"title": "T"}, None
            return {
                "data": {
                    "viewer": {"login": "me"},
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {
                                        "id": "PRRT_1",
                                        "isResolved": False,
                                        "isOutdated": False,
                                        "path": "x.rb",
                                        "line": 1,
                                        "originalLine": 1,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                                            "nodes": [
                                                {
                                                    "databaseId": 777,
                                                    "author": {"__typename": "User", "login": "alice"},
                                                    "body": "check this",
                                                    "createdAt": "2026-12-01T00:00:00Z",
                                                    "path": "x.rb",
                                                    "line": 1,
                                                    "originalLine": 1,
                                                    "originalCommit": {"oid": "sha1"},
                                                    "pullRequestReview": {"databaseId": 1},
                                                }
                                            ],
                                        },
                                    }
                                ],
                            }
                        }
                    },
                }
            }, None

        with mock.patch.object(pc, "run_gh_json", side_effect=fake_run_gh_json):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = pc.main(["fetch", "https://github.com/o/r/pull/1/files#r777"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(calls), 2)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["target_comment"]["id"], 777)

    def test_graphql_null_pull_request_and_resolve_validation(self) -> None:
        def fake_null_pr(args: list[str], *, timeout: int = 45):
            if args[:2] == ["pr", "view"]:
                return {"title": "T"}, None
            return {
                "data": {"viewer": {"login": "me"}, "repository": {"pullRequest": None}},
                "errors": [{"message": "Could not resolve to a PullRequest"}],
            }, None

        with mock.patch.object(pc, "run_gh_json", side_effect=fake_null_pr):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = pc.main(["fetch", "https://github.com/o/r/pull/999"])
            self.assertEqual(rc, 1)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["status"], "error")
            self.assertEqual(out["step"], "review_threads")
            self.assertIn("Could not resolve to a PullRequest", out["error"])

        for argv in [
            ["resolve", ""],
            ["resolve", "   "],
            ["resolve", "--", "--bad"],
            ["resolve", "PRRT_1 bad"],
        ]:
            with self.subTest(argv=argv):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = pc.main(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(json.loads(buf.getvalue())["status"], "invalid_argument")


if __name__ == "__main__":
    unittest.main()
