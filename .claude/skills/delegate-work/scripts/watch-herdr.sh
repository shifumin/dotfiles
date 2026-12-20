#!/usr/bin/env bash
# Watch a Herdr agent's status until a turn settles, blocks, or exits.
#
# Usage: watch-herdr.sh <agent-or-pane-id> [--interval <sec>] [--timeout <sec>] [--startup-timeout <sec>]
#   <agent-or-pane-id> Herdr agent name ([a-z][a-z0-9_-]{0,31}) or pane ID (e.g. w1:p2), not HERDR_PANE_ID
#   --interval         poll interval in seconds (default: 10)
#   --timeout          maximum total wait in seconds (default: 7200)
#   --startup-timeout  max seconds to wait without seeing working before settling (default: 60)
#
# Output on stdout (exit 0):
#   STATE=<done|idle|blocked|error|gone|timeout>
#   TITLE=<last agent title>
#   MSG=<last status message>
set -euo pipefail

usage_line="Usage: watch-herdr.sh <agent-or-pane-id> [--interval <sec>] [--timeout <sec>] [--startup-timeout <sec>]"

print_help() {
  cat <<EOF
$usage_line

Watch a Herdr agent's status until a turn settles, blocks, or exits.

Arguments:
  <agent-or-pane-id>        Herdr agent name ([a-z][a-z0-9_-]{0,31}) or pane ID (e.g. w1:p2)

Options:
  --interval <sec>          Poll interval in seconds (default: 10)
  --timeout <sec>           Maximum total wait in seconds (default: 7200)
  --startup-timeout <sec>   Max wait without seeing working before settling (default: 60)
  -h, --help                Show this help and exit

Output:
  STATE=<done|idle|blocked|error|gone|timeout>
  TITLE=<last agent title>
  MSG=<last status message>
EOF
}

usage() {
  printf '%s\n' "$usage_line" >&2
  exit 2
}

require_pos_int() {
  local flag="$1" val="$2"
  [[ "$val" =~ ^[1-9][0-9]*$ ]] || {
    printf 'Invalid %s: %s (expected positive integer seconds)\n' "$flag" "$val" >&2
    exit 2
  }
}

emit_result() {
  local state="$1" title="${2:-}" msg="${3:-}"
  printf 'STATE=%s\nTITLE=%s\nMSG=%s\n' "$state" "$title" "$msg"
  exit 0
}

target=""
interval=10
timeout=7200
startup_timeout=60

while (($# > 0)); do
  case "$1" in
    --interval)
      (($# >= 2)) || { echo "--interval requires a value" >&2; usage; }
      require_pos_int "--interval" "$2"
      interval="$2"
      shift 2
      ;;
    --timeout)
      (($# >= 2)) || { echo "--timeout requires a value" >&2; usage; }
      require_pos_int "--timeout" "$2"
      timeout="$2"
      shift 2
      ;;
    --startup-timeout)
      (($# >= 2)) || { echo "--startup-timeout requires a value" >&2; usage; }
      require_pos_int "--startup-timeout" "$2"
      startup_timeout="$2"
      shift 2
      ;;
    -h|--help)
      print_help
      exit 0
      ;;
    -*)
      printf 'Unknown option: %s\n' "$1" >&2
      usage
      ;;
    *)
      [[ -z "$target" ]] || { printf 'Unexpected argument: %s\n' "$1" >&2; usage; }
      target="$1"
      shift
      ;;
  esac
done

[[ -n "$target" ]] || usage
[[ "$target" =~ ^([a-z][a-z0-9_-]{0,31}|[a-z][a-z0-9_-]*:[a-z][a-z0-9_-]*)$ ]] || {
  printf 'Invalid Herdr agent target: %s (expected agent name or pane ID such as w1:p2)\n' "$target" >&2
  exit 2
}
if [[ -n "${HERDR_PANE_ID:-}" && "$target" == "$HERDR_PANE_ID" ]]; then
  printf 'Refusing to watch own HERDR_PANE_ID: %s\n' "$target" >&2
  exit 2
fi

[[ "${HERDR_ENV:-}" == "1" ]] || { echo "Not running inside Herdr (HERDR_ENV!=1)" >&2; exit 1; }
command -v herdr >/dev/null 2>&1 || { echo "herdr is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

SECONDS=0
poll_count=0
seen_working=0
conn_failures=0
last_title=""
last_msg=""

while true; do
  poll_count=$((poll_count + 1))
  elapsed=$SECONDS

  call_exit=0
  get_out=$(herdr agent get "$target" 2>&1) || call_exit=$?

  if (( call_exit != 0 )); then
    err_parsed=$(printf '%s\n' "$get_out" | jq -r '
      ((.error.code // "") | gsub("[\\r\\n]+"; " ")),
      ((.error.message // "") | gsub("[\\r\\n]+"; " ")),
      "END"
    ' 2>/dev/null || printf '\n\nEND')
    err_code="${err_parsed%%$'\n'*}"
    err_rest="${err_parsed#*$'\n'}"
    err_msg="${err_rest%%$'\n'*}"

    case "$err_code" in
      *not_found)
        emit_result "gone" "$last_title" "$last_msg"
        ;;
    esac

    if (( poll_count == 1 )); then
      printf 'herdr agent get failed:\n%s\n' "$get_out" >&2
      exit 1
    fi
    conn_failures=$((conn_failures + 1))
    if (( conn_failures >= 3 )); then
      err_line="${err_msg:-$(printf '%s\n' "$get_out" | tr '\r\n' '  ')}"
      emit_result "error" "$last_title" "${last_msg:-$err_line}"
    fi
  else
    conn_failures=0
    jq_exit=0
    parsed=$(printf '%s\n' "$get_out" | jq -r '
      (.result.agent // .result // {}) as $a |
      (($a.agent_status // "") | gsub("[\\r\\n]+"; " ")),
      (($a.title // $a.terminal_title_stripped // $a.terminal_title // "") | gsub("[\\r\\n]+"; " ")),
      (($a.pane_id // "") | gsub("[\\r\\n]+"; " ")),
      "END"
    ' 2>/dev/null) || jq_exit=$?

    if (( jq_exit != 0 )); then
      if (( poll_count == 1 )); then
        printf 'Failed to parse herdr agent get JSON:\n%s\n' "$get_out" >&2
        exit 1
      fi
      emit_result "error" "$last_title" "$last_msg"
    fi

    state="${parsed%%$'\n'*}"
    rest="${parsed#*$'\n'}"
    title="${rest%%$'\n'*}"
    rest="${rest#*$'\n'}"
    pane_id="${rest%%$'\n'*}"

    if [[ -n "${HERDR_PANE_ID:-}" && "$pane_id" == "$HERDR_PANE_ID" ]]; then
      printf 'Refusing to watch own Herdr pane: %s\n' "$HERDR_PANE_ID" >&2
      exit 2
    fi

    last_title="$title"
    last_msg=""

    case "$state" in
      working)
        seen_working=1
        ;;
      blocked)
        emit_result "blocked" "$last_title" "$last_msg"
        ;;
      done|idle)
        if (( seen_working == 1 )) || (( elapsed >= startup_timeout )); then
          emit_result "$state" "$last_title" "$last_msg"
        fi
        ;;
    esac
  fi

  elapsed=$SECONDS
  if (( elapsed >= timeout )); then
    emit_result "timeout" "$last_title" "$last_msg"
  fi

  next_deadline=$timeout
  if (( seen_working == 0 && startup_timeout < next_deadline && elapsed < startup_timeout )); then
    next_deadline=$startup_timeout
  fi
  remaining=$((next_deadline - elapsed))
  sleep_for=$interval
  if (( remaining < sleep_for )); then
    sleep_for=$remaining
  fi
  (( sleep_for > 0 )) || sleep_for=1
  sleep "$sleep_for"
done
