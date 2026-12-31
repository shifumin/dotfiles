#!/usr/bin/env python3
"""Extract history-only paths, commit messages, and diff lines for Phase 2 review.

Collects text lines present in the current working tree (including dot-prefixed
paths) and outputs only historical paths, commit messages, and added lines that
no longer exist in any current worktree text file, annotated with commit SHA,
date, reachability (published vs local-only refs), and exact line number.
"""

from __future__ import annotations

import argparse
from collections import Counter
import fnmatch
from pathlib import Path
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import scan  # noqa: E402


def resolve_rev_args(
    repo: Path,
    mode: str,
    rev_range: str | None,
    refs_scope: str,
) -> tuple[list[str], str, int]:
    """Return (git log rev args, description, skipped_other_local_commits)."""
    if mode == "full":
        other_count = 0
        reach = scan.build_commit_reachability(repo)
        for shas in reach.other_by_prefix.values():
            other_count += len(shas)
        if refs_scope == "all":
            return ["--all"], "all refs (--all)", 0
        if refs_scope == "published":
            if reach.has_remotes:
                return ["--remotes"], "published remote refs (--remotes)", other_count + len(reach.local_branches) + len(reach.tags_only)
            return ["--branches", "--tags"], "branches/tags (no remote refs)", other_count
        # Default "standard": branches + tags + remotes (skips refs/t3, refs/stash, etc.)
        return ["--branches", "--tags", "--remotes"], "branches/tags/remotes", other_count

    rev_args, desc, _ = scan.resolve_history_rev_args(repo, mode, rev_range)
    return rev_args, desc, 0


def collect_current_worktree_state(repo: Path) -> tuple[set[str], set[str]]:
    """Return (all worktree relative paths, stripped non-empty lines across text files)."""
    files = scan.list_worktree_files(repo, "full")
    path_set = set(files)
    lines: set[str] = set()
    for rel in files:
        full = repo / rel
        if full.is_symlink() or not full.is_file():
            continue
        try:
            raw = full.read_bytes()
        except OSError:
            continue
        if scan.is_binary_bytes(raw[:8192]):
            continue
        for ln in raw.decode("utf-8", errors="replace").splitlines():
            s = ln.strip()
            if s:
                lines.add(s)
    return path_set, lines


def matches_path_filter(rel_path: str, patterns: list[str]) -> bool:
    if not patterns:
        return True
    return any(fnmatch.fnmatchcase(rel_path, pat) for pat in patterns)


def collect_deleted_paths(
    repo: Path,
    rev_args: list[str],
    current_paths: set[str],
    reach_map: scan.CommitReachability,
    path_patterns: list[str],
) -> list[tuple[str, str, str, str]]:
    """Return sorted list of (path, newest_sha, date, reachability) not in current worktree."""
    if not rev_args:
        return []
    res = scan.run_git(repo, ["log", *rev_args, "-m", "--name-only", "--date=short", "--format=__COMMIT__ %H %ad"])
    cur_sha = ""
    cur_date = ""
    cur_reach = ""
    best: dict[str, tuple[int, str, str, str]] = {}
    for raw in res.stdout.splitlines():
        if raw.startswith("__COMMIT__ "):
            parts = raw.split()
            full_sha = parts[1] if len(parts) > 1 else ""
            cur_sha = full_sha[:8]
            cur_date = parts[2] if len(parts) > 2 else ""
            cur_reach = reach_map.classify(full_sha)
            continue
        p = raw.strip()
        if not p or p in current_paths or not matches_path_filter(p, path_patterns):
            continue
        rank = scan.exposure_rank(cur_reach)
        prev = best.get(p)
        if prev is None or rank < prev[0]:
            best[p] = (rank, cur_sha, cur_date, cur_reach)
    return [
        (p, info[1], info[2], info[3])
        for p, info in sorted(best.items(), key=lambda kv: (kv[1][0], kv[0]))
    ]


def collect_commit_messages(
    repo: Path,
    rev_args: list[str],
    reach_map: scan.CommitReachability,
) -> tuple[list[tuple[str, str, str, str]], Counter[str]]:
    """Return ([(short_sha, date, reachability, full_message)], reachability_counts)."""
    if not rev_args:
        return [], Counter()
    sep = "\x1f"
    rec = "\x1e"
    res = scan.run_git(repo, ["log", *rev_args, "--date=short", f"--format=%H{sep}%ad{sep}%B{rec}"])
    messages: list[tuple[str, str, str, str]] = []
    counts: Counter[str] = Counter()
    for entry in res.stdout.split(rec):
        entry = entry.strip("\n")
        if not entry:
            continue
        parts = entry.split(sep, 2)
        if len(parts) < 3:
            continue
        full_sha, date_s, body = parts
        reach = reach_map.classify(full_sha)
        counts[reach] += 1
        messages.append((full_sha[:8], date_s, reach, body.strip()))
    return messages, counts


def collect_history_only_lines(
    repo: Path,
    rev_args: list[str],
    current_lines: set[str],
    reach_map: scan.CommitReachability,
    path_patterns: list[str],
) -> list[tuple[str, str, str, str, int, str]]:
    """Return deduplicated (path, short_sha, date, reachability, line_no, content) rows."""
    if not rev_args:
        return []
    cmd = [
        "git",
        "-c",
        "core.quotepath=false",
        "-C",
        str(repo),
        "log",
        *rev_args,
        "--cc",
        "-p",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--format=__AUDIT_COMMIT__ %H %ad",
        "--date=short",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None

    # Keyed by (path, stripped_line) -> keep highest-exposure (e.g. published over local-only), newest first.
    best: dict[tuple[str, str], tuple[int, int, str, str, str, int, str]] = {}
    order_idx = 0
    cur_sha = ""
    cur_date = ""
    cur_reach = ""
    cur_file = ""
    cur_line = 0
    plus_cols = 1
    in_hunk = False
    skip_file = False

    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if line.startswith("__AUDIT_COMMIT__ "):
            parts = line.split()
            full_sha = parts[1] if len(parts) > 1 else ""
            cur_sha = full_sha[:8]
            cur_reach = reach_map.classify(full_sha)
            cur_date = parts[2] if len(parts) > 2 else ""
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            in_hunk = False
            skip_file = False
            continue
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            in_hunk = False
            continue
        if not in_hunk and line.startswith("+++ b/"):
            cur_file = line[6:].rstrip("\t")
            cur_line = 0
            plus_cols = 1
            skip_file = scan.should_skip_entropy(cur_file) or not matches_path_filter(cur_file, path_patterns)
            continue
        if not in_hunk and line.startswith("+++ "):
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            skip_file = True
            continue
        if line.startswith("@@"):
            cm = scan.COMBINED_HUNK_RE.match(line)
            if cm:
                plus_cols = max(1, len(cm.group(1)) - 1)
                cur_line = int(cm.group(2))
                in_hunk = True
            continue
        if not in_hunk or skip_file:
            continue
        prefix = line[:plus_cols]
        if not prefix or "+" not in prefix or any(ch not in ("+", " ") for ch in prefix):
            continue
        content = line[plus_cols:]
        line_no = cur_line
        if cur_line:
            cur_line += 1
        stripped = content.strip()
        if not stripped or stripped in current_lines:
            continue
        key = (cur_file, stripped)
        rank = scan.exposure_rank(cur_reach)
        prev = best.get(key)
        if prev is None or rank < prev[0]:
            order_idx += 1
            best[key] = (rank, prev[1] if prev else order_idx, cur_sha, cur_date, cur_reach, line_no, content)
    proc.wait()

    rows = [
        (key[0], val[2], val[3], val[4], val[5], val[6])
        for key, val in sorted(best.items(), key=lambda kv: (kv[1][0], kv[0][0], kv[1][1]))
    ]
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dump historical paths, commit messages, and history-only lines (including dotfiles) for Phase 2 review."
    )
    parser.add_argument("--repo", default=".", help="Path inside target Git repository (default: .)")
    parser.add_argument(
        "--mode",
        choices=("full", "unpushed", "range"),
        default="full",
        help="History scope matching scan.py",
    )
    parser.add_argument("--range", dest="rev_range", default=None, help="Revision range when --mode range")
    parser.add_argument(
        "--refs",
        choices=("standard", "published", "all"),
        default="standard",
        help="Ref scope in full mode: standard=branches+tags+remotes (default), published=remotes only, all=--all",
    )
    parser.add_argument(
        "--section",
        choices=("all", "summary", "paths", "messages", "lines"),
        default="summary",
        help="Section to print (default: summary; use paths/messages/lines/all to inspect content)",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="Optional path glob filter (repeatable; '*' matches dot-prefixed paths too)",
    )
    parser.add_argument("--offset", type=int, default=0, help="Row offset for --section lines/messages/paths")
    parser.add_argument("--limit", type=int, default=400, help="Max rows printed for --section lines/messages/paths (0 = unlimited)")
    args = parser.parse_args(argv)

    top = scan.run_git(Path(args.repo), ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        print(f"ERROR: not a git repository: {args.repo}", file=sys.stderr)
        return 2
    repo = Path(top.stdout.strip())

    reach_map = scan.build_commit_reachability(repo)
    rev_args, rev_desc, skipped_other = resolve_rev_args(repo, args.mode, args.rev_range, args.refs)
    current_paths, current_lines = collect_current_worktree_state(repo)

    need_paths = args.section in ("all", "summary", "paths")
    need_msgs = args.section in ("all", "summary", "messages")
    need_lines = args.section in ("all", "summary", "lines")

    deleted_paths = collect_deleted_paths(repo, rev_args, current_paths, reach_map, args.path) if need_paths else []
    messages, reach_counts = collect_commit_messages(repo, rev_args, reach_map) if need_msgs else ([], Counter())
    hist_lines = collect_history_only_lines(repo, rev_args, current_lines, reach_map, args.path) if need_lines else []

    def slice_rows(items: list) -> tuple[list, int]:
        total = len(items)
        start = max(0, args.offset)
        if args.limit and args.limit > 0:
            sub = items[start : start + args.limit]
        else:
            sub = items[start:]
        return sub, total

    print("# History-Only Review Extract")
    print(f"- **Scope**: `{args.mode}` (`{rev_desc}`)")
    if skipped_other:
        print(f"- **Skipped non-branch local refs**: `{skipped_other}` commit(s) (pass `--refs all` to include)")
    if args.path:
        print(f"- **Path filter**: `{', '.join(args.path)}`")
    if need_msgs:
        breakdown = ", ".join(f"{k}: {v}" for k, v in sorted(reach_counts.items(), key=lambda kv: scan.exposure_rank(kv[0])))
        print(f"- **Commits in scope**: `{len(messages)}` ({breakdown or '0'})")
    if need_paths:
        print(f"- **Deleted/renamed historical paths**: `{len(deleted_paths)}`")
    if need_lines:
        print(f"- **History-only unique lines** (absent from all `{len(current_paths)}` current worktree files): `{len(hist_lines)}`")

    if args.section == "summary":
        return 0

    if args.section in ("all", "paths"):
        sub, total = slice_rows(deleted_paths)
        print(f"\n## Deleted / Renamed Historical Paths ({len(sub)} of {total}, offset={args.offset})")
        for p, sha, dt, reach in sub:
            print(f"- [{reach}] `{p}` (last seen in `commit:{sha}`, {dt})")

    if args.section in ("all", "messages"):
        sub, total = slice_rows(messages)
        print(f"\n## Commit Messages ({len(sub)} of {total}, offset={args.offset})")
        for sha, dt, reach, msg in sub:
            lines = msg.splitlines() or [""]
            print(f"- [{reach}] `commit:{sha}` ({dt}) {lines[0]}")
            for extra in lines[1:]:
                print(f"    {extra}")

    if args.section in ("all", "lines"):
        sub, total = slice_rows(hist_lines)
        print(f"\n## History-Only Added Lines ({len(sub)} of {total}, offset={args.offset})")
        cur_p = None
        for p, sha, dt, reach, lno, content in sub:
            if p != cur_p:
                cur_p = p
                print(f"\n### `{p}`")
            loc_line = f"L{lno}" if lno else "L?"
            print(f"  [{reach}] {sha} ({dt}) {loc_line}: {content}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
