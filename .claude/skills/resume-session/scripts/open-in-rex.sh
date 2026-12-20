#!/usr/bin/env bash
# Split the calling Rex pane and resume a past Claude Code or Codex session via `rex split`.
#
# Usage: open-in-rex.sh --tool claude|codex --id SESSION_ID [--cwd DIR] [--direction right|down] [--no-focus]
#   --cwd        directory to resume in (use the session's own cwd; default: $PWD)
#   --direction  split direction; default picks right if columns >= 2 * rows, down otherwise (falls back to right if size is unavailable)
#   --no-focus   keep focus in the calling pane
#
# Try inside the sandbox first; retry outside the sandbox if Rex socket connection fails (e.g. operation not permitted).
# Prints the captured screen tail (last 20 lines) and a summary line with the new block ID.
set -euo pipefail

usage() {
  echo "usage: $0 --tool claude|codex --id SESSION_ID [--cwd DIR] [--direction right|down] [--no-focus]" >&2
  exit 2
}

normalize_dir() {
  local d="$1"
  while [[ "$d" != "/" && "$d" == */ ]]; do
    d="${d%/}"
  done
  printf '%s' "$d"
}

tool=""
id=""
cwd="$PWD"
direction=""
focus=1
while (($#)); do
  case "$1" in
    --tool)
      (($# >= 2)) || { echo "--tool requires a value" >&2; usage; }
      tool="$2"
      shift 2
      ;;
    --id)
      (($# >= 2)) || { echo "--id requires a value" >&2; usage; }
      id="$2"
      shift 2
      ;;
    --cwd)
      (($# >= 2)) || { echo "--cwd requires a value" >&2; usage; }
      cwd="$2"
      shift 2
      ;;
    --direction)
      (($# >= 2)) || { echo "--direction requires a value" >&2; usage; }
      direction="$2"
      shift 2
      ;;
    --no-focus) focus=0; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
done

case "$tool" in
  claude) resume_cmd=(claude --resume "$id") ;;
  codex) resume_cmd=(codex resume "$id") ;;
  *) echo "--tool must be claude or codex" >&2; exit 2 ;;
esac

[[ "$id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "invalid --id: $id" >&2; exit 2; }
if [[ -n "$direction" && "$direction" != "right" && "$direction" != "down" ]]; then
  echo "invalid --direction: $direction (expected right or down)" >&2
  exit 2
fi

[[ -n "${REX_BLOCK:-}" ]] || { echo "not running inside Rex (REX_BLOCK is empty)" >&2; exit 1; }
command -v rex >/dev/null 2>&1 || { echo "rex is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

cwd=$(normalize_dir "$cwd")
[[ -d "$cwd" ]] || { echo "cwd does not exist: $cwd" >&2; exit 1; }

if [[ -z "$direction" ]]; then
  if size_out=$(rex block call -b "$REX_BLOCK" size 2>/dev/null); then
    # Terminal cells are about twice as tall as wide, so compare columns against 2x rows.
    direction=$(printf '%s\n' "$size_out" | jq -r '
      if ((.columns // 0) > 0 and (.rows // 0) > 0) then
        if .columns >= 2 * .rows then "right" else "down" end
      else empty end' 2>/dev/null | head -n1 || true)
  fi
  if [[ "$direction" != "right" && "$direction" != "down" ]]; then
    direction="right"
  fi
fi

case "$direction" in
  right) rex_split="right" ;;
  down) rex_split="below" ;;
esac

short_id=$(printf '%s' "$id" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9' | cut -c1-8)
label="resume-${short_id:-s}"

split_args=(split -b "$REX_BLOCK" --split "$rex_split" -c "$cwd" --interactive --label "$label" --json)
((focus)) || split_args+=(--focus=false)
split_args+=(-- "${resume_cmd[@]}")

split_out=$(rex "${split_args[@]}" 2>&1) || {
  printf 'rex split failed:\n%s\n' "$split_out" >&2
  exit 1
}
block=$(printf '%s\n' "$split_out" | jq -r '.block_ids[0] // empty' 2>/dev/null || true)
if [[ -z "$block" ]]; then
  printf 'failed to parse block_id from rex split:\n%s\n' "$split_out" >&2
  exit 1
fi

summary="block=$block tool=$tool id=$id cwd=$cwd direction=$direction"

# Wait briefly for the interactive shell and resumed CLI to render or fail.
started=1
start_err=""
sleep 2
for attempt in 1 2 3 4; do
  if ! proc_out=$(rex block call -b "$block" process 2>&1); then
    started=0
    start_err="block closed or unreachable during startup: $proc_out"
    break
  fi
  exit_info=$(printf '%s\n' "$proc_out" | jq -r '
    if .last_exit != null then
      "exit_code=\(.last_exit.exit_code)" + (if .last_exit.error then " (\(.last_exit.error))" else "" end)
    else empty end' 2>/dev/null || true)
  if [[ -n "$exit_info" ]]; then
    started=0
    start_err="command exited during startup: $exit_info"
    break
  fi
  cap_probe=$(rex capture -b "$block" --trim 2>/dev/null || true)
  if [[ -n "${cap_probe//[[:space:]]/}" ]]; then
    sleep 1
    if ! proc_out=$(rex block call -b "$block" process 2>&1); then
      started=0
      start_err="block closed or unreachable during startup: $proc_out"
    else
      exit_info=$(printf '%s\n' "$proc_out" | jq -r '
        if .last_exit != null then
          "exit_code=\(.last_exit.exit_code)" + (if .last_exit.error then " (\(.last_exit.error))" else "" end)
        else empty end' 2>/dev/null || true)
      if [[ -n "$exit_info" ]]; then
        started=0
        start_err="command exited during startup: $exit_info"
      fi
    fi
    break
  fi
  if [[ "$attempt" -lt 4 ]]; then
    sleep 1
  fi
done

if (( ! started )); then
  printf 'rex session start failed (block=%s, tool=%s):\n%s\n' "$block" "$tool" "$start_err" >&2
  if cap_out=$(rex capture -b "$block" --trim 2>/dev/null) && [[ -n "$cap_out" ]]; then
    printf '%s\n' "$cap_out" | tail -n 20
  fi
  echo "$summary"
  exit 1
fi

if cap_out=$(rex capture -b "$block" --trim 2>&1); then
  if [[ -n "$cap_out" ]]; then
    printf '%s\n' "$cap_out" | tail -n 20
  fi
else
  printf 'failed to capture block output (inspect %s directly):\n%s\n' "$block" "$cap_out" >&2
  echo "$summary"
  exit 1
fi
echo "$summary"
