#!/usr/bin/env bash
# Start the next interactive agent session with a handoff prompt in a new Rex pane (split) or tab.
#
# Usage: launch-rex.sh <handoff-file> [--kind <claude|codex|agy>] [--model <model>] [--direction right|down|tab]
#   --kind       agent CLI to launch: claude, codex, or agy (default: auto-detected from REX_BLOCK program_status)
#   --model      model name passed via --model <model> to the agent CLI
#   --direction  right or down splits the calling pane; tab opens a new tab (window) in the same session
#                (default: right; focus stays in the calling pane)
#
# Passes the full contents of <handoff-file> as the initial prompt (positional after -- for claude, positional for codex, -i for agy).
# For --kind codex, prepends --approve-for-me.
# Try inside the sandbox first; retry outside only on operation not permitted / Rex socket connection errors.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: launch-rex.sh <handoff-file> [--kind <claude|codex|agy>] [--model <model>] [--direction right|down|tab]
EOF
  exit 2
}

print_help() {
  cat <<'EOF'
Start the next interactive agent session with a handoff prompt in a new Rex pane (split) or tab.

Usage: launch-rex.sh <handoff-file> [--kind <claude|codex|agy>] [--model <model>] [--direction right|down|tab]
  --kind       agent CLI to launch: claude, codex, or agy (default: auto-detected from REX_BLOCK program_status)
  --model      model name passed via --model <model> to the agent CLI
  --direction  right or down splits the calling pane; tab opens a new tab (window) in the same session
               (default: right; focus stays in the calling pane)

Passes the full contents of <handoff-file> as the initial prompt (positional after -- for claude, positional for codex, -i for agy).
For --kind codex, prepends --approve-for-me.
Try inside the sandbox first; retry outside only on operation not permitted / Rex socket connection errors.
EOF
  exit 0
}

map_app_to_kind() {
  case "$1" in
    claude-code|claude) printf 'claude' ;;
    codex) printf 'codex' ;;
    antigravity|agy) printf 'agy' ;;
    *) return 1 ;;
  esac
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
  case "$kind" in
    claude|codex|agy) ;;
    *)
      echo "Invalid --kind: $kind (expected claude, codex, or agy)" >&2
      exit 2
      ;;
  esac
fi

case "$direction" in
  right|down|tab) ;;
  *)
    echo "Invalid --direction: $direction (expected right, down, or tab)" >&2
    exit 2
    ;;
esac

[[ -n "${REX_BLOCK:-}" ]] || { echo "Not running inside Rex (REX_BLOCK is empty)" >&2; exit 1; }
command -v rex >/dev/null 2>&1 || { echo "rex is required" >&2; exit 1; }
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
  status_out=$(rex block call -b "$REX_BLOCK" program_status 2>&1) || {
    printf 'rex block call program_status failed:\n%s\n' "$status_out" >&2
    exit 1
  }
  first_app=""
  while IFS= read -r candidate; do
    [[ -n "$candidate" ]] || continue
    [[ -n "$first_app" ]] || first_app="$candidate"
    if kind=$(map_app_to_kind "$candidate"); then
      break
    fi
  done < <(
    printf '%s\n' "$status_out" | jq -r '
      .records[]? | (.app // empty), (.effective_app // empty)
    ' 2>/dev/null || true
  )
  if [[ -z "$kind" ]]; then
    echo "Could not determine current agent kind${first_app:+ (app=$first_app)}; pass --kind <claude|codex|agy>" >&2
    exit 1
  fi
fi

cwd="$PWD"
label="handoff-$(date +%m%d-%H%M%S)"

agent_cmd=("$kind")
if [[ "$kind" == "codex" ]]; then
  agent_cmd+=("--approve-for-me")
fi
if [[ -n "$model" ]]; then
  agent_cmd+=("--model" "$model")
fi
case "$kind" in
  codex)
    agent_cmd+=("$prompt_text")
    ;;
  claude)
    # "--" keeps prompt text from being parsed as an option or swallowed by variadic flags
    agent_cmd+=("--" "$prompt_text")
    ;;
  agy)
    agent_cmd+=("-i" "$prompt_text")
    ;;
esac

case "$direction" in
  right) rex_args=(split -b "$REX_BLOCK" --split right) ;;
  down) rex_args=(split -b "$REX_BLOCK" --split below) ;;
  tab) rex_args=(run -s "$REX_BLOCK") ;;
esac
rex_args+=(-c "$cwd" --interactive --label "$label" --focus=false --json -- "${agent_cmd[@]}")

split_out=$(rex "${rex_args[@]}" 2>&1) || {
  printf 'rex %s failed:\n%s\n' "${rex_args[0]}" "$split_out" >&2
  exit 1
}
block=$(printf '%s\n' "$split_out" | jq -r '.block_ids[0] // empty' 2>/dev/null || true)
if [[ -z "$block" ]]; then
  printf 'Failed to parse block_id from rex %s:\n%s\n' "${rex_args[0]}" "$split_out" >&2
  exit 1
fi

# Report why the block's command is no longer running, or nothing while it still runs.
startup_error() {
  local proc_out exit_info
  if ! proc_out=$(rex block call -b "$block" process 2>&1); then
    printf 'block closed or unreachable during startup: %s' "$proc_out"
    return
  fi
  exit_info=$(printf '%s\n' "$proc_out" | jq -r '
    if .last_exit != null then
      "exit_code=\(.last_exit.exit_code)" + (if .last_exit.error then " (\(.last_exit.error))" else "" end)
    else empty end' 2>/dev/null || true)
  [[ -z "$exit_info" ]] || printf 'command exited during startup: %s' "$exit_info"
}

# Wait for the interactive shell and agent CLI to render, then check it did not exit.
start_err=""
sleep 2
for _ in 1 2 3 4; do
  start_err=$(startup_error)
  [[ -z "$start_err" ]] || break
  cap_probe=$(rex capture -b "$block" --trim 2>/dev/null || true)
  if [[ -n "${cap_probe//[[:space:]]/}" ]]; then
    sleep 1
    start_err=$(startup_error)
    break
  fi
  sleep 1
done
started=1
[[ -z "$start_err" ]] || started=0

if (( ! started )); then
  printf 'rex agent start failed (block=%s, label=%s, kind=%s):\n%s\n' "$block" "$label" "$kind" "$start_err" >&2
  if cap_out=$(rex capture -b "$block" --trim 2>/dev/null) && [[ -n "$cap_out" ]]; then
    printf '%s\n' "$cap_out" | tail -n 20
  fi
  echo "block=$block label=$label kind=$kind direction=$direction status=start_failed file=$handoff_abs"
  exit 1
fi

summary="block=$block label=$label kind=$kind direction=$direction status=started file=$handoff_abs"

if cap_out=$(rex capture -b "$block" --trim 2>&1); then
  if [[ -n "$cap_out" ]]; then
    printf '%s\n' "$cap_out" | tail -n 20
  fi
else
  printf 'failed to capture block output (inspect %s directly):\n%s\n' "$block" "$cap_out" >&2
  echo "$summary"
  exit 1
fi
echo "$summary"
