#!/usr/bin/env bash
# Sourced by <host>/open.sh: argument parsing and the differences between agent CLIs.
#
# parse_open_args sets: purpose (brief|handoff|resume) source_file session_id
#   kind model cwd direction session focus name extra_args has_approval_arg
# prepare_open sets: prompt_text label summary_source, and makes cwd absolute
# build_agent_args sets: agent_args (everything but the prompt)
# append_prompt_arg adds prompt_text to agent_args the way each CLI expects it

die() {
  printf '%s\n' "$1" >&2
  exit "${2:-1}"
}

open_usage() {
  printf '%s\n' 'Usage: open.sh brief <file> [options] [-- <agent-arg>...]
       open.sh handoff <file> [options] [-- <agent-arg>...]
       open.sh resume <claude|codex|agy> <session-id> [options] [-- <agent-arg>...]

  brief    ask a new agent to do what <file> says, with its contents in the prompt (default kind: codex)
  handoff  pass the contents of <file> as the first prompt (default kind: same as the caller)
  resume   reopen a past session

Options:
  --kind <kind>            agent CLI to start (brief and handoff only)
  --model <model>          passed to the agent CLI as --model
  --cwd <dir>              working directory (default: $PWD)
  --direction <direction>  where to open it (default: right)
  --session <name>         open a tab in this session, creating it if missing (hosts with named sessions only)
  --name <slug>            label (default: derived from the file name, time, or session ID)
  --no-focus               keep focus in the caller (default for brief and handoff)'
}

trim_delims() {
  local s="$1"
  while [[ "$s" == [-_]* ]]; do s="${s#?}"; done
  while [[ "$s" == *[-_] ]]; do s="${s%?}"; done
  printf '%s' "$s"
}

# Reduce to [a-z][a-z0-9_-]{0,31}.
sanitize_name() {
  local s
  s=$(printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr -cs 'a-z0-9_-' '-')
  s=$(trim_delims "$s")
  [[ ! "$s" =~ ^[0-9] ]] || s="d-$s"
  s=$(trim_delims "${s:0:32}")
  printf '%s' "${s:-delegate}"
}

# Refuse flags that bypass approvals or the sandbox; note whether approvals are set explicitly.
check_extra_args() {
  local arg pair prev=""
  has_approval_arg=0
  for arg in ${extra_args[@]+"${extra_args[@]}"}; do
    pair="$prev $arg"
    case "$arg" in
      --dangerously-bypass-approvals-and-sandbox|--dangerously-bypass-hook-trust|--dangerously-skip-permissions|--allow-dangerously-skip-permissions|--sandbox=danger-full-access|-sdanger-full-access|--config=*danger-full-access*|-c*danger-full-access*|--permission-mode=bypassPermissions|-y|--yolo|--approval-mode=yolo)
        die "Refusing unsafe sandbox/permission bypass flag: $arg" 2
        ;;
      -s|--sandbox|--sandbox=*|-sread-only|-sworkspace-write|--approve-for-me|--full-auto|-a|-aon-request|-anever|--ask-for-approval|--ask-for-approval=*)
        has_approval_arg=1
        ;;
    esac
    case "$pair" in
      "-s danger-full-access"|"--sandbox danger-full-access"|"-c "*danger-full-access*|"--config "*danger-full-access*|"--permission-mode bypassPermissions"|"--approval-mode yolo")
        die "Refusing unsafe sandbox/permission bypass flag: $pair" 2
        ;;
    esac
    prev="$arg"
  done
}

parse_open_args() {
  purpose="" source_file="" session_id="" kind="" model="" cwd="$PWD"
  direction="" session="" name="" focus=0
  extra_args=()
  local positional=()

  while (($# > 0)); do
    case "$1" in
      --kind|--model|--cwd|--direction|--session|--name)
        (($# >= 2)) && [[ -n "$2" ]] || die "$1 requires a value" 2
        printf -v "${1#--}" '%s' "$2"
        shift 2
        ;;
      --no-focus) focus=no; shift ;;
      -h|--help) open_usage; exit 0 ;;
      --) shift; extra_args=("$@"); break ;;
      -*) die "Unknown option: $1" 2 ;;
      *) positional+=("$1"); shift ;;
    esac
  done

  purpose="${positional[0]:-}"
  case "$purpose:${#positional[@]}" in
    brief:2|handoff:2)
      source_file="${positional[1]}"
      focus=0
      [[ "$purpose" != "brief" || -n "$kind" ]] || kind="codex"
      ;;
    resume:3)
      [[ -z "$kind" ]] || die "--kind cannot be used with resume" 2
      kind="${positional[1]}"
      session_id="${positional[2]}"
      [[ "$kind" == "claude" || "$kind" == "codex" || "$kind" == "agy" ]] || die "Cannot resume: $kind (expected claude, codex, or agy)" 2
      [[ "$session_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "Invalid session ID: $session_id" 2
      [[ "$focus" == "no" ]] && focus=0 || focus=1
      ;;
    *) open_usage >&2; exit 2 ;;
  esac
  check_extra_args
}

prepare_open() {
  local dir stem
  [[ -d "$cwd" ]] || die "cwd does not exist: $cwd"
  cwd=$(CDPATH='' cd -- "$cwd" >/dev/null && pwd)
  prompt_text=""

  if [[ "$purpose" == "resume" ]]; then
    stem="${session_id//[^A-Za-z0-9]/}"
    label=$(sanitize_name "${name:-resume-${stem:0:8}}")
    summary_source="id=$session_id"
    return
  fi

  [[ -f "$source_file" ]] && grep -q '[^[:space:]]' "$source_file" || die "File missing or empty: $source_file"
  dir=$(CDPATH='' cd -- "$(dirname -- "$source_file")" >/dev/null && pwd)
  source_file="${dir%/}/$(basename -- "$source_file")"
  summary_source="file=$source_file"
  if [[ "$purpose" == "handoff" ]]; then
    prompt_text=$(<"$source_file")
    label=$(sanitize_name "${name:-handoff-$(date +%m%d-%H%M%S)}")
  else
    # Pass the contents, not only the path, so that the user can read the brief in the new session.
    prompt_text="次の依頼をすべて実行してください（最後に日本語で報告してください）。依頼文のファイル: ${source_file}

$(<"$source_file")"
    stem=$(basename -- "$source_file")
    label=$(sanitize_name "${name:-${stem%.*}}")
  fi
}

build_agent_args() {
  agent_args=()
  case "$purpose:$kind" in
    resume:claude|resume:agy) agent_args+=(--resume "$session_id") ;;
    resume:codex) agent_args+=(resume "$session_id") ;;
    *:codex) ((has_approval_arg)) || agent_args+=(--approve-for-me) ;;
  esac
  [[ -z "$model" ]] || agent_args+=(--model "$model")
  agent_args+=(${extra_args[@]+"${extra_args[@]}"})
}

append_prompt_arg() {
  [[ -n "$prompt_text" ]] || return 0
  case "$kind" in
    # "--" keeps variadic options such as --add-dir from swallowing the prompt
    claude) agent_args+=(-- "$prompt_text") ;;
    agy) agent_args+=(-i "$prompt_text") ;;
    *) agent_args+=("$prompt_text") ;;
  esac
}
