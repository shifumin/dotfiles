#!/usr/bin/env python3
"""Fetch / apply for cleanup-inbox-mail.

fetch [<cat>...]                         Query categories in parallel, print Markdown tables
                                         (JST dates), and save the shown IDs to STATE for `apply`.
apply [<cat>...] [--exclude <id>...]     Trash spam / archive+mark-read the IDs saved by the last
      [--dry-run]                        fetch (optionally narrowed to categories or excluding IDs),
                                         re-query via paginated list to verify, and print results.

Categories: spam purchases social promotions
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

STATE = Path.home() / ".cache" / "cleanup-inbox-mail" / "last.json"
JST = timezone(timedelta(hours=9))
MAX_FETCH = 100
BATCH_MODIFY_LIMIT = 1000
VERIFY_MAX_RESULTS = 500
VERIFY_PAGE_LIMIT = 10
GWS_TIMEOUT_SECONDS = 60

CATS = {
    "spam": ("迷惑メール", "in:spam"),
    "purchases": ("購入", "category:purchases is:unread"),
    "social": ("ソーシャル", "category:social is:unread"),
    "promotions": ("プロモーション", "category:promotions is:unread"),
}
ORDER = list(CATS)
LABELS = {
    "spam": "迷惑メール削除",
    "purchases": "購入アーカイブ",
    "social": "ソーシャルアーカイブ",
    "promotions": "プロモーションアーカイブ",
}
# Gmail permalink per view. Spam is trashed by `apply`, so link where it lands (#trash);
# archived mail leaves the inbox but stays in All Mail (#all). The ID is the message ID
# from +triage (no extra API call); Gmail resolves it to the thread.
GMAIL_URL = "https://mail.google.com/mail/u/0/#{view}/{id}"
VIEW = {"spam": "trash"}

AUTH_ERROR_MARKERS = (
    "failed to get token",
    "gmail auth failed",
    "insufficientpermissions",
    "access_token_scope_insufficient",
    "invalid_grant",
    "unauthenticated",
    "401 unauthorized",
    "token expired",
)
ANGLE_ADDR_RE = re.compile(r"^(.*?)<([^<>]+)>$")


class GwsError(Exception):
    """Raised when a `gws` command fails or returns an API error."""


def gws_cmd(args: list[str]) -> list[str]:
    if shutil.which("gws"):
        return ["gws", *args]
    return ["mise", "exec", "--", "gws", *args]


def _clean_stderr(stderr: str) -> str:
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not line.lstrip().startswith("Using keyring backend:")
    ]
    return " ".join(lines)


def _compact_error_output(stdout: str, stderr: str) -> str:
    parts: list[str] = []
    out_clean = " ".join(stdout.split())
    if out_clean:
        parts.append(out_clean)
    err_clean = _clean_stderr(stderr)
    if err_clean:
        parts.append(err_clean)
    return " ".join(parts).strip()


def is_auth_failure(returncode: int, stdout: str, stderr: str) -> bool:
    if returncode == 2:
        return True
    combined = f"{stdout}\n{stderr}".lower()
    if any(marker in combined for marker in AUTH_ERROR_MARKERS):
        return True
    return "403" in combined and ("permission" in combined or "scope" in combined or "auth" in combined)


def triage(query: str) -> list[dict[str, Any]]:
    try:
        out = subprocess.run(
            gws_cmd(["gmail", "+triage", "--query", query, "--max", str(MAX_FETCH), "--format", "json"]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GWS_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise GwsError(f"gws timeout ({query}): exceeded {GWS_TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise GwsError(f"gws exec failed ({query}): {exc}") from exc

    # Zero hits: exit 0 + non-JSON "No messages found ..." (on stderr in gws >=0.22).
    # Auth failure: exit 2 + parseable {"error": ...} JSON, which .get("messages", [])
    # would turn into a silent "0 mails" — so check exit code and error key before trusting it.
    # Parse JSON first so a subject containing "No messages found" can't fake 0 hits.
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        data = None
    if data is None and out.returncode == 0 and "No messages found" in out.stdout + out.stderr:
        return []
    if out.returncode != 0 or not isinstance(data, dict) or "error" in data:
        raise GwsError(f"gws error ({query}):\n{out.stdout}{out.stderr}")
    messages = data.get("messages", [])
    if not isinstance(messages, list):
        return []
    return [m for m in messages if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]]


def _parse_json_pages(stdout: str) -> list[dict[str, Any]] | None:
    stripped = stdout.strip()
    if not stripped:
        return None
    try:
        single = json.loads(stripped)
    except json.JSONDecodeError:
        pages: list[dict[str, Any]] = []
        for line in stripped.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                return None
            if not isinstance(item, dict):
                return None
            pages.append(item)
        return pages or None
    return [single] if isinstance(single, dict) else None


def list_category_ids(cat: str) -> tuple[set[str], bool]:
    """List remaining message IDs for `cat` across pages via `users.messages.list`."""
    query = CATS[cat][1]
    params: dict[str, Any] = {
        "userId": "me",
        "q": query,
        "maxResults": VERIFY_MAX_RESULTS,
    }
    if cat == "spam":
        params["includeSpamTrash"] = True

    try:
        out = subprocess.run(
            gws_cmd([
                "gmail",
                "users",
                "messages",
                "list",
                "--params",
                json.dumps(params),
                "--page-all",
                "--page-limit",
                str(VERIFY_PAGE_LIMIT),
                "--format",
                "json",
            ]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GWS_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise GwsError(f"gws timeout ({query}): exceeded {GWS_TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise GwsError(f"gws exec failed ({query}): {exc}") from exc

    pages = _parse_json_pages(out.stdout)
    if pages is None and out.returncode == 0 and "No messages found" in out.stdout + out.stderr:
        return set(), False
    if out.returncode != 0 or not pages or any("error" in p for p in pages):
        raise GwsError(f"gws error ({query}):\n{out.stdout}{out.stderr}")

    ids: set[str] = set()
    for page in pages:
        msgs = page.get("messages") or []
        if isinstance(msgs, list):
            for m in msgs:
                if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
                    ids.add(m["id"])
    last_token = pages[-1].get("nextPageToken")
    has_more = isinstance(last_token, str) and bool(last_token)
    return ids, has_more


def list_all_ids(cats: list[str]) -> dict[str, tuple[set[str], bool]]:
    if not cats:
        return {}
    with ThreadPoolExecutor(max_workers=len(cats)) as ex:
        return dict(zip(cats, ex.map(list_category_ids, cats)))


def _parse_datetime(date: str | None) -> datetime | None:
    if not date:
        return None
    try:
        parsed = parsedate_to_datetime(date)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(JST)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def jst(date: str | None) -> str:
    if not date:
        return ""
    parsed = _parse_datetime(date)
    return parsed.strftime("%Y-%m-%d %H:%M") if parsed is not None else date.strip()


def _sort_key(msg: dict[str, Any]) -> tuple[int, float]:
    parsed = _parse_datetime(msg.get("date"))
    if parsed is None:
        return (0, 0.0)
    return (1, parsed.timestamp())


def sender(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    # Unquoted commas in display names (e.g. `Acme, Inc. <news@example.com>`) make
    # parseaddr() treat the comma as an address separator and return ('', '').
    m = ANGLE_ADDR_RE.match(text)
    if m:
        prefix = m.group(1).strip().strip('"').strip()
        addr_part = m.group(2).strip()
        if prefix:
            return prefix
        if addr_part:
            return addr_part
    name, addr = parseaddr(text)
    cleaned_name = name.strip().strip('"').strip()
    if cleaned_name:
        return cleaned_name
    if addr:
        return addr
    return text.strip("<>")


def cell(s: str | None) -> str:
    text = s or ""
    return text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def fetch_all(cats: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not cats:
        return {}

    def run(c: str) -> list[dict[str, Any]]:
        return sorted(triage(CATS[c][1]), key=_sort_key, reverse=True)

    with ThreadPoolExecutor(max_workers=len(cats)) as ex:
        raw = dict(zip(cats, ex.map(run, cats)))

    # Deduplicate across categories in `cats` (ORDER) priority so a message matching
    # e.g. both `category:purchases` and `category:promotions` is neither double-counted
    # nor archived via `promotions` when the user asks to keep `purchases`.
    seen: set[str] = set()
    deduped: dict[str, list[dict[str, Any]]] = {}
    for c in cats:
        unique: list[dict[str, Any]] = []
        for m in raw[c]:
            mid = m["id"]
            if mid not in seen:
                seen.add(mid)
                unique.append(m)
        deduped[c] = unique
    return deduped


def link(cat: str, msg_id: str) -> str:
    return f"[開く]({GMAIL_URL.format(view=VIEW.get(cat, 'all'), id=msg_id)})"


def table(cat: str, msgs: list[dict[str, Any]]) -> list[str]:
    if not msgs:
        return ["対象のメールはありません"]
    rows = ["| # | 送信者 | 件名 | 日時 | リンク |", "|---|--------|------|------|--------|"]
    for i, m in enumerate(msgs, 1):
        subj = cell(m.get("subject")) or "(件名なし)"
        rows.append(
            f"| {i} | {cell(sender(m.get('from')))} | {subj} | {cell(jst(m.get('date')))} | {link(cat, m['id'])} |"
        )
    if len(msgs) >= MAX_FETCH:
        rows.append("")
        rows.append(f"> ※ 取得上限（{MAX_FETCH}件）に達しているため、未表示のメールがある可能性があります。")
    return rows


def save_state(payload: dict[str, list[str]]) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(dir=STATE.parent, prefix=".last.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        tmp_path.replace(STATE)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def fetch(cats: list[str]) -> int:
    ordered = [c for c in ORDER if c in cats]
    # Remove any leftover state from an earlier session so a failed fetch never leaves stale IDs behind.
    STATE.unlink(missing_ok=True)
    res = fetch_all(ordered)
    save_state({c: [m["id"] for m in res[c]] for c in ordered})

    out: list[str] = []
    if "spam" in ordered:
        out += [f"## 削除対象（迷惑メール {len(res['spam'])}件）", ""] + table("spam", res["spam"]) + [""]
    archive = [c for c in ordered if c != "spam"]
    if archive:
        out += ["## アーカイブ対象", ""]
        for c in archive:
            out += [f"### {CATS[c][0]}（{len(res[c])}件）", ""] + table(c, res[c]) + [""]
    print("\n".join(out).rstrip())
    print("\nCOUNTS " + " ".join(f"{c}={len(res[c])}" for c in ordered))
    return 0


def has_json_error(stdout: str) -> bool:
    if not stdout.strip():
        return False
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and "error" in data


def _run_write(args: list[str], dry: bool) -> tuple[str | None, bool]:
    """Run one write; return (error_string_or_None, is_auth_error)."""
    if dry:
        print("DRY", " ".join(args))
        return None, False
    try:
        out = subprocess.run(
            gws_cmd(["gmail", "users", "messages", *args]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GWS_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"{args[0]}: timeout after {GWS_TIMEOUT_SECONDS}s", False
    except OSError as exc:
        return f"{args[0]}: {exc}", False
    if out.returncode != 0 or has_json_error(out.stdout):
        detail = _compact_error_output(out.stdout, out.stderr)
        err_msg = f"{args[0]}: {detail}".strip() if detail else args[0]
        return err_msg, is_auth_failure(out.returncode, out.stdout, out.stderr)
    return None, False


def gws(args: list[str], dry: bool) -> str | None:
    """Run one write; return an error string, or None on success."""
    err, _ = _run_write(args, dry)
    return err


def load_state() -> dict[str, list[str]]:
    if not STATE.exists():
        raise GwsError(f"state file not found: {STATE} (run `fetch` first)")
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GwsError(f"failed to read state file {STATE}: {exc}") from exc
    if not isinstance(data, dict):
        raise GwsError(f"invalid state format in {STATE}")
    parsed: dict[str, list[str]] = {}
    for c, ids in data.items():
        if c not in CATS or not isinstance(ids, list) or any(not isinstance(i, str) or not i.strip() for i in ids):
            raise GwsError(f"invalid state format in {STATE}")
        parsed[c] = list(dict.fromkeys(i.strip() for i in ids))
    return parsed


def _split_exclude_value(raw: str) -> list[str]:
    parts = [p.strip() for p in raw.split(",")]
    if not parts or any(not p or p.startswith("-") or p in CATS for p in parts):
        raise ValueError("--exclude requires valid message ID(s), not empty values, flags, or category names")
    return parts


def parse_apply_args(raw_args: list[str]) -> tuple[list[str], set[str], bool]:
    cats: list[str] = []
    excluded: set[str] = set()
    dry = False
    i = 0
    while i < len(raw_args):
        arg = raw_args[i]
        if arg == "--dry-run":
            dry = True
            i += 1
        elif arg == "--exclude":
            if i + 1 >= len(raw_args) or raw_args[i + 1].startswith("-") or raw_args[i + 1] in CATS:
                raise ValueError("--exclude requires a message ID")
            i += 1
            while i < len(raw_args) and not raw_args[i].startswith("-") and raw_args[i] not in CATS:
                excluded.update(_split_exclude_value(raw_args[i]))
                i += 1
        elif arg.startswith("--exclude="):
            val = arg.partition("=")[2]
            if not val:
                raise ValueError("--exclude requires a message ID")
            excluded.update(_split_exclude_value(val))
            i += 1
        elif arg in CATS:
            if arg not in cats:
                cats.append(arg)
            i += 1
        else:
            raise ValueError(f"unknown apply argument: {arg}")
    return cats, excluded, dry


def apply(selected_cats: list[str] | None = None, excluded_ids: set[str] | None = None, *, dry: bool = False) -> int:
    state = load_state()
    excluded = excluded_ids or set()
    if selected_cats:
        not_fetched = [c for c in selected_cats if c not in state]
        if not_fetched:
            raise GwsError(f"category not in last fetch state: {not_fetched} (run `fetch` first)")
        target_cats = [c for c in ORDER if c in selected_cats]
    else:
        target_cats = [c for c in ORDER if c in state]

    if excluded:
        target_pool = {msg_id for c in target_cats for msg_id in state.get(c, [])}
        unknown_excluded = sorted(excluded - target_pool)
        if unknown_excluded:
            raise GwsError(
                f"excluded message ID not in target categories of last fetch: {unknown_excluded} "
                "(pass message ID from link URL, not row #)"
            )

    target_ids_by_cat: dict[str, list[str]] = {}
    excluded_count_by_cat: dict[str, int] = {}
    jobs: list[list[str]] = []
    for c in target_cats:
        orig_ids = state.get(c, [])
        ids = [msg_id for msg_id in orig_ids if msg_id not in excluded]
        target_ids_by_cat[c] = ids
        excluded_count_by_cat[c] = len(orig_ids) - len(ids)
        if not ids:
            continue
        if c == "spam":
            for msg_id in ids:
                jobs.append(["trash", "--params", json.dumps({"userId": "me", "id": msg_id})])
        else:
            for start in range(0, len(ids), BATCH_MODIFY_LIMIT):
                chunk = ids[start : start + BATCH_MODIFY_LIMIT]
                jobs.append([
                    "batchModify",
                    "--params",
                    '{"userId":"me"}',
                    "--json",
                    json.dumps({"ids": chunk, "removeLabelIds": ["INBOX", "UNREAD"]}),
                ])

    errors: list[str] = []
    if jobs:
        if dry:
            for job in jobs:
                _run_write(job, True)
            return 0
        # Probe the first job alone so an expired/under-scoped token stops after 1 call
        # without fanning out or discarding STATE before any mail is modified.
        first_err, first_is_auth = _run_write(jobs[0], False)
        if first_err and first_is_auth:
            raise GwsError(f"gws auth error ({first_err})")
        if first_err:
            errors.append(first_err)
        rest = jobs[1:]
        if rest:
            with ThreadPoolExecutor(max_workers=min(8, len(rest))) as ex:
                errors.extend(e for e in ex.map(lambda a: gws(a, False), rest) if e)
    elif dry:
        return 0

    try:
        active_cats = [c for c in target_cats if target_ids_by_cat.get(c)]
        after = list_all_ids(active_cats)
    except GwsError as exc:
        if errors:
            unique_errs = "; ".join(dict.fromkeys(errors))
            raise GwsError(f"{exc}\nwrite errors before verification failure: {unique_errs}") from exc
        raise
    finally:
        STATE.unlink(missing_ok=True)

    print("## クリーンアップ完了\n")
    has_failure = False
    known_fetched_ids = {mid for cat_ids in state.values() for mid in cat_ids}
    for c in target_cats:
        orig_ids = state[c]
        ids = target_ids_by_cat[c]
        excl = excluded_count_by_cat[c]
        if not ids:
            suffix = f"（除外 {excl}件）" if excl else ""
            print(f"- **{CATS[c][0]}**: 対象なし{suffix}")
            continue
        now, has_more = after.get(c, (set(), False))
        left = [i for i in ids if i in now]
        # Exclude all originally fetched IDs (across categories) so excluded messages/categories are not counted as new arrivals.
        unprocessed = len(now - known_fetched_ids)
        if left:
            has_failure = True
            line = f"- **{LABELS[c]}**: {len(ids) - len(left)}件 ✅ / 失敗 {len(left)}件 ❌ ({', '.join(left)})"
        else:
            line = f"- **{LABELS[c]}**: {len(ids)}件 ✅"
        if excl:
            line += f"（除外 {excl}件）"
        if unprocessed:
            more = "以上" if has_more else ""
            if len(orig_ids) >= MAX_FETCH:
                line += f"（上限外・新着 {unprocessed}件{more}、未処理）"
            else:
                line += f"（処理中に新着 {unprocessed}件{more}、未処理）"
        print(line)

    if errors:
        # The re-query above decides success; these are only to explain any ❌ rows.
        print("\n## gwsエラー\n")
        for e in dict.fromkeys(errors):
            print(f"- {e}")

    return 1 if has_failure else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print((__doc__ or "").strip())
        return 0
    if not args or args[0] not in ("fetch", "apply"):
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2
    if any(a in ("-h", "--help") for a in args[1:]):
        print((__doc__ or "").strip())
        return 0
    try:
        if args[0] == "fetch":
            cats = args[1:] or ORDER
            bad = [c for c in cats if c not in CATS]
            if bad:
                print(f"unknown category: {bad}", file=sys.stderr)
                return 2
            return fetch(cats)
        try:
            selected_cats, excluded_ids, dry = parse_apply_args(args[1:])
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return apply(selected_cats, excluded_ids, dry=dry)
    except GwsError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
