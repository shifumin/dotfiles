#!/usr/bin/env python3
"""Fetch the authenticated user's recent GitHub PR/Issue comments for style reference.

Usage:
  /usr/bin/env python3 -B -I fetch_my_comments.py --repo <owner/repo> [--pr N] [--target-user LOGIN] [--limit 10] [--max-prs 15]

Priority order:
  1. Replies/comments addressed to --target-user (if given), prioritizing --pr first
  2. Other comments in --pr (PR or Issue number, if given)
  3. Other recent PR review replies, review bodies, and issue comments by the user
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import re
import subprocess
import sys
from typing import Any

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.+-])@([A-Za-z0-9-]+(?:\[bot\])?)")
QUOTE_LINE_RE = re.compile(r"^\s*>\s*(.+)$", re.MULTILINE)
GH_TIMEOUT_SECONDS = 30
BATCH_SIZE = 4


class GhCommandError(RuntimeError):
    def __init__(self, args: list[str], msg: str) -> None:
        super().__init__(f"gh {' '.join(args)}: {msg}")
        self.msg = msg

    @property
    def is_not_found(self) -> bool:
        return "HTTP 404" in self.msg or "404 Not Found" in self.msg


def normalize_login(raw: str) -> str:
    s = (raw or "").strip().lstrip("@").lower()
    if s.startswith("app/"):
        s = s[4:]
    if s.endswith("[bot]"):
        s = s[:-5]
    return s


def validate_repo(repo: str) -> str:
    value = (repo or "").strip()
    parts = value.split("/")
    if not REPO_RE.match(value) or any(p in {".", ".."} for p in parts):
        raise ValueError("--repo must be in owner/repo format")
    return value


def run_gh(args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise GhCommandError(args, "gh CLI not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise GhCommandError(args, f"timed out after {GH_TIMEOUT_SECONDS}s") from exc

    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise GhCommandError(args, msg)
    return proc.stdout


def gh_json_with_status(args: list[str], *, ignore_not_found: bool = False) -> tuple[Any, bool]:
    try:
        out = run_gh(args).strip()
    except GhCommandError as exc:
        if ignore_not_found and exc.is_not_found:
            return [], False
        raise
    if not out:
        return [], True
    try:
        return json.loads(out), True
    except json.JSONDecodeError as exc:
        raise GhCommandError(args, f"invalid JSON output: {exc}") from exc


def gh_json(args: list[str], *, ignore_not_found: bool = False) -> Any:
    data, _ = gh_json_with_status(args, ignore_not_found=ignore_not_found)
    return data


def flatten_pages(data: Any) -> list[Any]:
    if not isinstance(data, list):
        return [data] if data else []
    return [item for page in data for item in (page if isinstance(page, list) else [page])]


def user_login(obj: Any, field: str = "user") -> str:
    if not isinstance(obj, dict):
        return ""
    user = obj.get(field)
    return (user.get("login") or "") if isinstance(user, dict) else ""


def infer_issue_comment_target(
    body: str,
    created_at: str,
    participants: dict[str, str],
    prior_sources: list[tuple[str, str, str]],
) -> str:
    for match in MENTION_RE.finditer(body):
        norm = normalize_login(match.group(1))
        if norm in participants:
            return participants[norm]

    quotes: list[tuple[str, str]] = []
    for raw_q in QUOTE_LINE_RE.findall(body):
        stripped = raw_q.strip()
        cleaned = stripped.lstrip("#").strip()
        if len(cleaned) >= 4:
            quotes.append((stripped, cleaned))

    if quotes:
        for src_ts, src_author, src_body in reversed(prior_sources):
            if created_at and src_ts and src_ts > created_at:
                continue
            for raw_q, clean_q in quotes:
                if raw_q in src_body or clean_q in src_body:
                    return src_author

    return ""


def fetch_pr_comments(
    repo: str,
    pr_num: int,
    login: str,
    *,
    kind_hint: str = "unknown",
    author_login: str = "",
    explicit: bool = False,
) -> list[dict[str, Any]]:
    """Return user's review replies, review bodies, and issue comments on one PR/Issue."""
    results: list[dict[str, Any]] = []
    login_norm = normalize_login(login)
    author_norm = normalize_login(author_login)

    participants: dict[str, str] = {}
    if author_login and author_norm != login_norm:
        participants[author_norm] = author_login
    prior_sources: list[tuple[str, str, str]] = []

    if kind_hint != "issue":
        review_comments, is_pr = gh_json_with_status(
            ["api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr_num}/comments"],
            ignore_not_found=True,
        )
        if is_pr:
            flat_review = [c for c in flatten_pages(review_comments) if isinstance(c, dict)]
            by_id = {c["id"]: c for c in flat_review if "id" in c}
            threads: dict[Any, list[dict[str, Any]]] = {}
            for c in flat_review:
                u = user_login(c)
                u_norm = normalize_login(u)
                if u and u_norm != login_norm:
                    participants.setdefault(u_norm, u)
                root_id = c.get("in_reply_to_id")
                if root_id is None:
                    root_id = c.get("id")
                threads.setdefault(root_id, []).append(c)

            for thread_comments in threads.values():
                thread_comments.sort(key=lambda c: (c.get("created_at") or "", c.get("id") or 0))
                last_other = ""
                for c in thread_comments:
                    u = user_login(c)
                    u_norm = normalize_login(u)
                    if u and u_norm != login_norm:
                        last_other = u
                        continue
                    reply_to = c.get("in_reply_to_id")
                    if u_norm != login_norm or reply_to is None:
                        continue
                    target = last_other
                    if not target:
                        parent_u = user_login(by_id.get(reply_to, {}))
                        if normalize_login(parent_u) != login_norm:
                            target = parent_u
                    results.append({
                        "pr": pr_num,
                        "kind": "review_reply",
                        "target_user": target,
                        "created_at": c.get("created_at") or "",
                        "html_url": c.get("html_url") or "",
                        "body": (c.get("body") or "").strip(),
                    })

            reviews = gh_json(
                ["api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr_num}/reviews"],
                ignore_not_found=True,
            )
            for r in flatten_pages(reviews):
                if not isinstance(r, dict):
                    continue
                u = user_login(r)
                u_norm = normalize_login(u)
                body = (r.get("body") or "").strip()
                ts = r.get("submitted_at") or ""
                if u and u_norm != login_norm:
                    participants.setdefault(u_norm, u)
                    if body:
                        prior_sources.append((ts, u, body))
                elif u_norm == login_norm and body:
                    target = author_login if (author_login and author_norm != login_norm) else ""
                    results.append({
                        "pr": pr_num,
                        "kind": "review_body",
                        "target_user": target,
                        "created_at": ts,
                        "html_url": r.get("html_url") or "",
                        "body": body,
                    })

    issue_comments = gh_json(
        ["api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr_num}/comments"],
        ignore_not_found=not explicit,
    )
    flat_issue = [c for c in flatten_pages(issue_comments) if isinstance(c, dict)]
    flat_issue.sort(key=lambda c: (c.get("created_at") or "", c.get("id") or 0))
    for c in flat_issue:
        u = user_login(c)
        u_norm = normalize_login(u)
        if u and u_norm != login_norm:
            participants.setdefault(u_norm, u)

    prior_sources.sort(key=lambda item: item[0])
    for c in flat_issue:
        u = user_login(c)
        u_norm = normalize_login(u)
        body = (c.get("body") or "").strip()
        ts = c.get("created_at") or ""
        if u and u_norm != login_norm:
            if body:
                prior_sources.append((ts, u, body))
                prior_sources.sort(key=lambda item: item[0])
        elif u_norm == login_norm and body:
            target = infer_issue_comment_target(body, ts, participants, prior_sources)
            results.append({
                "pr": pr_num,
                "kind": "issue_comment",
                "target_user": target,
                "created_at": ts,
                "html_url": c.get("html_url") or "",
                "body": body,
            })

    return [r for r in results if r["body"]]


def collect_recent_entries(
    repo: str,
    explicit_pr: int | None,
    max_prs: int,
) -> list[tuple[int, str, str, bool]]:
    recent_prs = gh_json([
        "pr",
        "list",
        "--repo",
        repo,
        "--search",
        "involves:@me sort:updated-desc",
        "--state",
        "all",
        "--limit",
        str(max_prs),
        "--json",
        "number,author",
    ])

    ordered_recent: list[tuple[int, str, str]] = []
    known_meta: dict[int, tuple[str, str]] = {}
    if isinstance(recent_prs, list):
        for item in recent_prs:
            if not isinstance(item, dict):
                continue
            num = item.get("number")
            if isinstance(num, int) and num not in known_meta:
                auth = user_login(item, field="author")
                known_meta[num] = ("pr", auth)
                ordered_recent.append((num, "pr", auth))

    remaining = max_prs - len(ordered_recent)
    if remaining > 0:
        try:
            recent_issues = gh_json([
                "issue",
                "list",
                "--repo",
                repo,
                "--search",
                "involves:@me sort:updated-desc",
                "--state",
                "all",
                "--limit",
                str(remaining),
                "--json",
                "number,author",
            ])
        except GhCommandError:
            recent_issues = []
        if isinstance(recent_issues, list):
            for item in recent_issues:
                if not isinstance(item, dict):
                    continue
                num = item.get("number")
                if isinstance(num, int) and num not in known_meta:
                    auth = user_login(item, field="author")
                    known_meta[num] = ("issue", auth)
                    ordered_recent.append((num, "issue", auth))

    entries: list[tuple[int, str, str, bool]] = []
    seen_nums: set[int] = set()
    if explicit_pr is not None:
        kh, auth = known_meta.get(explicit_pr, ("unknown", ""))
        entries.append((explicit_pr, kh, auth, True))
        seen_nums.add(explicit_pr)

    for num, kh, auth in ordered_recent:
        if num not in seen_nums:
            entries.append((num, kh, auth, False))
            seen_nums.add(num)

    return entries


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Fetch authenticated user's recent GitHub PR/Issue comments.")
    parser.add_argument("--repo", required=True, help="Repository in owner/repo format")
    parser.add_argument("--pr", type=int, help="Current PR or Issue number (prioritized first)")
    parser.add_argument("--target-user", default="", help="Reviewer/author login to prioritize (@ and [bot] optional)")
    parser.add_argument("--limit", type=int, default=10, help="Max comments to print (default: 10)")
    parser.add_argument("--max-prs", type=int, default=15, help="Max recent PRs/Issues to scan (default: 15)")
    args = parser.parse_args(argv)

    try:
        repo = validate_repo(args.repo)
    except ValueError as exc:
        sys.exit(f"Error: {exc}")

    if args.pr is not None and args.pr <= 0:
        sys.exit("Error: --pr must be >= 1")
    if args.limit <= 0 or args.max_prs <= 0:
        sys.exit("Error: --limit and --max-prs must be >= 1")

    target_norm = normalize_login(args.target_user)

    try:
        login = run_gh(["api", "user", "--jq", ".login"]).strip()
        if not login:
            sys.exit("Error: could not resolve authenticated GitHub login")

        entries = collect_recent_entries(repo, args.pr, args.max_prs)

        collected: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        target_hits = 0

        def absorb(items: list[dict[str, Any]]) -> None:
            nonlocal target_hits
            for item in items:
                url = item["html_url"]
                if url:
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)
                collected.append(item)
                if target_norm and normalize_login(item["target_user"]) == target_norm:
                    target_hits += 1

        def enough() -> bool:
            if target_norm:
                return target_hits >= args.limit
            return len(collected) >= args.limit

        if entries:
            num0, kh0, auth0, exp0 = entries[0]
            absorb(fetch_pr_comments(repo, num0, login, kind_hint=kh0, author_login=auth0, explicit=exp0))

        rest = entries[1:]
        if rest and not enough():
            with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
                for start in range(0, len(rest), BATCH_SIZE):
                    chunk = rest[start : start + BATCH_SIZE]
                    futures = [
                        pool.submit(
                            fetch_pr_comments,
                            repo,
                            num,
                            login,
                            kind_hint=kh,
                            author_login=auth,
                            explicit=exp,
                        )
                        for num, kh, auth, exp in chunk
                    ]
                    for fut in futures:
                        absorb(fut.result())
                    if enough():
                        break
    except RuntimeError as exc:
        sys.exit(f"Error: {exc}")

    collected.sort(key=lambda x: x["created_at"], reverse=True)
    collected.sort(
        key=lambda x: (
            0 if (target_norm and normalize_login(x["target_user"]) == target_norm) else 1,
            0 if (args.pr is not None and x["pr"] == args.pr) else 1,
        )
    )

    selected = collected[: args.limit]
    print(f"# login={login} repo={repo} total_collected={len(collected)} shown={len(selected)}")
    for item in selected:
        target_info = f" to=@{item['target_user']}" if item["target_user"] else ""
        print(f"#{item['pr']} [{item['kind']}{target_info}] {item['html_url']}")
        print(item["body"])
        print("----")


if __name__ == "__main__":
    main()
