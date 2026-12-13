#!/usr/bin/env bash
# Split the calling Herdr pane, start an interactive agent, and submit a brief file path.
#
# Usage: launch-herdr.sh <brief-file> [--name <slug>] [--kind <kind>] [--cwd <dir>] [--direction right|down] [-- <agent-arg>...]
#   --name       agent name slug (sanitized to [a-z][a-z0-9_-]{0,31}; default: brief filename stem)
#   --kind       Herdr agent kind (default: codex)
#   --cwd        working directory for the new pane (default: $PWD)
#   --direction  split direction; default picks right for a wide pane (width >= 2 * height), down otherwise
#
# For --kind codex, prepends --approve-for-me unless custom approval/sandbox flags are passed after --.
# Rejects unsafe sandbox/permission bypass flags.
# Runs inside the sandbox when the Herdr socket is allowed; retry outside only on PermissionDenied / Operation not permitted.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: launch-herdr.sh <brief-file> [--name <slug>] [--kind <kind>] [--cwd <dir>] [--direction right|down] [-- <agent-arg>...]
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

read_pane_tail() {
  local agent_name="$1" pane_id="$2" out=""
  if out=$(herdr agent read "$agent_name" --source visible --lines 25 2>/dev/null); then
    printf '%s\n' "$out" | tail -25
  elif out=$(herdr pane read "$pane_id" --source visible --lines 25 2>/dev/null); then
    printf '%s\n' "$out" | tail -25
  fi
}

brief_file=""
raw_name=""
kind="codex"
cwd="$PWD"
direction=""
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
      sed -n '2,12p' "$0"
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
[[ "$kind" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "Invalid --kind: $kind" >&2; exit 2; }
if [[ -n "$direction" && "$direction" != "right" && "$direction" != "down" ]]; then
  echo "Invalid --direction: $direction (expected right or down)" >&2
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

[[ "${HERDR_ENV:-}" == "1" ]] || { echo "Not running inside Herdr (HERDR_ENV!=1)" >&2; exit 1; }
command -v herdr >/dev/null 2>&1 || { echo "herdr is required" >&2; exit 1; }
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
base_name=$(sanitize_name "$raw_name")
name="$base_name"

agent_args=()
if [[ "$kind" == "codex" && "$has_codex_approval_arg" -eq 0 ]]; then
  agent_args+=("--approve-for-me")
fi
if ((extra_len > 0)); then
  for a in "${extra_args[@]}"; do
    agent_args+=("$a")
  done
fi

if [[ -z "$direction" ]]; then
  if [[ -n "${HERDR_PANE_ID:-}" ]]; then
    layout_out=$(herdr pane layout --pane "$HERDR_PANE_ID" 2>&1) || {
      printf 'herdr pane layout failed:\n%s\n' "$layout_out" >&2
      exit 1
    }
    # Terminal cells are about twice as tall as wide, so compare width against 2x height.
    direction=$(printf '%s\n' "$layout_out" | jq -r --arg p "$HERDR_PANE_ID" '
      (.result.layout.panes // [])[] | select(.pane_id == $p) | .rect
      | if .width >= 2 * .height then "right" else "down" end' | head -n1)
  else
    layout_out=$(herdr pane layout --current 2>&1) || {
      printf 'herdr pane layout failed:\n%s\n' "$layout_out" >&2
      exit 1
    }
    direction=$(printf '%s\n' "$layout_out" | jq -r '
      ((.result.layout.panes // []) | (map(select(.focused == true)) + .)[0]) | .rect // empty
      | if .width >= 2 * .height then "right" else "down" end' | head -n1)
  fi
  if [[ "$direction" != "right" && "$direction" != "down" ]]; then
    echo "Could not determine split direction; pass --direction right|down" >&2
    exit 1
  fi
fi

split_out=$(herdr pane split --current --direction "$direction" --cwd "$cwd" --no-focus 2>&1) || {
  printf 'herdr pane split failed:\n%s\n' "$split_out" >&2
  exit 1
}
pane=$(printf '%s\n' "$split_out" | jq -r '.result.pane.pane_id // empty')
if [[ -z "$pane" ]]; then
  printf 'Failed to parse pane_id from herdr pane split:\n%s\n' "$split_out" >&2
  exit 1
fi

# Retry while the newly split pane's shell is still initializing; deduplicate on agent_name_taken.
started=0
start_err=""
renamed=0
for _ in 1 2 3 4 5 6 7 8 9 10 11; do
  start_cmd=(herdr agent start "$name" --kind "$kind" --pane "$pane" --timeout 60000)
  if ((${#agent_args[@]} > 0)); then
    start_cmd+=(-- "${agent_args[@]}")
  fi
  if start_err=$("${start_cmd[@]}" 2>&1); then
    started=1
    break
  fi
  if (( ! renamed )) && printf '%s\n' "$start_err" | grep -q 'agent_name_taken'; then
    suffix="$(date +%H%M%S)-$$"
    max_base=$((32 - 1 - ${#suffix}))
    ((max_base >= 1)) || max_base=1
    prefix=$(trim_delims "${base_name:0:$max_base}")
    [[ -n "$prefix" ]] || prefix="d"
    name=$(trim_delims "${prefix}-${suffix}")
    name=$(trim_delims "${name:0:32}")
    [[ -n "$name" ]] || name="delegate"
    renamed=1
    continue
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
  echo "pane=$pane agent=$name kind=$kind cwd=$cwd direction=$direction status=start_failed file=$brief_abs"
  exit 1
fi

prompt_text="次のファイルの依頼を読んで、すべて実行してください: ${brief_abs}（最後に日本語で報告してください）"
prompt_exit=0
prompt_out=$(herdr agent prompt "$name" "$prompt_text" --wait --until working --until blocked --timeout 15000 2>&1) || prompt_exit=$?

status=""
if (( prompt_exit == 0 )); then
  status=$(printf '%s\n' "$prompt_out" | jq -r '.result.agent.agent_status // .result.agent_status // empty' 2>/dev/null || true)
fi
if [[ -z "$status" ]]; then
  if get_out=$(herdr agent get "$name" 2>/dev/null); then
    status=$(printf '%s\n' "$get_out" | jq -r '.result.agent.agent_status // .result.agent_status // empty' 2>/dev/null || true)
  fi
fi

summary="pane=$pane agent=$name kind=$kind cwd=$cwd direction=$direction status=${status:-unknown} file=$brief_abs"

if (( prompt_exit != 0 )); then
  printf 'herdr agent prompt exited with %d (do not resend without checking output below):\n%s\n' "$prompt_exit" "$prompt_out" >&2
  read_pane_tail "$name" "$pane"
  echo "$summary"
  exit "$prompt_exit"
fi

if [[ "$status" == "blocked" ]]; then
  printf 'Agent %s is blocked waiting for approval or input:\n' "$name" >&2
  read_pane_tail "$name" "$pane"
  echo "$summary"
  exit 1
fi

echo "$summary"
