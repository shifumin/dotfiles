#!/usr/bin/env bash
# Watch a Rex block's program_status until the agent's turn ends or needs someone.
# Arguments: see ../lib/watch.sh or --help. <target> is a full block ID (block:...) in any session.
#
# STATE=done|idle|blocked|error|gone|not_found|timeout
#   gone       the agent exited, or a block this watch had read is no longer on the server
#   not_found  the block was already absent at the first poll (closed earlier, or a wrong ID or server)
set -euo pipefail

# shellcheck source=../lib/watch.sh
source "$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/../lib/watch.sh"

parse_watch_args "$@"
[[ "$target" =~ ^block:[A-Za-z0-9_-]+$ ]] || { echo "Invalid block ID: $target (expected full ID block:...)" >&2; exit 2; }
[[ "$target" != "${REX_BLOCK:-}" ]] || { echo "Refusing to watch own REX_BLOCK: $target" >&2; exit 2; }
command -v rex >/dev/null 2>&1 || { echo "rex is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

seen_block=0

# Call a block method into $out, or handle the failure and return 1.
call_block() {
  local listing code=0
  # -s with the block's own ID finds it in any session; -b alone only searches the caller's.
  out=$(rex block call -s "$target" -b "$target" "$1" 2>&1) || code=$?
  ((code != 0)) || { seen_block=1; return 0; }
  # "not found" can also mean that the lookup went wrong, so ask the server for every block.
  if ((code == 3)) && listing=$(rex block ls -A -q --short=false 2>/dev/null) &&
    ! grep -qxF -- "$target" <<<"$listing"; then
    ((seen_block)) || emit_result not_found "$out"
    emit_result gone
  fi
  poll_failed "$out"
  return 1
}

initial_state="" empty_after_working=0
while true; do
  begin_poll
  if call_block program_status; then
    fields=$(printf '%s\n' "$out" | jq -r '
      ((.records // []) | (map(select((.id // "") == "")) + .)[0] // {}) as $rec
      | ($rec.state, $rec.title, $rec.msg) | (. // "") | gsub("[\\r\\n]+"; " ")' 2>/dev/null) ||
      { poll_failed "Unexpected program_status: $out"; emit_result error; }
    { IFS= read -r state; IFS= read -r title; IFS= read -r msg; } <<<"$fields" || true
    ((poll_count > 1)) || initial_state="$state"

    if [[ -n "$state" ]]; then
      failures=0 empty_after_working=0
      last_title="$title" last_msg="$msg"
      case "$state" in
        working) seen_working=1 ;;
        blocked) emit_result blocked ;;
        # An error left over from before this turn only counts once startup is over.
        error) if [[ "$initial_state" != "error" ]] || turn_started; then emit_result error; fi ;;
        done) if turn_started; then emit_result "done"; fi ;;
        *) if turn_started; then emit_result idle; fi ;;
      esac
    elif call_block process; then
      # No status report: the agent exited, never reports, or stopped reporting after its turn.
      failures=0
      fields=$(printf '%s\n' "$out" | jq -r '
        (.last_exit.exit_code, .last_exit.error, .foreground.name)
        | (. // "") | tostring | gsub("[\\r\\n]+"; " ")' 2>/dev/null || true)
      { IFS= read -r exit_code; IFS= read -r exit_error; IFS= read -r foreground; } <<<"$fields" || true
      case "$exit_code" in
        "") ;;
        0) emit_result gone ;;
        *) emit_result error "${exit_error:-exit_code=$exit_code}" ;;
      esac
      if ((seen_working)); then
        empty_after_working=$((empty_after_working + 1))
        if ((empty_after_working >= 2)); then
          case "${foreground#-}" in
            zsh|bash|sh|fish) emit_result gone ;;
            *) emit_result idle ;;
          esac
        fi
      elif turn_started; then
        emit_result timeout
      fi
    fi
  fi
  end_poll
done
