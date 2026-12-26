#!/usr/bin/env bash
# Sourced by <host>/watch.sh: argument parsing, result output, and poll timing.
#
# The host loops over: begin_poll, read its own state, then settle/emit_result/poll_failed, end_poll.

parse_watch_args() {
  local usage="Usage: watch.sh <target> [--interval <sec>] [--timeout <sec>] [--startup-timeout <sec>]"
  target="" interval=10 timeout=7200 startup_timeout=60
  while (($# > 0)); do
    case "$1" in
      --interval|--timeout|--startup-timeout)
        [[ "${2:-}" =~ ^[1-9][0-9]*$ ]] || { echo "$1 requires a positive number of seconds" >&2; exit 2; }
        case "$1" in
          --interval) interval="$2" ;;
          --timeout) timeout="$2" ;;
          --startup-timeout) startup_timeout="$2" ;;
        esac
        shift 2
        ;;
      -h|--help)
        printf '%s\n' "$usage

Poll until the agent's turn ends or needs someone, then print STATE=, TITLE=, and MSG= and exit 0.
  --interval         seconds between polls (default: 10)
  --timeout          longest total wait (default: 7200)
  --startup-timeout  how long an idle agent may stay idle before it counts as finished (default: 60)"
        exit 0
        ;;
      -*) printf 'Unknown option: %s\n%s\n' "$1" "$usage" >&2; exit 2 ;;
      *)
        [[ -z "$target" ]] || { printf 'Unexpected argument: %s\n%s\n' "$1" "$usage" >&2; exit 2; }
        target="$1"
        shift
        ;;
    esac
  done
  [[ -n "$target" ]] || { echo "$usage" >&2; exit 2; }

  SECONDS=0
  poll_count=0 failures=0 seen_working=0 elapsed=0 last_sec=0 sleep_skew=0
  last_title="" last_msg=""
}

# Split the lines of $1 into the variables named after it; missing lines become empty.
# Not a here-string: bash 3.2 needs a writable /tmp or current directory for those.
split_lines() {
  local rest="$1"$'\n'
  shift
  while (($# > 0)); do
    printf -v "$1" '%s' "${rest%%$'\n'*}"
    rest="${rest#*$'\n'}"
    shift
  done
}

# Update $elapsed from $SECONDS while discounting jumps larger than $1 + $2 (system sleep).
advance_clock() {
  local now=$SECONDS delta
  delta=$((now - last_sec))
  if ((delta < 0)); then
    sleep_skew=$((sleep_skew + delta))
  elif ((delta > $1 + $2)); then
    sleep_skew=$((sleep_skew + delta - $1))
  fi
  last_sec=$now
  elapsed=$((now - sleep_skew))
}

emit_result() {
  printf 'STATE=%s\nTITLE=%s\nMSG=%s\n' "$1" "$last_title" "${last_msg:-${2:-}}"
  exit 0
}

begin_poll() {
  poll_count=$((poll_count + 1))
  advance_clock 0 5
}

# A turn counts as ended once it was seen working, or once it stayed idle through startup.
turn_started() {
  ((seen_working || elapsed >= startup_timeout))
}

# The host could not be read. The first poll exits 1 (wrong setup); later ones tolerate two in a row.
poll_failed() {
  if ((poll_count == 1)); then
    printf 'Cannot read the state of %s:\n%s\n' "$target" "$1" >&2
    exit 1
  fi
  failures=$((failures + 1))
  ((failures < 3)) || emit_result error "$(printf '%s' "$1" | tr '\r\n' '  ')"
}

end_poll() {
  local deadline=$timeout remaining wait_sec
  advance_clock 1 30
  ((elapsed < timeout)) || emit_result timeout
  if ((!seen_working && elapsed < startup_timeout && startup_timeout < timeout)); then
    deadline=$startup_timeout
  fi
  remaining=$((deadline - elapsed))
  wait_sec=$((remaining < interval ? remaining : interval))
  sleep "$wait_sec"
  advance_clock "$wait_sec" 5
}
