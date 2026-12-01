#!/usr/bin/env bash
# Search past Claude Code and Codex sessions for literal terms and rank them.
#
# Usage: search-sessions.sh [--all] [--days N] [--cwd DIR] TERM [TERM...]
#   --all     search every project instead of only DIR (default: $PWD)
#   --days N  only look at sessions modified in the last N days (default: 60)
#
# Every TERM must appear in a session file (AND, case-insensitive, literal).
# Output: TSV sorted best-first, one session per line:
#   tool  id  modified  prompt_hits  user_hits  cwd  first_prompt
# prompt_hits counts prompts the user typed that contain a term;
# user_hits counts all user-role lines (including tool results) that do.
# The calling Claude session and Codex subagent threads are excluded.
# Works with macOS /bin/bash 3.2; files are scanned in parallel via xargs -P.
set -euo pipefail

# ---------- per-file worker (internal; invoked through xargs) ----------
# Reads settings from SS_TERMS (newline-separated), SS_TERMS_JSON, SS_CWD, SS_ALL, SS_SELF, SS_TMP.

# True when the file contains every term. grep reads the file itself,
# because `cmd | grep -q` breaks the pipe and fails under pipefail.
has_all_terms() {
  local f="$1" t
  while IFS= read -r t; do
    [[ -n "$t" ]] || continue
    grep -qiF -- "$t" "$f" || return 1
  done <<<"$SS_TERMS"
}

mtime() { stat -f '%Sm' -t '%Y-%m-%d %H:%M' "$1"; }

scan_claude() {
  local f="$1" id
  id=$(basename "$f" .jsonl)
  [[ "$id" == "$SS_SELF" ]] && return 0
  has_all_terms "$f" || return 0
  # Only user-role lines matter; filtering with grep first keeps jq fast on long transcripts.
  grep -F '"type":"user"' "$f" 2>/dev/null | jq -r --argjson terms "$SS_TERMS_JSON" \
    --arg id "$id" --arg mod "$(mtime "$f")" -s '
    def hit: (ascii_downcase) as $s | any($terms[]; . as $t | $s | contains($t));
    def text: if type == "string" then . else (map(.text? // .content? // "" | tostring) | join(" ")) end;
    map(select(.type == "user")) as $u
    | ($u | map(select(.message.content | type == "string")
                | .message.content
                | select((startswith("<") or startswith("Another Claude session sent a message")) | not))) as $prompts
    | [ "claude", $id, $mod,
        ($prompts | map(select(hit)) | length),
        ($u | map(.message.content | text | select(hit)) | length),
        ([ .[] | .cwd? // empty ] | first // ""),
        (($prompts | first // "") | gsub("[\t\n]+"; " ") | .[0:120]) ]
    | @tsv' 2>/dev/null || true
}

scan_codex() {
  local f="$1" meta p
  # Check the session_meta line before decompressing the whole file.
  if [[ "$f" == *.zst ]]; then
    meta=$( (zstd -dcq "$f" 2>/dev/null || true) | head -n1)
  else
    meta=$(head -n1 "$f")
  fi
  # Only user-started threads: subagents (guardian reviews, spawned reviewers) have an object "source".
  [[ "$meta" == *'"source":"'* ]] || return 0
  [[ "$SS_ALL" == 1 || "$meta" == *"\"cwd\":\"$SS_CWD\""* ]] || return 0
  if [[ "$f" == *.zst ]]; then
    p="$SS_TMP/$(basename "$f" .zst)"
    zstd -dcq "$f" >"$p" 2>/dev/null || return 0
  else
    p="$f"
  fi
  has_all_terms "$p" || { [[ "$p" == "$f" ]] || rm -f "$p"; return 0; }
  grep -F '"role":"user"' "$p" 2>/dev/null | jq -r --argjson terms "$SS_TERMS_JSON" \
    --arg mod "$(mtime "$f")" --arg meta "$meta" -s '
    def hit: (ascii_downcase) as $s | any($terms[]; . as $t | $s | contains($t));
    ($meta | fromjson | .payload) as $m
    | [ .[] | select(.payload.type? == "message" and .payload.role? == "user")
        | .payload.content | map(.text? // "") | join(" ") ] as $u
    | ($u | map(select((startswith("<") or startswith("# AGENTS.md")) | not))) as $prompts
    | [ "codex", $m.id, $mod,
        ($prompts | map(select(hit)) | length),
        ($u | map(select(hit)) | length),
        ($m.cwd // ""),
        (($prompts | first // "") | gsub("[\t\n]+"; " ") | .[0:120]) ]
    | @tsv' 2>/dev/null || true
  [[ "$p" == "$f" ]] || rm -f "$p"
}

if [[ "${1:-}" == "--_scan" ]]; then
  "scan_$2" "$3"
  exit 0
fi

# ---------- main ----------
all=0
days=60
cwd="$PWD"
terms=()
while (($#)); do
  case "$1" in
    --all) all=1; shift ;;
    --days) days="$2"; shift 2 ;;
    --cwd) cwd="$2"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) terms+=("$1"); shift ;;
  esac
done
((${#terms[@]})) || { echo "usage: $0 [--all] [--days N] [--cwd DIR] TERM..." >&2; exit 2; }

SS_TMP=$(mktemp -d "${TMPDIR:-/tmp}/search-sessions.XXXXXX")
trap 'rm -rf "$SS_TMP"' EXIT
SS_TERMS=$(printf '%s\n' "${terms[@]}")
SS_TERMS_JSON=$(printf '%s\n' "${terms[@]}" | jq -R . | jq -s 'map(ascii_downcase)')
SS_CWD="$cwd"
SS_ALL="$all"
SS_SELF="${CLAUDE_CODE_SESSION_ID:-}"
export SS_TMP SS_TERMS SS_TERMS_JSON SS_CWD SS_ALL SS_SELF

jobs_n=8
self_path="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

{
  claude_root="$HOME/.claude/projects"
  if [[ -d "$claude_root" ]]; then
    if ((all)); then
      find "$claude_root" -mindepth 2 -maxdepth 2 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null
    else
      d="$claude_root/$(printf '%s' "$cwd" | sed 's#[/.]#-#g')"
      if [[ -d "$d" ]]; then find "$d" -maxdepth 1 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null; fi
    fi
  fi | xargs -0 -n1 -P "$jobs_n" bash "$self_path" --_scan claude

  codex_root="$HOME/.codex/sessions"
  if [[ -d "$codex_root" ]]; then
    find "$codex_root" -name 'rollout-*.jsonl*' -mtime "-$days" -print0 2>/dev/null
  fi | xargs -0 -n1 -P "$jobs_n" bash "$self_path" --_scan codex
} | sort -t $'\t' -k4,4nr -k5,5nr -k3,3r
