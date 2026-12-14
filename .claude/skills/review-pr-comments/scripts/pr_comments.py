#!/usr/bin/env python3
"""Fetch paginated GitHub PR review comments/threads/review-bodies or resolve a review thread.

Handles full REST pagination (`--paginate --slurp`) and GraphQL cursor pagination
(both review threads and >100 comments within a thread) so large PRs never silently drop findings.

Subcommands:
  fetch [--include-resolved] <url>   Parse PR / review / comment URL and return structured JSON
  resolve <thread_id>                Resolve a GraphQL review thread by node ID

Exit codes:
  0: ok
  1: gh CLI / API error or target ID not found
  2: invalid URL / argument
"""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
import re
import subprocess
from typing import Any
from urllib.parse import urlsplit

REPO_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
PR_PATH_RE = re.compile(r"^/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)(?:/.*)?$")
FRAG_DISCUSSION_RE = re.compile(r"^(?:discussion_)?r(\d+)$")
FRAG_ISSUE_COMMENT_RE = re.compile(r"^issuecomment-(\d+)$")
FRAG_REVIEW_RE = re.compile(r"^pullrequestreview-(\d+)$")

COMMENT_FIELDS = """
databaseId
author { __typename login }
body
createdAt
path
line
originalLine
originalCommit { oid }
pullRequestReview { databaseId }
"""

THREADS_QUERY = f"""
query($o:String!, $r:String!, $n:Int!, $cursor:String) {{
  viewer {{ login }}
  repository(owner:$o, name:$r) {{
    pullRequest(number:$n) {{
      reviewThreads(first:100, after:$cursor) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          id
          isResolved
          isOutdated
          path
          line
          originalLine
          comments(first:100) {{
            pageInfo {{ hasNextPage endCursor }}
            nodes {{
              {COMMENT_FIELDS}
            }}
          }}
        }}
      }}
    }}
  }}
}}
"""

THREAD_COMMENTS_QUERY = f"""
query($id:ID!, $cursor:String!) {{
  node(id:$id) {{
    ... on PullRequestReviewThread {{
      comments(first:100, after:$cursor) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          {COMMENT_FIELDS}
        }}
      }}
    }}
  }}
}}
"""

RESOLVE_MUTATION = """
mutation($id:ID!) {
  resolveReviewThread(input:{threadId:$id}) {
    thread { id isResolved }
  }
}
"""


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def format_graphql_errors(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    errors = data.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    messages = [str(e.get("message") or e) for e in errors if isinstance(e, dict) or e]
    return "; ".join(messages) if messages else "GraphQL error"


def run_gh_json(args: list[str], *, timeout: int = 45) -> tuple[Any, str | None]:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    try:
        proc = subprocess.run(
            ["gh", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip() or f"gh exited {proc.returncode}"
    out = proc.stdout.strip()
    if not out:
        return None, None
    try:
        return json.loads(out), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON from gh: {exc}"


def flatten_slurp(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        return []
    result: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, list):
            result.extend(x for x in item if isinstance(x, dict))
        elif isinstance(item, dict):
            result.append(item)
    return result


def fetch_paginated_rest(endpoint: str) -> tuple[list[dict[str, Any]], str | None]:
    data, err = run_gh_json(["api", "--paginate", "--slurp", endpoint])
    if err:
        return [], err
    return flatten_slurp(data), None


def fetch_extra_thread_comments(thread_id: str, cursor: str) -> tuple[list[dict[str, Any]], str | None]:
    extra: list[dict[str, Any]] = []
    next_cursor: str | None = cursor
    while next_cursor:
        data, err = run_gh_json([
            "api", "graphql",
            "-F", f"id={thread_id}",
            "-f", f"cursor={next_cursor}",
            "-f", f"query={THREAD_COMMENTS_QUERY}",
        ])
        if err:
            return [], err
        node = (((data or {}).get("data") or {}).get("node")) if isinstance(data, dict) else None
        if not isinstance(node, dict) or "comments" not in node:
            return [], format_graphql_errors(data) or f"thread node not found: {thread_id}"
        comments_conn = node.get("comments") or {}
        nodes = comments_conn.get("nodes") or []
        extra.extend(c for c in nodes if isinstance(c, dict))
        page_info = comments_conn.get("pageInfo") or {}
        if page_info.get("hasNextPage") and page_info.get("endCursor"):
            next_cursor = str(page_info["endCursor"])
        else:
            next_cursor = None
    return extra, None


def fetch_all_threads(owner: str, repo: str, number: int) -> tuple[tuple[list[dict[str, Any]], str | None], str | None]:
    threads: list[dict[str, Any]] = []
    viewer_login: str | None = None
    cursor: str | None = None
    while True:
        cmd = [
            "api", "graphql",
            "-F", f"o={owner}",
            "-F", f"r={repo}",
            "-F", f"n={number}",
            "-f", f"query={THREADS_QUERY}",
        ]
        if cursor:
            cmd.extend(["-f", f"cursor={cursor}"])
        data, err = run_gh_json(cmd)
        if err:
            return ([], None), err
        data_root = (data.get("data") or {}) if isinstance(data, dict) else {}
        if viewer_login is None and isinstance(data_root.get("viewer"), dict):
            viewer_login = data_root["viewer"].get("login")
        repo_obj = data_root.get("repository")
        pr_obj = repo_obj.get("pullRequest") if isinstance(repo_obj, dict) else None
        if not isinstance(pr_obj, dict):
            gql_err = format_graphql_errors(data) or f"pull request not found: {owner}/{repo}#{number}"
            return ([], viewer_login), gql_err
        rt = pr_obj.get("reviewThreads") or {}
        nodes = rt.get("nodes") or []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            comments_conn = node.get("comments") or {}
            c_page = comments_conn.get("pageInfo") or {}
            if c_page.get("hasNextPage") and c_page.get("endCursor") and node.get("id"):
                extra, extra_err = fetch_extra_thread_comments(str(node["id"]), str(c_page["endCursor"]))
                if extra_err:
                    return ([], viewer_login), extra_err
                merged_nodes = list(comments_conn.get("nodes") or []) + extra
                node = {**node, "comments": {**comments_conn, "nodes": merged_nodes}}
            threads.append(node)
        page_info = rt.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = str(page_info["endCursor"])
    return (threads, viewer_login), None


def simplify_thread(t: dict[str, Any]) -> dict[str, Any]:
    comments = []
    for c in ((t.get("comments") or {}).get("nodes") or []):
        if not isinstance(c, dict):
            continue
        author = c.get("author") if isinstance(c.get("author"), dict) else {}
        orig_commit = c.get("originalCommit") if isinstance(c.get("originalCommit"), dict) else {}
        pr_review = c.get("pullRequestReview") if isinstance(c.get("pullRequestReview"), dict) else {}
        comments.append({
            "id": c.get("databaseId"),
            "user": author.get("login"),
            "is_bot": author.get("__typename") == "Bot",
            "path": c.get("path"),
            "line": c.get("line"),
            "original_line": c.get("originalLine"),
            "original_commit_id": orig_commit.get("oid"),
            "review_id": pr_review.get("databaseId"),
            "created_at": c.get("createdAt"),
            "body": c.get("body") or "",
        })
    return {
        "thread_id": t.get("id"),
        "is_resolved": bool(t.get("isResolved")),
        "is_outdated": bool(t.get("isOutdated")),
        "path": t.get("path"),
        "line": t.get("line"),
        "original_line": t.get("originalLine"),
        "comments": comments,
    }


def valid_repo_part(part: str) -> bool:
    return (
        bool(REPO_PART_RE.match(part))
        and part not in {".", ".."}
        and not part.startswith("-")
    )


def parse_target_url(url: str) -> dict[str, Any]:
    raw = (url or "").strip()
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or parts.netloc.lower() != "github.com":
        raise ValueError(f"GitHub PR/コメント/レビューURLの形式ではありません: {url!r}")
    m = PR_PATH_RE.match(parts.path)
    if not m:
        raise ValueError(f"GitHub PR/コメント/レビューURLの形式ではありません: {url!r}")

    owner = m.group("owner")
    repo = m.group("repo")
    number = int(m.group("number"))
    if not (valid_repo_part(owner) and valid_repo_part(repo)) or number <= 0:
        raise ValueError(f"不正なリポジトリまたはPR番号です: {url!r}")

    frag = parts.fragment.strip()
    mode = "pr"
    target_id: int | None = None
    if frag:
        if md := FRAG_DISCUSSION_RE.match(frag):
            mode, target_id = "discussion_comment", int(md.group(1))
        elif mi := FRAG_ISSUE_COMMENT_RE.match(frag):
            mode, target_id = "issue_comment", int(mi.group(1))
        elif mr := FRAG_REVIEW_RE.match(frag):
            mode, target_id = "review", int(mr.group(1))
        else:
            raise ValueError(
                f"未対応のURLフラグメントです ({frag!r}): "
                "#discussion_r<id>, #r<id>, #issuecomment-<id>, #pullrequestreview-<id> を指定してください"
            )

    return {"owner": owner, "repo": repo, "number": number, "mode": mode, "target_id": target_id}


def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        parsed = parse_target_url(args.url)
    except ValueError as exc:
        emit({"status": "invalid_url", "error": str(exc)})
        return 2

    owner, repo, number = parsed["owner"], parsed["repo"], parsed["number"]
    mode, target_id = parsed["mode"], parsed["target_id"]
    full_repo = f"{owner}/{repo}"

    need_threads = mode in {"pr", "review", "discussion_comment"}
    need_issue_comments = mode in {"pr", "review", "issue_comment"}
    need_reviews = mode in {"pr", "review"}

    futures: dict[str, Future[tuple[Any, str | None]]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures["pr_view"] = pool.submit(
            run_gh_json,
            [
                "pr", "view", str(number), "--repo", full_repo,
                "--json", "title,body,state,author,headRefName,headRefOid,baseRefName,baseRefOid,url",
            ],
        )
        if need_threads:
            futures["review_threads"] = pool.submit(fetch_all_threads, owner, repo, number)
        if need_issue_comments:
            futures["issue_comments"] = pool.submit(
                fetch_paginated_rest, f"repos/{full_repo}/issues/{number}/comments"
            )
        if need_reviews:
            futures["reviews"] = pool.submit(
                fetch_paginated_rest, f"repos/{full_repo}/pulls/{number}/reviews"
            )

    for step in ("pr_view", "review_threads", "issue_comments", "reviews"):
        if step not in futures:
            continue
        _, err = futures[step].result()
        if err:
            emit({"status": "error", "step": step, "error": err})
            return 1

    pr_info, _ = futures["pr_view"].result()
    threads: list[dict[str, Any]] = []
    viewer_login: str | None = None
    if need_threads:
        (threads_raw, viewer_login), _ = futures["review_threads"].result()
        threads = [simplify_thread(t) for t in threads_raw]

    issue_comments: list[dict[str, Any]] = []
    if need_issue_comments:
        issue_comments_raw, _ = futures["issue_comments"].result()
        for c in issue_comments_raw:
            user_obj = c.get("user") if isinstance(c.get("user"), dict) else {}
            issue_comments.append({
                "id": c.get("id"),
                "user": user_obj.get("login"),
                "is_bot": user_obj.get("type") == "Bot",
                "created_at": c.get("created_at"),
                "body": c.get("body") or "",
            })

    reviews: list[dict[str, Any]] = []
    if need_reviews:
        reviews_raw, _ = futures["reviews"].result()
        for r in reviews_raw:
            user_obj = r.get("user") if isinstance(r.get("user"), dict) else {}
            reviews.append({
                "id": r.get("id"),
                "user": user_obj.get("login"),
                "is_bot": user_obj.get("type") == "Bot",
                "state": r.get("state"),
                "submitted_at": r.get("submitted_at"),
                "commit_id": r.get("commit_id"),
                "body": r.get("body") or "",
            })

    result: dict[str, Any] = {
        "status": "ok",
        "mode": mode,
        "owner": owner,
        "repo": repo,
        "number": number,
        "target_id": target_id,
        "pr": pr_info,
    }
    if viewer_login:
        result["viewer"] = viewer_login

    if mode == "discussion_comment":
        matched_thread = next(
            (t for t in threads if any(c.get("id") == target_id for c in t["comments"])),
            None,
        )
        if matched_thread is None:
            emit({"status": "not_found", "mode": mode, "target_id": target_id, "error": "指定コメントIDが見つかりません"})
            return 1
        result["thread"] = matched_thread
        result["target_comment"] = next(c for c in matched_thread["comments"] if c.get("id") == target_id)
    elif mode == "issue_comment":
        matched = next((c for c in issue_comments if c.get("id") == target_id), None)
        if matched is None:
            emit({"status": "not_found", "mode": mode, "target_id": target_id, "error": "指定issue comment IDが見つかりません"})
            return 1
        result["target_comment"] = matched
        result["issue_comments"] = issue_comments
    elif mode == "review":
        matched_review = next((r for r in reviews if r.get("id") == target_id), None)
        if matched_review is None:
            emit({"status": "not_found", "mode": mode, "target_id": target_id, "error": "指定review IDが見つかりません"})
            return 1
        result["review"] = matched_review
        result["threads"] = [
            t for t in threads if any(c.get("review_id") == target_id for c in t["comments"])
        ]
        result["issue_comments"] = issue_comments
    else:
        unresolved = [t for t in threads if not t["is_resolved"]]
        resolved = [t for t in threads if t["is_resolved"]]
        result["unresolved_threads"] = unresolved
        result["resolved_thread_count"] = len(resolved)
        if getattr(args, "include_resolved", False):
            result["resolved_threads"] = resolved
        result["reviews_with_body"] = [r for r in reviews if r["body"].strip()]
        result["bot_reviews"] = [
            {
                "id": r["id"],
                "user": r["user"],
                "state": r["state"],
                "submitted_at": r["submitted_at"],
                "commit_id": r["commit_id"],
            }
            for r in reviews
            if r["is_bot"]
        ]
        result["issue_comments"] = issue_comments

    emit(result)
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    tid = (args.thread_id or "").strip()
    if not tid or tid.startswith("-") or any(ch.isspace() for ch in tid):
        emit({"status": "invalid_argument", "error": "不正な thread_id です"})
        return 2
    data, err = run_gh_json([
        "api", "graphql",
        "-F", f"id={tid}",
        "-f", f"query={RESOLVE_MUTATION}",
    ])
    if err:
        emit({"status": "error", "thread_id": tid, "error": err})
        return 1
    thread = (((data or {}).get("data") or {}).get("resolveReviewThread") or {}).get("thread") if isinstance(data, dict) else None
    if not isinstance(thread, dict) or not thread.get("isResolved"):
        gql_err = format_graphql_errors(data) or "resolveReviewThread did not confirm isResolved=true"
        emit({"status": "error", "thread_id": tid, "error": gql_err, "raw": data})
        return 1
    emit({"status": "resolved", "thread_id": thread.get("id", tid), "is_resolved": True})
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="GitHub PR review comments fetcher & thread resolver")
    sub = ap.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch PR/review/comment details with full pagination")
    p_fetch.add_argument(
        "--include-resolved",
        action="store_true",
        help="Include resolved_threads in PR-mode output (for reviewer-side verification)",
    )
    p_fetch.add_argument(
        "url",
        help="GitHub PR, review (#pullrequestreview-...), or comment (#discussion_r... / #r... / #issuecomment-...) URL",
    )
    p_fetch.set_defaults(func=cmd_fetch)

    p_res = sub.add_parser("resolve", help="Resolve a review thread by GraphQL node ID")
    p_res.add_argument("thread_id", help="GraphQL thread node ID (e.g. PRRT_...)")
    p_res.set_defaults(func=cmd_resolve)

    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
