#!/usr/bin/env bash
# Split the calling Herdr pane and resume a past Claude Code or Codex session in the new pane.
#
# Usage: open-in-herdr.sh --tool claude|codex --id SESSION_ID [--cwd DIR] [--direction right|down] [--no-focus]
#   --cwd        directory to resume in (use the session's own cwd; default: $PWD)
#   --direction  split direction; default picks right for a wide pane, down otherwise
#   --no-focus   keep focus in the calling pane
#
# Must run outside the Claude Code sandbox (the Herdr socket is blocked inside it).
# Prints the new pane ID and the tail of its screen.
set -euo pipefail

tool=""
id=""
cwd="$PWD"
direction=""
focus=1
while (($#)); do
  case "$1" in
    --tool) tool="$2"; shift 2 ;;
    --id) id="$2"; shift 2 ;;
    --cwd) cwd="$2"; shift 2 ;;
    --direction) direction="$2"; shift 2 ;;
    --no-focus) focus=0; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[[ "${HERDR_ENV:-}" == 1 ]] || { echo "not running inside Herdr" >&2; exit 1; }
[[ -n "$id" ]] || { echo "--id is required" >&2; exit 2; }
[[ -d "$cwd" ]] || { echo "cwd does not exist: $cwd" >&2; exit 1; }
case "$tool" in
  claude) cmd="claude --resume $id" ;;
  codex) cmd="codex resume $id" ;;
  *) echo "--tool must be claude or codex" >&2; exit 2 ;;
esac

if [[ -z "$direction" ]]; then
  # Terminal cells are about twice as tall as wide, so compare width against 2x height.
  direction=$(herdr pane layout --pane "$HERDR_PANE_ID" | jq -r --arg p "$HERDR_PANE_ID" '
    .result.layout.panes[] | select(.pane_id == $p) | .rect
    | if .width >= 2 * .height then "right" else "down" end')
fi

split_args=(pane split --current --direction "$direction" --cwd "$cwd")
((focus)) || split_args+=(--no-focus)
pane=$(herdr "${split_args[@]}" | jq -r '.result.pane.pane_id')
[[ -n "$pane" && "$pane" != null ]] || { echo "pane split failed" >&2; exit 1; }

herdr pane run "$pane" "$cmd" >/dev/null
# The resumed UI takes a few seconds to draw; a timeout here is not a failure.
herdr pane wait-output "$pane" --regex '(?i)(resume|❯|›|error|not found)' --timeout 15000 >/dev/null 2>&1 || true
sleep 2
herdr pane read "$pane" --source visible --lines 20 | tail -20
echo "pane=$pane tool=$tool id=$id cwd=$cwd direction=$direction"
