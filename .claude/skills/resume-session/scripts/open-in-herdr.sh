#!/usr/bin/env bash
# Split the calling Herdr pane and resume a past Claude Code or Codex session via `herdr agent start`.
#
# Usage: open-in-herdr.sh --tool claude|codex --id SESSION_ID [--cwd DIR] [--direction right|down] [--no-focus]
#   --cwd        directory to resume in (use the session's own cwd; default: $PWD)
#   --direction  split direction; default picks right for a wide pane, down otherwise
#   --no-focus   keep focus in the calling pane
#
# Runs inside the sandbox when the Herdr socket is allowed; retry outside only on PermissionDenied.
# Prints the visible screen tail and a summary line with pane/agent IDs.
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
  claude) agent_args=(--resume "$id") ;;
  codex) agent_args=(resume "$id") ;;
  *) echo "--tool must be claude or codex" >&2; exit 2 ;;
esac

[[ "$id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "invalid --id: $id" >&2; exit 2; }
if [[ -n "$direction" && "$direction" != "right" && "$direction" != "down" ]]; then
  echo "invalid --direction: $direction (expected right or down)" >&2
  exit 2
fi

[[ "${HERDR_ENV:-}" == "1" ]] || { echo "not running inside Herdr (HERDR_ENV!=1)" >&2; exit 1; }
command -v herdr >/dev/null 2>&1 || { echo "herdr is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

cwd=$(normalize_dir "$cwd")
[[ -d "$cwd" ]] || { echo "cwd does not exist: $cwd" >&2; exit 1; }

if [[ -z "$direction" ]]; then
  if [[ -n "${HERDR_PANE_ID:-}" ]]; then
    layout_out=$(herdr pane layout --pane "$HERDR_PANE_ID" 2>&1) || {
      printf 'herdr pane layout failed:\n%s\n' "$layout_out" >&2
      exit 1
    }
    # Terminal cells are about twice as tall as wide, so compare width against 2x height.
    direction=$(printf '%s\n' "$layout_out" | jq -r --arg p "$HERDR_PANE_ID" '
      (.result.layout.panes // [])[] | select(.pane_id == $p) | .rect
      | if .width >= 2 * .height then "right" else "down" end' | head -n1)
  fi
  if [[ "$direction" != "right" && "$direction" != "down" ]]; then
    echo "could not determine split direction; pass --direction right|down" >&2
    exit 1
  fi
fi

split_args=(pane split --current --direction "$direction" --cwd "$cwd")
((focus)) || split_args+=(--no-focus)
split_out=$(herdr "${split_args[@]}" 2>&1) || {
  printf 'herdr pane split failed:\n%s\n' "$split_out" >&2
  exit 1
}
pane=$(printf '%s\n' "$split_out" | jq -r '.result.pane.pane_id // empty')
if [[ -z "$pane" ]]; then
  printf 'failed to parse pane_id from herdr pane split:\n%s\n' "$split_out" >&2
  exit 1
fi

short_id=$(printf '%s' "$id" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9' | cut -c1-8)
raw_name="resume-${short_id:-s}-$(date +%H%M%S)-$$"
name="${raw_name:0:32}"

# Retry while the newly split pane's shell is still initializing.
started=0
start_err=""
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if start_err=$(herdr agent start "$name" --kind "$tool" --pane "$pane" --timeout 60000 -- "${agent_args[@]}" 2>&1); then
    started=1
    break
  fi
  if printf '%s\n' "$start_err" | grep -q 'agent_pane_busy'; then
    sleep 1
    continue
  fi
  break
done

summary="pane=$pane agent=$name tool=$tool id=$id cwd=$cwd direction=$direction"

if (( ! started )); then
  printf 'herdr agent start failed (pane=%s, agent=%s, tool=%s):\n%s\n' "$pane" "$name" "$tool" "$start_err" >&2
  if pane_out=$(herdr pane read "$pane" --source visible --lines 20 2>/dev/null); then
    printf '%s\n' "$pane_out" | tail -20
  fi
  echo "$summary"
  exit 1
fi

if read_out=$(herdr agent read "$name" --source visible --lines 20 2>/dev/null); then
  printf '%s\n' "$read_out" | tail -20
elif read_out=$(herdr pane read "$pane" --source visible --lines 20 2>/dev/null); then
  printf '%s\n' "$read_out" | tail -20
else
  echo "failed to read pane output; inspect $pane directly" >&2
fi
echo "$summary"
