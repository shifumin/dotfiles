#!/usr/bin/env bash
# Start an interactive agent with an initial brief prompt in a new Rex pane (split) or tab.
#
# Usage: launch-rex.sh <brief-file> [--name <slug>] [--kind <codex|claude|agy>] [--model <model>] [--cwd <dir>] [--direction right|down|tab] [-- <agent-arg>...]
#   --name       block label slug (sanitized to [a-z][a-z0-9_-]{0,31}; default: brief filename stem)
#   --kind       agent CLI to launch: codex, claude, or agy (default: codex)
#   --model      model name passed via --model <model> to the agent CLI
#   --cwd        working directory for the new pane (default: $PWD)
#   --direction  right or down splits the calling pane; tab opens a new tab (window) in the same session
#                (default: right; focus stays in the calling pane)
#
# For --kind codex, prepends --approve-for-me unless custom approval/sandbox flags are passed after --.
# Rejects unsafe sandbox/permission bypass flags.
# Try inside the sandbox first; retry outside only on operation not permitted / Rex socket connection errors.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: launch-rex.sh <brief-file> [--name <slug>] [--kind <codex|claude|agy>] [--model <model>] [--cwd <dir>] [--direction right|down|tab] [-- <agent-arg>...]
EOF
  exit 2
}

trim_delims() {
  local s="$1"
  while [[ "$s" == [-_]* ]]; do s="${s#?}"; done
  while [[ "$s" == *[-_] ]]; do s="${s%?}"; done
  printf '%s' "$s"
}

sanitize_name() {
  local raw="$1" s
  s=$(printf '%s' "$raw" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr -cs 'a-z0-9_-' '-')
  s=$(trim_delims "$s")
  if [[ -z "$s" ]]; then
    s="delegate"
  elif [[ "$s" =~ ^[0-9] ]]; then
    s="d-$s"
  fi
  s="${s:0:32}"
  s=$(trim_delims "$s")
  [[ -n "$s" ]] || s="delegate"
  printf '%s' "$s"
}

brief_file=""
raw_name=""
kind="codex"
model=""
cwd="$PWD"
direction="right"
extra_args=()

while (($# > 0)); do
  case "$1" in
    --name)
      (($# >= 2)) || { echo "--name requires a value" >&2; usage; }
      raw_name="$2"
      shift 2
      ;;
    --kind)
      (($# >= 2)) || { echo "--kind requires a value" >&2; usage; }
      kind="$2"
      shift 2
      ;;
    --model)
      (($# >= 2)) || { echo "--model requires a value" >&2; usage; }
      [[ -n "$2" ]] || { echo "--model cannot be empty" >&2; exit 2; }
      model="$2"
      shift 2
      ;;
    --cwd)
      (($# >= 2)) || { echo "--cwd requires a value" >&2; usage; }
      cwd="$2"
      shift 2
      ;;
    --direction)
      (($# >= 2)) || { echo "--direction requires a value" >&2; usage; }
      direction="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,14p' "$0"
      exit 0
      ;;
    --)
      shift
      while (($# > 0)); do
        extra_args+=("$1")
        shift
      done
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage
      ;;
    *)
      [[ -z "$brief_file" ]] || { echo "Unexpected argument: $1" >&2; usage; }
      brief_file="$1"
      shift
      ;;
  esac
done

[[ -n "$brief_file" ]] || usage
case "$kind" in
  codex|claude|agy) ;;
  *)
    echo "Invalid --kind: $kind (expected codex, claude, or agy)" >&2
    exit 2
    ;;
esac
if [[ "$direction" != "right" && "$direction" != "down" && "$direction" != "tab" ]]; then
  echo "Invalid --direction: $direction (expected right, down, or tab)" >&2
  exit 2
fi

has_codex_approval_arg=0
idx=0
extra_len=${#extra_args[@]}
while ((idx < extra_len)); do
  arg="${extra_args[$idx]}"
  next_arg=""
  if ((idx + 1 < extra_len)); then
    next_arg="${extra_args[$((idx + 1))]}"
  fi
  case "$arg" in
    --dangerously-bypass-approvals-and-sandbox|--dangerously-bypass-hook-trust|--dangerously-skip-permissions|--allow-dangerously-skip-permissions|--sandbox=danger-full-access|-sdanger-full-access|--config=*danger-full-access*|-c*danger-full-access*|--permission-mode=bypassPermissions|-y|--yolo|--approval-mode=yolo)
      echo "Refusing unsafe sandbox/permission bypass flag: $arg" >&2
      exit 2
      ;;
    -s|--sandbox)
      if [[ "$next_arg" == "danger-full-access" ]]; then
        echo "Refusing unsafe sandbox mode: $arg $next_arg" >&2
        exit 2
      fi
      has_codex_approval_arg=1
      ;;
    -c|--config)
      if [[ "$next_arg" == *danger-full-access* ]]; then
        echo "Refusing unsafe config override: $arg $next_arg" >&2
        exit 2
      fi
      ;;
    --permission-mode)
      if [[ "$next_arg" == "bypassPermissions" ]]; then
        echo "Refusing unsafe permission mode: $arg $next_arg" >&2
        exit 2
      fi
      ;;
    --approval-mode)
      if [[ "$next_arg" == "yolo" ]]; then
        echo "Refusing unsafe approval mode: $arg $next_arg" >&2
        exit 2
      fi
      ;;
    --approve-for-me|--full-auto|-a|-aon-request|-anever|--ask-for-approval|--ask-for-approval=*|--sandbox=*|-sread-only|-sworkspace-write)
      has_codex_approval_arg=1
      ;;
  esac
  idx=$((idx + 1))
done

[[ -n "${REX_BLOCK:-}" ]] || { echo "Not running inside Rex (REX_BLOCK is empty)" >&2; exit 1; }
command -v rex >/dev/null 2>&1 || { echo "rex is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is required" >&2; exit 1; }

if [[ ! -f "$brief_file" || ! -s "$brief_file" ]]; then
  echo "Brief file missing or empty: $brief_file" >&2
  exit 1
fi
brief_dir=$(CDPATH='' cd -- "$(dirname -- "$brief_file")" >/dev/null && pwd)
brief_abs="${brief_dir%/}/$(basename -- "$brief_file")"

[[ -d "$cwd" ]] || { echo "cwd does not exist: $cwd" >&2; exit 1; }
cwd=$(CDPATH='' cd -- "$cwd" >/dev/null && pwd)

if [[ -z "$raw_name" ]]; then
  stem=$(basename "$brief_abs")
  stem="${stem%.md}"
  stem="${stem%.markdown}"
  stem="${stem%.txt}"
  raw_name="$stem"
fi
label=$(sanitize_name "$raw_name")

prompt_text="次のファイルの依頼を読んで、すべて実行してください: ${brief_abs}（最後に日本語で報告してください）"

agent_cmd=("$kind")
if [[ "$kind" == "codex" && "$has_codex_approval_arg" -eq 0 ]]; then
  agent_cmd+=("--approve-for-me")
fi
if [[ -n "$model" ]]; then
  agent_cmd+=("--model" "$model")
fi
if ((extra_len > 0)); then
  for a in "${extra_args[@]}"; do
    agent_cmd+=("$a")
  done
fi
case "$kind" in
  codex)
    agent_cmd+=("$prompt_text")
    ;;
  claude)
    # "--" keeps variadic options such as --add-dir from swallowing the prompt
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
# Window (tab) holding the new block, so the caller can close the tab when the work is done.
window=$(rex block inspect "$block" --json 2>/dev/null | jq -r '.block.window_id // empty' 2>/dev/null || true)
window="${window:-unknown}"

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
  echo "block=$block window=$window label=$label kind=$kind cwd=$cwd direction=$direction status=start_failed file=$brief_abs"
  exit 1
fi

summary="block=$block window=$window label=$label kind=$kind cwd=$cwd direction=$direction status=started file=$brief_abs"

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
