#!/usr/bin/env bash
# Search past Claude Code and Codex sessions for literal terms and rank them.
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
# user_hits counts all user-role lines (including tool results) that do.
# The calling Claude/Codex session and Codex subagent threads are excluded.
# Works with macOS /bin/bash 3.2; files are scanned in parallel via xargs -P.
set -euo pipefail

# ---------- per-file worker (internal; invoked through xargs) ----------
# Reads settings from SS_TERMS, SS_TERMS_JSON, SS_CWD, SS_ALL,
# SS_SELF_CLAUDE, SS_SELF_CODEX, SS_HAS_ZSTD, SS_TMP.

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

if [[ "${1:-}" == "--_scan" ]]; then
  "scan_$2" "$3"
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
SS_HAS_ZSTD=0
command -v zstd >/dev/null 2>&1 && SS_HAS_ZSTD=1
export SS_TMP SS_TERMS SS_TERMS_JSON SS_CWD SS_ALL SS_SELF_CLAUDE SS_SELF_CODEX SS_HAS_ZSTD

jobs_n=8
self_path="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
codex_root="$HOME/.codex/sessions"

if (( ! SS_HAS_ZSTD )) && [[ -d "$codex_root" ]]; then
  if [[ -n "$( (find "$codex_root" -name 'rollout-*.jsonl.zst' -mtime "-$days" 2>/dev/null || true) | head -n1 )" ]]; then
    echo "warning: zstd not found; skipping compressed Codex (.zst) sessions" >&2
  fi
fi

{
  claude_root="$HOME/.claude/projects"
  if [[ -d "$claude_root" ]]; then
    if ((all)); then
      find "$claude_root" -mindepth 2 -maxdepth 2 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null
    else
      d="$claude_root/$(printf '%s' "$cwd" | sed 's/[^A-Za-z0-9-]/-/g')"
      if [[ -d "$d" ]]; then
        find "$d" -maxdepth 1 -name '*.jsonl' -mtime "-$days" -print0 2>/dev/null
      fi
    fi
  fi | xargs -0 -n1 -P "$jobs_n" bash "$self_path" --_scan claude

  if [[ -d "$codex_root" ]]; then
    find "$codex_root" -name 'rollout-*.jsonl*' -mtime "-$days" -print0 2>/dev/null
  fi | xargs -0 -n1 -P "$jobs_n" bash "$self_path" --_scan codex
} | sort -t $'\t' -k4,4nr -k5,5nr -k3,3r
