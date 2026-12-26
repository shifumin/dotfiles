#!/usr/bin/env bash
# Open an agent in a new Herdr pane. Arguments: see ../lib/open.sh or --help.
#   --direction  right or down (splits the calling pane); --session is not supported
#
# Prints the screen tail and a summary line (pane=... agent=... status=...).
set -euo pipefail

# shellcheck source=../lib/open.sh
source "$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/../lib/open.sh"

parse_open_args "$@"
[[ -z "$session" ]] || die "--session is not supported in Herdr" 2
direction="${direction:-right}"
[[ "$direction" == "right" || "$direction" == "down" ]] || die "Invalid --direction: $direction (expected right or down)" 2
[[ -z "$kind" || "$kind" =~ ^[a-z][a-z0-9_-]*$ ]] || die "Invalid --kind: $kind" 2

[[ "${HERDR_ENV:-}" == "1" ]] || die "Not running inside Herdr (HERDR_ENV!=1)"
command -v herdr >/dev/null 2>&1 || die "herdr is required"
command -v jq >/dev/null 2>&1 || die "jq is required"
prepare_open

if [[ -z "$kind" ]]; then
  get_out=$(herdr agent get "${HERDR_PANE_ID:-}" 2>&1) || die "herdr agent get failed (pass --kind <kind> if no agent is registered on this pane):
$get_out"
  kind=$(printf '%s\n' "$get_out" | jq -r '.result.agent.agent // empty' 2>/dev/null || true)
  [[ -n "$kind" ]] || die "Could not determine the calling agent's kind; pass --kind <kind>"
fi
build_agent_args

split_cmd=(herdr pane split --current --direction "$direction" --cwd "$cwd")
((focus)) || split_cmd+=(--no-focus)
split_out=$("${split_cmd[@]}" 2>&1) || die "herdr pane split failed:
$split_out"
pane=$(printf '%s\n' "$split_out" | jq -r '.result.pane.pane_id // empty' 2>/dev/null || true)
[[ -n "$pane" ]] || die "Failed to parse pane_id from herdr pane split:
$split_out"

agent="$label"
start_cmd_args=(--kind "$kind" --pane "$pane" --timeout 60000)
((${#agent_args[@]} == 0)) || start_cmd_args+=(-- "${agent_args[@]}")

print_screen() {
  local out="" source=visible
  [[ "$purpose" != "handoff" ]] || source=recent-unwrapped
  out=$(herdr agent read "$agent" --source "$source" --lines 40 2>/dev/null) && [[ -n "$out" ]] ||
    out=$(herdr pane read "$pane" --source visible --lines 25 2>/dev/null) ||
    out="(could not read the screen; inspect $pane directly)"
  printf '%s\n' "$out" | tail -n 25
}

finish() {
  print_screen
  echo "pane=$pane agent=$agent kind=$kind cwd=$cwd direction=$direction status=$1 $summary_source"
  exit "$2"
}

# Retry while the new pane's shell is still starting; rename once if the agent name is taken.
started=0 renamed=0 start_err=""
for _ in 1 2 3 4 5 6 7 8 9 10 11; do
  if start_err=$(herdr agent start "$agent" "${start_cmd_args[@]}" 2>&1); then
    started=1
    break
  elif [[ "$start_err" == *agent_name_taken* ]] && ((!renamed)); then
    suffix="$(date +%H%M%S)-$$"
    agent="$(trim_delims "${label:0:$((31 - ${#suffix}))}")-$suffix"
    renamed=1
  elif [[ "$start_err" == *agent_pane_busy* ]]; then
    sleep 1
  else
    break
  fi
done
if ((!started)); then
  printf 'herdr agent start failed:\n%s\n' "$start_err" >&2
  finish start_failed 1
fi
[[ "$purpose" != "resume" ]] || finish started 0

# A brief only needs to be picked up; a handoff is finished when the first reply is.
if [[ "$purpose" == "brief" ]]; then
  wait_args=(--wait --until working --until blocked --timeout 15000)
else
  wait_args=(--wait --timeout 180000)
fi
prompt_exit=0 status=""
prompt_out=$(herdr agent prompt "$agent" "$prompt_text" "${wait_args[@]}" 2>&1) || prompt_exit=$?
((prompt_exit != 0)) || status_json="$prompt_out"
for _ in 1 2; do
  status=$(printf '%s\n' "${status_json:-}" | jq -r '.result.agent.agent_status // .result.agent_status // empty' 2>/dev/null || true)
  [[ -z "$status" ]] || break
  status_json=$(herdr agent get "$agent" 2>/dev/null || true)
done
status="${status:-unknown}"

if ((prompt_exit != 0)); then
  printf 'herdr agent prompt exited with %d (check the screen before sending again):\n%s\n' "$prompt_exit" "$prompt_out" >&2
  finish "$status" "$prompt_exit"
fi
if [[ "$purpose" == "brief" && "$status" == "blocked" ]]; then
  echo "Agent $agent is waiting for approval or input" >&2
  finish blocked 1
fi
finish "$status" 0
