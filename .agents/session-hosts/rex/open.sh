#!/usr/bin/env bash
# Open an agent in a new Rex pane or tab. Arguments: see ../lib/open.sh or --help.
#   --direction  right or down splits the calling pane; tab opens a tab in the same session
#   --session    opens a tab in the named session instead, creating the session if it does not exist
#
# Prints the screen tail and a summary line (block=... status=started|start_failed ...).
set -euo pipefail

# shellcheck source=../lib/open.sh
source "$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/../lib/open.sh"

parse_open_args "$@"
if [[ -n "$session" ]]; then
  [[ "${direction:-tab}" == "tab" ]] || die "--session opens a tab; --direction $direction cannot be combined with it" 2
  [[ "$session" != -* ]] || die "Invalid --session: $session" 2
  direction="tab"
fi
direction="${direction:-right}"
case "$direction" in
  right|down|tab) ;;
  *) die "Invalid --direction: $direction (expected right, down, or tab)" 2 ;;
esac
case "$kind" in
  ""|claude|codex|agy) ;;
  *) die "Invalid --kind: $kind (expected claude, codex, or agy)" 2 ;;
esac

[[ -n "${REX_BLOCK:-}" ]] || die "Not running inside Rex (REX_BLOCK is empty)"
command -v rex >/dev/null 2>&1 || die "rex is required"
command -v jq >/dev/null 2>&1 || die "jq is required"
prepare_open

if [[ -z "$kind" ]]; then
  status_out=$(rex block call -s "$REX_BLOCK" -b "$REX_BLOCK" program_status 2>&1) || die "Cannot read the calling block's program_status:
$status_out"
  kind=$(printf '%s\n' "$status_out" | jq -r '
    {"claude-code": "claude", "claude": "claude", "codex": "codex", "antigravity": "agy", "agy": "agy"} as $kinds
    | first(.records[]? | (.app, .effective_app) | $kinds[. // ""] // empty)' 2>/dev/null || true)
  [[ -n "$kind" ]] || die "Could not determine the calling agent's kind; pass --kind <claude|codex|agy>"
fi
build_agent_args
append_prompt_arg

session_created=no
common=(-c "$cwd" --interactive --json)
placed=("${common[@]}" --label "$label")
((focus)) || placed+=(--focus=false)
case "$direction" in
  right) open_cmd=(split -b "$REX_BLOCK" --split right "${placed[@]}") ;;
  down) open_cmd=(split -b "$REX_BLOCK" --split below "${placed[@]}") ;;
  tab) open_cmd=(run -s "$REX_BLOCK" "${placed[@]}") ;;
esac
if [[ -n "$session" ]]; then
  # Match labels exactly: rex itself also accepts ID suffixes, which could pick another session.
  listing=$(rex session ls --short=false --json 2>&1) || die "rex session ls failed:
$listing"
  matches=$(printf '%s\n' "$listing" | jq -r --arg s "$session" \
    '.sessions[] | select(.label == $s or .session_id == $s) | .session_id') || die "Failed to parse rex session ls:
$listing"
  case "$matches" in
    "")
      [[ "$session" != session:* ]] || die "Session not found: $session"
      open_cmd=(new "$session" --window "$label" "${common[@]}")
      session_created=yes
      ;;
    *$'\n'*) die "More than one session is named $session; pass a full session ID:
$matches" ;;
    *) open_cmd=(run -s "$matches" "${placed[@]}") ;;
  esac
fi

open_out=$(rex "${open_cmd[@]}" -- "$kind" "${agent_args[@]}" 2>&1) || die "rex ${open_cmd[0]} failed:
$open_out"
block=$(printf '%s\n' "$open_out" | jq -r '.block_ids[0]? // .initial_windows[0].block_ids[0] // empty' 2>/dev/null || true)
[[ -n "$block" ]] || die "Failed to parse the block ID from rex ${open_cmd[0]}:
$open_out"

target=(-s "$block" -b "$block")
if [[ "$session_created" == "yes" ]]; then
  rex block rename -s "$block" "$block" "$label" >/dev/null 2>&1 || true
fi
location=$(rex block inspect -s "$block" "$block" --json 2>/dev/null |
  jq -r '"session=\(.session_id // "unknown") window=\(.block.window_id // "unknown")"' 2>/dev/null || true)

# Why the agent is no longer running, or nothing while it runs.
startup_error() {
  local proc_out
  proc_out=$(rex block call "${target[@]}" process 2>&1) || {
    printf 'block closed or unreachable: %s' "$proc_out"
    return
  }
  printf '%s\n' "$proc_out" | jq -r '
    .last_exit // empty | "command exited: exit_code=\(.exit_code)" + (if .error then " (\(.error))" else "" end)' 2>/dev/null || true
}

# Wait until the agent draws something, then check that it stayed alive.
sleep 2
for _ in 1 2 3 4; do
  start_err=$(startup_error)
  [[ -z "$start_err" ]] || break
  screen=$(rex capture "${target[@]}" --trim 2>/dev/null || true)
  if [[ "$screen" == *[![:space:]]* ]]; then
    sleep 1
    start_err=$(startup_error)
    break
  fi
  sleep 1
done

result=0 status=started
if [[ -n "$start_err" ]]; then
  printf 'agent start failed: %s\n' "$start_err" >&2
  result=1 status=start_failed
fi
if screen=$(rex capture "${target[@]}" --trim 2>&1); then
  printf '%s\n' "$screen" | tail -n 20
else
  printf 'failed to capture the screen of %s:\n%s\n' "$block" "$screen" >&2
  result=1
fi
echo "block=$block ${location:-session=unknown window=unknown} session_created=$session_created label=$label kind=$kind cwd=$cwd direction=$direction status=$status $summary_source"
exit "$result"
