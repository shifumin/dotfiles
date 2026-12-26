#!/usr/bin/env bash
# Watch a Herdr agent's status until its turn ends or needs someone.
# Arguments: see ../lib/watch.sh or --help. <target> is an agent name or a pane ID (e.g. w1:p2).
#
# STATE=done|idle|blocked|error|gone|timeout
set -euo pipefail

# shellcheck source=../lib/watch.sh
source "$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/../lib/watch.sh"

parse_watch_args "$@"
[[ "$target" =~ ^([a-z][a-z0-9_-]{0,31}|[a-z][A-Za-z0-9_-]*:[a-z][A-Za-z0-9_-]*)$ ]] || {
  echo "Invalid Herdr agent target: $target (expected agent name or pane ID such as w1:p2)" >&2
  exit 2
}
refuse_self() {
  [[ -z "${HERDR_PANE_ID:-}" || "$1" != "$HERDR_PANE_ID" ]] || { echo "Refusing to watch own HERDR_PANE_ID: $1" >&2; exit 2; }
}
refuse_self "$target"
[[ "${HERDR_ENV:-}" == "1" ]] || { echo "Not running inside Herdr (HERDR_ENV!=1)" >&2; exit 1; }
command -v herdr >/dev/null 2>&1 || { echo "herdr is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

while true; do
  begin_poll
  if out=$(herdr agent get "$target" 2>&1); then
    fields=$(printf '%s\n' "$out" | jq -r '
      (.result.agent // .result // {}) as $a
      | ($a.agent_status, ($a.title // $a.terminal_title_stripped // $a.terminal_title), $a.pane_id)
      | (. // "") | gsub("[\\r\\n]+"; " ")' 2>/dev/null) ||
      { poll_failed "Unexpected herdr agent get output: $out"; emit_result error; }
    { IFS= read -r state; IFS= read -r last_title; IFS= read -r pane_id; } <<<"$fields" || true
    refuse_self "$pane_id"
    failures=0
    case "$state" in
      working) seen_working=1 ;;
      blocked) emit_result blocked ;;
      done|idle) if turn_started; then emit_result "$state"; fi ;;
    esac
  else
    error_code=$(printf '%s\n' "$out" | jq -r '.error.code // empty' 2>/dev/null || true)
    [[ "$error_code" != *not_found ]] || emit_result gone
    poll_failed "$out"
  fi
  end_poll
done
