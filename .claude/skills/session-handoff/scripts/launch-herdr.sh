#!/usr/bin/env bash
# Split the calling Herdr pane, start an interactive agent, and submit a handoff prompt.
#
# Usage: launch-herdr.sh <handoff-file> [--kind <agent-kind>] [--model <model>] [--direction right|down]
#   --kind       Herdr agent kind (e.g. claude, codex, agy; default: detected from HERDR_PANE_ID)
#   --model      model name passed via --model <model> to the agent CLI
#   --direction  split direction: right or down (default: right; focus stays in the calling pane)
#
# For --kind codex, prepends --approve-for-me to the agent CLI arguments.
# Runs inside the sandbox when the Herdr socket is allowed; retry outside only on PermissionDenied / Operation not permitted.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: launch-herdr.sh <handoff-file> [--kind <agent-kind>] [--model <model>] [--direction right|down]
EOF
  exit 2
}

print_help() {
  cat <<'EOF'
Split the calling Herdr pane, start an interactive agent, and submit a handoff prompt.

Usage: launch-herdr.sh <handoff-file> [--kind <agent-kind>] [--model <model>] [--direction right|down]
  --kind       Herdr agent kind (e.g. claude, codex, agy; default: detected from HERDR_PANE_ID)
  --model      model name passed via --model <model> to the agent CLI
  --direction  split direction: right or down (default: right; focus stays in the calling pane)

For --kind codex, prepends --approve-for-me to the agent CLI arguments.
Runs inside the sandbox when the Herdr socket is allowed; retry outside only on PermissionDenied / Operation not permitted.
EOF
  exit 0
}

read_pane_tail() {
  local agent_name="$1" pane_id="$2" out=""
  if out=$(herdr agent read "$agent_name" --source recent-unwrapped --lines 40 2>/dev/null) && [[ -n "$out" ]]; then
    printf '%s\n' "$out" | tail -n 25
  elif out=$(herdr pane read "$pane_id" --source visible --lines 25 2>/dev/null) && [[ -n "$out" ]]; then
    printf '%s\n' "$out" | tail -n 25
  fi
}

if (($# < 1)); then
  usage
fi

handoff_file=""
kind=""
kind_set=0
model=""
direction="right"

while (($# > 0)); do
  case "$1" in
    --kind)
      (($# >= 2)) || { echo "--kind requires a value" >&2; usage; }
      kind="$2"
      kind_set=1
      shift 2
      ;;
    --model)
      (($# >= 2)) || { echo "--model requires a value" >&2; usage; }
      [[ -n "$2" ]] || { echo "--model cannot be empty" >&2; exit 2; }
      model="$2"
      shift 2
      ;;
    --direction)
      (($# >= 2)) || { echo "--direction requires a value" >&2; usage; }
      direction="$2"
      shift 2
      ;;
    -h|--help)
      print_help
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage
      ;;
    *)
      [[ -z "$handoff_file" ]] || { echo "Unexpected argument: $1" >&2; usage; }
      handoff_file="$1"
      shift
      ;;
  esac
done

[[ -n "$handoff_file" ]] || usage

if ((kind_set)); then
  [[ "$kind" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "Invalid --kind: $kind" >&2; exit 2; }
fi

case "$direction" in
  right|down) ;;
  *)
    echo "Invalid --direction: $direction (expected right or down)" >&2
    exit 2
    ;;
esac

[[ "${HERDR_ENV:-}" == "1" ]] || { echo "Not running inside Herdr (HERDR_ENV!=1)" >&2; exit 1; }
command -v herdr >/dev/null 2>&1 || { echo "herdr is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

if [[ ! -f "$handoff_file" || ! -s "$handoff_file" ]]; then
  echo "Handoff file missing or empty: $handoff_file" >&2
  exit 1
fi
handoff_dir=$(CDPATH='' cd -- "$(dirname -- "$handoff_file")" >/dev/null && pwd)
handoff_abs="${handoff_dir%/}/$(basename -- "$handoff_file")"

prompt_text=$(<"$handoff_abs")
if [[ -z "${prompt_text//[[:space:]]/}" ]]; then
  echo "Handoff file missing or empty: $handoff_file" >&2
  exit 1
fi

if [[ -z "$kind" ]]; then
  if [[ -n "${HERDR_PANE_ID:-}" ]]; then
    get_out=$(herdr agent get "$HERDR_PANE_ID" 2>&1) || {
      printf 'herdr agent get failed (pass --kind <kind> if no agent is registered on this pane):\n%s\n' "$get_out" >&2
      exit 1
    }
    kind=$(printf '%s\n' "$get_out" | jq -r '.result.agent.kind // .result.kind // empty' 2>/dev/null || true)
  fi
  if [[ -z "$kind" ]]; then
    echo "Could not determine current agent kind; pass --kind <kind>" >&2
    exit 1
  fi
fi

agent_args=()
if [[ "$kind" == "codex" ]]; then
  agent_args+=("--approve-for-me")
fi
if [[ -n "$model" ]]; then
  agent_args+=("--model" "$model")
fi

raw_name="handoff-$(date +%m%d-%H%M%S)-$$"
name="${raw_name:0:32}"
split_out=$(herdr pane split --current --direction "$direction" --cwd "$PWD" --no-focus 2>&1) || {
  printf 'herdr pane split failed:\n%s\n' "$split_out" >&2
  exit 1
}
pane=$(printf '%s\n' "$split_out" | jq -r '.result.pane.pane_id // empty' 2>/dev/null || true)
if [[ -z "$pane" ]]; then
  printf 'Failed to parse pane_id from herdr pane split:\n%s\n' "$split_out" >&2
  exit 1
fi

# Retry while the newly split pane's shell is still initializing.
started=0
start_err=""
for _ in 1 2 3 4 5 6 7 8 9 10; do
  start_cmd=(herdr agent start "$name" --kind "$kind" --pane "$pane" --timeout 60000)
  if ((${#agent_args[@]} > 0)); then
    start_cmd+=(-- "${agent_args[@]}")
  fi
  if start_err=$("${start_cmd[@]}" 2>&1); then
    started=1
    break
  fi
  if printf '%s\n' "$start_err" | grep -q 'agent_pane_busy'; then
    sleep 1
    continue
  fi
  break
done

if (( ! started )); then
  printf 'herdr agent start failed (pane=%s, agent=%s, kind=%s):\n%s\n' "$pane" "$name" "$kind" "$start_err" >&2
  read_pane_tail "$name" "$pane"
  echo "pane=$pane agent=$name kind=$kind direction=$direction status=start_failed file=$handoff_abs"
  exit 1
fi

prompt_exit=0
prompt_out=$(herdr agent prompt "$name" "$prompt_text" --wait --timeout 180000 2>&1) || prompt_exit=$?

status=""
if (( prompt_exit == 0 )); then
  status=$(printf '%s\n' "$prompt_out" | jq -r '.result.agent.agent_status // .result.agent_status // empty' 2>/dev/null || true)
fi
if [[ -z "$status" ]]; then
  if get_out=$(herdr agent get "$name" 2>/dev/null); then
    status=$(printf '%s\n' "$get_out" | jq -r '.result.agent.agent_status // .result.agent_status // empty' 2>/dev/null || true)
  fi
fi
if [[ -z "$status" ]]; then
  if (( prompt_exit == 0 )); then
    status="started"
  else
    status="prompt_failed"
  fi
fi

summary="pane=$pane agent=$name kind=$kind direction=$direction status=$status file=$handoff_abs"

if (( prompt_exit != 0 )); then
  printf 'herdr agent prompt exited with %d (do not re-send without checking output below):\n%s\n' "$prompt_exit" "$prompt_out" >&2
  read_pane_tail "$name" "$pane"
  echo "$summary"
  exit "$prompt_exit"
fi

if read_out=$(herdr agent read "$name" --source recent-unwrapped --lines 40 2>&1); then
  if [[ -n "$read_out" ]]; then
    printf '%s\n' "$read_out" | tail -n 25
  fi
else
  printf 'herdr agent read failed (check pane %s directly):\n%s\n' "$pane" "$read_out" >&2
fi
echo "$summary"
