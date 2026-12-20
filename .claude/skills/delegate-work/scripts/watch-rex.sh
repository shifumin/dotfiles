#!/usr/bin/env bash
# Watch a Rex block's program_status until an agent turn settles, blocks, or exits.
#
# Usage: watch-rex.sh <block-id> [--interval <sec>] [--timeout <sec>] [--startup-timeout <sec>]
#   <block-id>         full Rex block ID (block:...), not the caller's own REX_BLOCK
#   --interval         poll interval in seconds (default: 10)
#   --timeout          maximum total wait in seconds (default: 7200)
#   --startup-timeout  max seconds to wait without seeing working before settling (default: 60)
#
# Output on stdout (exit 0):
#   STATE=<done|idle|blocked|error|gone|timeout>
#   TITLE=<last program_status title>
#   MSG=<last program_status msg>
set -euo pipefail

usage_line="Usage: watch-rex.sh <block-id> [--interval <sec>] [--timeout <sec>] [--startup-timeout <sec>]"

print_help() {
  cat <<EOF
$usage_line

Watch a Rex block's program_status until an agent turn settles, blocks, or exits.

Arguments:
  <block-id>                Full Rex block ID (block:...), not REX_BLOCK

Options:
  --interval <sec>          Poll interval in seconds (default: 10)
  --timeout <sec>           Maximum total wait in seconds (default: 7200)
  --startup-timeout <sec>   Max wait without seeing working before settling (default: 60)
  -h, --help                Show this help and exit

Output:
  STATE=<done|idle|blocked|error|gone|timeout>
  TITLE=<last program_status title>
  MSG=<last program_status msg>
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

block=""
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
      [[ -z "$block" ]] || { printf 'Unexpected argument: %s\n' "$1" >&2; usage; }
      block="$1"
      shift
      ;;
  esac
done

[[ -n "$block" ]] || usage
[[ "$block" =~ ^block:[A-Za-z0-9_-]+$ ]] || {
  printf 'Invalid block ID: %s (expected full ID block:...)\n' "$block" >&2
  exit 2
}
if [[ -n "${REX_BLOCK:-}" && "$block" == "$REX_BLOCK" ]]; then
  printf 'Refusing to watch own REX_BLOCK: %s\n' "$block" >&2
  exit 2
fi

command -v rex >/dev/null 2>&1 || { echo "rex is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

SECONDS=0
poll_count=0
seen_working=0
empty_after_working=0
conn_failures=0
initial_state="__unset__"
last_title=""
last_msg=""

while true; do
  poll_count=$((poll_count + 1))
  elapsed=$SECONDS

  call_exit=0
  status_out=$(rex block call -b "$block" program_status 2>&1) || call_exit=$?

  if (( call_exit != 0 )); then
    if (( call_exit == 3 )) || [[ "$status_out" == *"not found"* ]]; then
      emit_result "gone" "$last_title" "$last_msg"
    fi
    if (( poll_count == 1 )); then
      printf 'rex block call program_status failed:\n%s\n' "$status_out" >&2
      exit 1
    fi
    conn_failures=$((conn_failures + 1))
    if (( conn_failures >= 3 )); then
      err_line=$(printf '%s\n' "$status_out" | tr '\r\n' '  ')
      emit_result "error" "$last_title" "${last_msg:-$err_line}"
    fi
  else
    conn_failures=0
    jq_exit=0
    parsed=$(printf '%s\n' "$status_out" | jq -r '
      ((.records // []) | (map(select((.id // "") == "")) + .)[0]) as $rec |
      if $rec == null then
        "", "", "", "END"
      else
        (($rec.state // "") | gsub("[\\r\\n]+"; " ")),
        (($rec.title // "") | gsub("[\\r\\n]+"; " ")),
        (($rec.msg // "") | gsub("[\\r\\n]+"; " ")),
        "END"
      end
    ' 2>/dev/null) || jq_exit=$?

    if (( jq_exit != 0 )); then
      if (( poll_count == 1 )); then
        printf 'Failed to parse program_status JSON:\n%s\n' "$status_out" >&2
        exit 1
      fi
      emit_result "error" "$last_title" "$last_msg"
    fi

    state="${parsed%%$'\n'*}"
    rest="${parsed#*$'\n'}"
    title="${rest%%$'\n'*}"
    rest="${rest#*$'\n'}"
    msg="${rest%%$'\n'*}"

    if [[ -n "$state" ]]; then
      case "$state" in
        idle|working|done|blocked|error) ;;
        *) state="idle" ;;
      esac
      last_title="$title"
      last_msg="$msg"
    fi

    if [[ "$initial_state" == "__unset__" ]]; then
      initial_state="$state"
    fi

    if [[ -z "$state" ]]; then
      proc_exit=0
      proc_out=$(rex block call -b "$block" process 2>&1) || proc_exit=$?
      if (( proc_exit != 0 )); then
        if (( proc_exit == 3 )) || [[ "$proc_out" == *"not found"* ]]; then
          emit_result "gone" "$last_title" "$last_msg"
        fi
      else
        proc_parsed=$(printf '%s\n' "$proc_out" | jq -r '
          (if .last_exit == null then "" else (.last_exit.exit_code | tostring) end),
          ((.last_exit.error // "") | gsub("[\\r\\n]+"; " ")),
          ((.foreground.name // "") | gsub("[\\r\\n]+"; " ")),
          "END"
        ' 2>/dev/null || printf '\n\n\nEND')
        exit_code="${proc_parsed%%$'\n'*}"
        proc_rest="${proc_parsed#*$'\n'}"
        exit_err="${proc_rest%%$'\n'*}"
        proc_rest="${proc_rest#*$'\n'}"
        fg_name="${proc_rest%%$'\n'*}"

        if [[ -n "$exit_code" ]]; then
          if [[ "$exit_code" == "0" ]]; then
            emit_result "gone" "$last_title" "$last_msg"
          fi
          emit_result "error" "$last_title" "${last_msg:-${exit_err:-exit_code=$exit_code}}"
        fi

        if (( seen_working == 1 )); then
          empty_after_working=$((empty_after_working + 1))
          if (( empty_after_working >= 2 )); then
            case "$fg_name" in
              zsh|-zsh|bash|-bash|sh|-sh|fish|-fish)
                emit_result "gone" "$last_title" "$last_msg"
                ;;
              *)
                emit_result "idle" "$last_title" "$last_msg"
                ;;
            esac
          fi
        elif (( elapsed >= startup_timeout )); then
          emit_result "timeout" "$last_title" "$last_msg"
        fi
      fi
    else
      empty_after_working=0
      case "$state" in
        working)
          seen_working=1
          ;;
        blocked)
          emit_result "blocked" "$last_title" "$last_msg"
          ;;
        error)
          if (( seen_working == 1 )) || [[ "$initial_state" != "error" ]] || (( elapsed >= startup_timeout )); then
            emit_result "error" "$last_title" "$last_msg"
          fi
          ;;
        done|idle)
          if (( seen_working == 1 )) || (( elapsed >= startup_timeout )); then
            emit_result "$state" "$last_title" "$last_msg"
          fi
          ;;
      esac
    fi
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
