#!/usr/bin/env bash
# Search past Claude Code, Codex, and Antigravity (agy) sessions for literal terms and rank them.
#
# Usage: search-sessions.sh [--all] [--days N] [--cwd DIR] [--] TERM [TERM...]
#   --all     search every project instead of only DIR (default: $PWD)
#   --days N  only look at sessions modified in the last N days (default: 60)
#   --cwd DIR target project directory when --all is not set (default: $PWD)
#
# Every TERM must appear in a session file (AND, case-insensitive, literal).
# Output: TSV sorted best-first, one session per line:
#   tool  id  modified  prompt_hits  user_hits  cwd  first_prompt
# prompt_hits counts prompts the user typed that contain a term;
# user_hits counts all user-role / tool-result lines that do.
# The calling Claude/Codex/Antigravity session and subagent threads are excluded.
# Works with macOS /bin/bash 3.2; files are scanned in parallel via xargs -P.
set -euo pipefail

# ---------- per-file worker (internal; invoked through xargs) ----------
# Reads settings from SS_TERMS, SS_TERMS_JSON, SS_CWD, SS_ALL,
# SS_SELF_CLAUDE, SS_SELF_CODEX, SS_SELF_AGY, SS_HAS_ZSTD, SS_TMP.

# True when the file contains every term. grep reads the file itself,
# because `cmd | grep -q` breaks the pipe and fails under pipefail.
has_all_terms() {
  local f="$1" rest="$SS_TERMS"$'\n' t
  while [[ -n "$rest" ]]; do
    t="${rest%%$'\n'*}"
    rest="${rest#*$'\n'}"
    [[ -n "$t" ]] || continue
    grep -qiF -- "$t" "$f" || return 1
  done
}

mtime() { stat -f '%Sm' -t '%Y-%m-%d %H:%M' "$1" 2>/dev/null || date -r "$1" '+%Y-%m-%d %H:%M'; }

scan_claude() {
  local f="$1" id cwd_fallback
  id=$(basename "$f" .jsonl)
  [[ -n "$SS_SELF_CLAUDE" && "$id" == "$SS_SELF_CLAUDE" ]] && return 0
  has_all_terms "$f" || return 0
  cwd_fallback=$(grep -m1 -o '"cwd":"[^"]*"' "$f" 2>/dev/null | head -n1 | sed 's/^"cwd":"//; s/"$//' || true)
  # Only user-role lines matter; filtering with grep first keeps jq fast on long transcripts.
  (grep -F '"type":"user"' "$f" 2>/dev/null || true) | jq -r \
    --argjson terms "$SS_TERMS_JSON" \
    --arg id "$id" \
    --arg mod "$(mtime "$f")" \
    --arg cwd_fallback "$cwd_fallback" \
    -s '
    def hit: (ascii_downcase) as $s | any($terms[]; . as $t | $s | contains($t));
    def all_text:
      if type == "string" then .
      elif type == "array" then (
        map(
          if type == "string" then .
          elif type == "object" then
            if (.content? | type) == "array" then (.content | map(.text? // "" | tostring) | join(" "))
            else (.text? // .content? // "" | tostring)
            end
          else ""
          end
        ) | join(" ")
      )
      else ""
      end;
    def prompt_text:
      if type == "string" then .
      elif type == "array" then (
        map(select(type == "object" and .type? == "text") | .text? // "") | join("\n")
      )
      else ""
      end;
    map(select(.type == "user" and ((.isSidechain // false) | not) and ((.isMeta // false) | not))) as $u
    | ($u
       | map((.message.content | prompt_text)
             | sub("^\\s+"; "")
             | select(length > 0
                      and ((startswith("<")
                            or startswith("Another Claude session sent a message")
                            or startswith("[Request interrupted by user")) | not)))) as $prompts
    | [ "claude", $id, $mod,
        ($prompts | map(select(hit)) | length),
        ($u | map((.message.content | all_text) | select(hit)) | length),
        ([ .[] | .cwd? // empty ] | first // $cwd_fallback),
        (($prompts | first // "") | gsub("[\t\r\n]+"; " ") | .[0:120]) ]
    | @tsv' 2>/dev/null || true
}

scan_codex() {
  local f="$1" meta p
  # Check the session_meta line before decompressing the whole file.
  if [[ "$f" == *.zst ]]; then
    ((SS_HAS_ZSTD)) || return 0
    meta=$( (zstd -dcq "$f" 2>/dev/null || true) | head -n1)
  else
    meta=$(head -n1 "$f")
  fi
  # Only user-started threads: subagents (guardian reviews, spawned reviewers) have an object "source".
  [[ "$meta" == *'"source":"'* ]] || return 0
  [[ -n "$SS_SELF_CODEX" && "$meta" == *"\"id\":\"$SS_SELF_CODEX\""* ]] && return 0
  [[ "$SS_ALL" == 1 || "$meta" == *"\"cwd\":\"$SS_CWD\""* ]] || return 0
  if [[ "$f" == *.zst ]]; then
    p=$(mktemp "$SS_TMP/codex.XXXXXX")
    if ! zstd -dcq "$f" >|"$p" 2>/dev/null; then
      command rm -f "$p"
      return 0
    fi
  else
    p="$f"
  fi
  has_all_terms "$p" || { [[ "$p" == "$f" ]] || command rm -f "$p"; return 0; }
  (grep -F '"role":"user"' "$p" 2>/dev/null || true) | jq -r \
    --argjson terms "$SS_TERMS_JSON" \
    --arg mod "$(mtime "$f")" \
    --arg meta "$meta" \
    --arg self "$SS_SELF_CODEX" \
    -s '
    def hit: (ascii_downcase) as $s | any($terms[]; . as $t | $s | contains($t));
    def ctext:
      if type == "string" then .
      elif type == "array" then (map(if type == "object" then (.text? // "") else "" end) | join(" "))
      else ""
      end;
    ($meta | fromjson? | .payload // {}) as $m
    | select(($m.id // "") != "" and ($self == "" or $m.id != $self))
    | [ .[] | select(.payload.type? == "message" and .payload.role? == "user")
        | (.payload.content | ctext) ] as $u
    | ($u | map(sub("^\\s+"; "")
                | select(length > 0 and ((startswith("<") or startswith("# AGENTS.md")) | not)))) as $prompts
    | [ "codex", $m.id, $mod,
        ($prompts | map(select(hit)) | length),
        ($u | map(select(hit)) | length),
        ($m.cwd // ""),
        (($prompts | first // "") | gsub("[\t\r\n]+"; " ") | .[0:120]) ]
    | @tsv' 2>/dev/null || true
  [[ "$p" == "$f" ]] || command rm -f "$p"
}

scan_agy() {
  local f="$1" id cwd=""
  id=$(basename "$(dirname "$(dirname "$(dirname "$f")")")")
  [[ -f "$SS_TMP/agy/$id" ]] && cwd=$(<"$SS_TMP/agy/$id")
  has_all_terms "$f" || return 0
  (grep -E '"type":[[:space:]]*"(USER_INPUT|GENERIC)"' "$f" 2>/dev/null || true) | jq -r \
    --argjson terms "$SS_TERMS_JSON" \
    --arg id "$id" \
    --arg mod "$(mtime "$f")" \
    --arg cwd "$cwd" \
    -s '
    def hit: (ascii_downcase) as $s | any($terms[]; . as $t | $s | contains($t));
    def clean_req:
      if test("<user_request>"; "s") then (capture("<user_request>\\s*(?<b>.*?)\\s*</user_request>"; "s").b // .)
      elif test("<USER_REQUEST>"; "s") then (capture("<USER_REQUEST>\\s*(?<b>.*?)\\s*</USER_REQUEST>"; "s").b // .)
      else .
      end
      | gsub("<(?:runtime_info|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:runtime_info|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>"; ""; "s")
      | sub("^\\s+"; "") | sub("\\s+$"; "");
    ([ .[] | select(.type == "USER_INPUT" and ((.source // "") == "" or .source == "USER_EXPLICIT"))
       | (.content // "" | tostring | clean_req) | select(length > 0) ]) as $prompts
    | ([ .[] | if .type == "USER_INPUT" then (.content // "" | tostring | clean_req)
               elif .type == "GENERIC" then (.content // "" | tostring)
               else "" end | select(length > 0) ]) as $u
    | select(($prompts | length) > 0)
    | [ "agy", $id, $mod,
        ($prompts | map(select(hit)) | length),
        ($u | map(select(hit)) | length),
        $cwd,
        (($prompts | first // "") | gsub("[\t\r\n]+"; " ") | .[0:120]) ]
    | @tsv' 2>/dev/null || true
}

if [[ "${1:-}" == "--_scan" ]]; then
  [[ -z "${3:-}" ]] || "scan_$2" "$3"
  exit 0
fi

# ---------- main ----------
usage() {
  echo "usage: $0 [--all] [--days N] [--cwd DIR] [--] TERM [TERM...]" >&2
  exit 2
}

normalize_dir() {
  local d="$1"
  while [[ "$d" != "/" && "$d" == */ ]]; do
    d="${d%/}"
  done
  printf '%s' "$d"
}

list_agy_files() {
  command -v python3 >/dev/null 2>&1 || return 0
  /usr/bin/env python3 -B -I -c '
import glob, json, os, shutil, sqlite3, sys, time, urllib.parse

tmp_dir, target_cwd, all_flag, days_s, self_id, roots_env = sys.argv[1:7]
all_projects = all_flag == "1"
cutoff = time.time() - int(days_s) * 86400
home = os.path.expanduser("~")
roots = roots_env.split(":") if roots_env else [f"{home}/.gemini/antigravity", f"{home}/.gemini/antigravity-cli"]
cwd_dir = os.path.join(tmp_dir, "agy")
os.makedirs(cwd_dir, exist_ok=True)

def norm(d):
    while d != "/" and d.endswith("/"):
        d = d[:-1]
    return d

def query_db(path):
    qpath = urllib.parse.quote(path, safe="/")
    out = {}
    con = sqlite3.connect(f"file:{qpath}?mode=ro", uri=True)
    try:
        cur = con.execute("SELECT conversation_id, workspace_uris, parent_conversation_id, nesting_depth FROM conversation_summaries")
        for cid, ws_raw, parent_id, depth in cur.fetchall():
            cwd = ""
            if isinstance(ws_raw, str) and ws_raw:
                try:
                    uris = json.loads(ws_raw)
                except json.JSONDecodeError:
                    uris = []
                if isinstance(uris, list):
                    for u in uris:
                        if isinstance(u, str) and u.startswith("file://"):
                            cand = urllib.parse.unquote(urllib.parse.urlparse(u).path)
                            if cand:
                                cwd = norm(cand)
                                break
            is_sub = bool(parent_id) or (isinstance(depth, int) and depth > 0)
            out[str(cid)] = (cwd, is_sub)
    finally:
        con.close()
    return out

def load_meta(root, idx):
    db = os.path.join(root, "conversation_summaries.db")
    if not os.path.isfile(db):
        return {}
    try:
        return query_db(db)
    except sqlite3.OperationalError:
        try:
            copy_dir = os.path.join(tmp_dir, f"db-{idx}")
            os.makedirs(copy_dir, exist_ok=True)
            dst = os.path.join(copy_dir, "conversation_summaries.db")
            shutil.copy2(db, dst)
            for suf in ("-wal", "-shm"):
                if os.path.isfile(db + suf):
                    shutil.copy2(db + suf, dst + suf)
            return query_db(dst)
        except (sqlite3.Error, OSError) as exc:
            print(f"warning: failed to read {db}: {exc}", file=sys.stderr)
            return {}
    except sqlite3.Error as exc:
        print(f"warning: failed to read {db}: {exc}", file=sys.stderr)
        return {}

seen = set()
for idx, root in enumerate(roots):
    if not root or not os.path.isdir(root):
        continue
    meta = load_meta(root, idx)
    for p in glob.glob(os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl")):
        cid = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(p))))
        if cid in ("", ".", "..") or cid in seen or (self_id and cid == self_id):
            continue
        try:
            if os.path.getmtime(p) < cutoff:
                continue
        except OSError:
            continue
        cwd, is_sub = meta.get(cid, ("", False))
        if is_sub or (not all_projects and cwd != target_cwd):
            continue
        seen.add(cid)
        if cwd:
            with open(os.path.join(cwd_dir, cid), "w", encoding="utf-8") as fh:
                fh.write(cwd)
        sys.stdout.buffer.write(p.encode("utf-8") + b"\0")
' "$SS_TMP" "$SS_CWD" "$SS_ALL" "$days" "$SS_SELF_AGY" "${SS_AGY_ROOTS:-}"
}

all=0
days=60
cwd="$PWD"
terms=()
while (($#)); do
  case "$1" in
    --all) all=1; shift ;;
    --days)
      (($# >= 2)) || { echo "--days requires a value" >&2; usage; }
      days="$2"
      shift 2
      ;;
    --cwd)
      (($# >= 2)) || { echo "--cwd requires a value" >&2; usage; }
      cwd="$2"
      shift 2
      ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    --)
      shift
      while (($#)); do
        terms+=("$1")
        shift
      done
      break
      ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) terms+=("$1"); shift ;;
  esac
done

[[ "$days" =~ ^[1-9][0-9]*$ ]] || { echo "--days must be a positive integer: $days" >&2; exit 2; }
((${#terms[@]})) || usage
for t in "${terms[@]}"; do
  [[ -n "$t" ]] || { echo "search term must not be empty" >&2; exit 2; }
done
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

cwd=$(normalize_dir "$cwd")

SS_TMP=$(mktemp -d "${TMPDIR:-/tmp}/search-sessions.XXXXXX")
trap 'command rm -rf "$SS_TMP"' EXIT
SS_TERMS=$(printf '%s\n' "${terms[@]}")
SS_TERMS_JSON=$(printf '%s\n' "${terms[@]}" | jq -R . | jq -s 'map(ascii_downcase)')
SS_CWD="$cwd"
SS_ALL="$all"
SS_SELF_CLAUDE="${CLAUDE_CODE_SESSION_ID:-}"
SS_SELF_CODEX="${CODEX_THREAD_ID:-}"
SS_SELF_AGY="${ANTIGRAVITY_CONVERSATION_ID:-}"
SS_HAS_ZSTD=0
command -v zstd >/dev/null 2>&1 && SS_HAS_ZSTD=1
export SS_TMP SS_TERMS SS_TERMS_JSON SS_CWD SS_ALL SS_SELF_CLAUDE SS_SELF_CODEX SS_SELF_AGY SS_HAS_ZSTD

jobs_n=8
self_path="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
claude_root="${SS_CLAUDE_ROOT:-$HOME/.claude/projects}"
codex_root="${SS_CODEX_ROOT:-$HOME/.codex/sessions}"

if (( ! SS_HAS_ZSTD )) && [[ -d "$codex_root" ]]; then
  if [[ -n "$( (find "$codex_root" -name 'rollout-*.jsonl.zst' -mtime "-$days" 2>/dev/null || true) | head -n1 )" ]]; then
    echo "warning: zstd not found; skipping compressed Codex (.zst) sessions" >&2
  fi
fi

{
  if [[ -d "$claude_root" ]]; then
    if ((all)); then
      find "$claude_root" -mindepth 2 -maxdepth 2 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null
    else
      d="$claude_root/$(printf '%s' "$cwd" | sed 's/[^A-Za-z0-9-]/-/g')"
      if [[ -d "$d" ]]; then
        find "$d" -maxdepth 1 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null
      fi
    fi
  fi | xargs -0 -r -n1 -P "$jobs_n" bash "$self_path" --_scan claude

  if [[ -d "$codex_root" ]]; then
    find "$codex_root" -name 'rollout-*.jsonl*' -mtime "-$days" -print0 2>/dev/null
  fi | xargs -0 -r -n1 -P "$jobs_n" bash "$self_path" --_scan codex

  list_agy_files | xargs -0 -r -n1 -P "$jobs_n" bash "$self_path" --_scan agy
} | sort -t $'\t' -k4,4nr -k5,5nr -k3,3r
