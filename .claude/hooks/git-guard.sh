#!/bin/bash
# PreToolUse(Bash) hook: enforce hard Git / GitHub safety rules from AGENTS.md.
#
# Blocks:
#   1. Bypassing Git hooks (`--no-verify`, or `-n` on `git commit`)
#   2. Blanket staging (`git add .`, `git add :/`, `git add -A` / `--all` without explicit paths)
#   3. Force / branch-deletion pushes (`git push --force*`, `-f`, `--delete`, `-d`, `--prune`, `+<ref>`, `:<ref>`),
#      including `git -C <dir> push ...` or `mise exec -- git push ...`
#   4. Merging PRs or deleting repos via `gh` (`gh pr merge`, `gh repo delete`, `gh api .../pulls/<n>/merge`)
#
# Exit 0 + JSON `permissionDecision: deny` blocks the call and returns the reason to Claude.

set -euo pipefail
set -f

input=$(cat)
case "$input" in
  *git*|*gh*) ;;
  *) exit 0 ;;
esac

cmd=$(printf '%s' "$input" | jq -r '.tool_input.command // empty')
[ -z "$cmd" ] && exit 0

deny() {
  local reason="$1"
  local reason_json
  reason_json=$(printf '%s' "$reason" | jq -Rs .)
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":%s}}\n' "$reason_json"
  exit 0
}

# Drop the body of a quoted heredoc that only feeds `cat` or a `while ... done` loop:
# it is text, not commands. Bodies stay checked when that line also has a pipe after
# the heredoc, a shell, or `eval`. Then preserve quoted blanket pathspecs, `+` / `:`
# refspecs, and REST `/pulls/<id>/merge` endpoints, replace all other quoted strings
# with `Q` so flags inside commit messages or grep patterns never false-positive, and
# split compound commands / subshells.
segments=$(printf '%s' "$cmd" \
  | perl -0pe '
      s{^(?![^\n]*(?:\beval\b|(?<![.\w-])(?:ba|z)?sh\b))
        ((?:[^\n]*[\s;&|(])?(?:cat|done)\b[^\n|;&()`]*<<-?\s*([\x27"])(\w+)\2[^\n|]*\n)
        .*?^\t*\3$}{$1}gmsx;
      s/\\\n/ /g;
      s/([\x27"])(\.\.?\/?|\*|[+:][^\x27"\s]*)\1/$2/g;
      s{[\x27"]([^\x27"\s]*/pulls/[^/\x27"\s]+/merge)[\x27"]}{$1}g;
      s/\x27[^\x27]*\x27/Q/g;
      s/"(?:[^"\\]|\\.)*"/Q/gs;
      s/(?:\|\||&&|[;|()`])/\n/g;
    ')

check_git() {
  local subcmd=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -C|-c|--git-dir|--work-tree|--namespace|--super-prefix|--config-env)
        shift
        [ $# -gt 0 ] && shift
        ;;
      --*=*|-p|--paginate|-P|--no-pager|--no-replace-objects|--bare|--no-optional-locks|--literal-pathspecs|--glob-pathspecs|--noglob-pathspecs|--icase-pathspecs)
        shift
        ;;
      -*)
        shift
        ;;
      *)
        subcmd="$1"
        shift
        break
        ;;
    esac
  done

  [ -n "$subcmd" ] || return 0

  case "$subcmd" in
    commit|push|merge|rebase|cherry-pick|am)
      local arg
      local skip_next=0
      for arg in "$@"; do
        if [ "$skip_next" -eq 1 ]; then
          skip_next=0
          continue
        fi
        [ "$arg" = "--" ] && break
        if [ "$arg" = "--no-verify" ]; then
          deny "Never bypass Git hooks (\`--no-verify\`); fix the underlying hook failure instead. See ~/.claude/CLAUDE.md §Git & Code."
        fi
        if [ "$subcmd" = "commit" ]; then
          case "$arg" in
            --*) ;;
            -*n*)
              deny "Never bypass Git hooks (\`git commit -n\` / \`--no-verify\`). See ~/.claude/CLAUDE.md §Git & Code."
              ;;
          esac
          case "$arg" in
            -m|--message|-F|--file|-c|--reedit-message|-C|--reuse-message|--author|--date|--cleanup|--trailer|--fixup|--squash|--pathspec-from-file)
              skip_next=1
              ;;
          esac
        fi
      done
      ;;
  esac

  case "$subcmd" in
    add)
      local after_dd=0
      local skip_next=0
      local add_all=0
      local has_path=0
      local arg
      for arg in "$@"; do
        if [ "$skip_next" -eq 1 ]; then
          skip_next=0
          continue
        fi
        if [ "$after_dd" -eq 0 ]; then
          if [ "$arg" = "--" ]; then
            after_dd=1
            continue
          fi
          case "$arg" in
            --chmod|--pathspec-from-file)
              skip_next=1
              continue
              ;;
            -A|--all|--no-ignore-removal)
              add_all=1
              continue
              ;;
            --*)
              continue
              ;;
            -*A*)
              add_all=1
              continue
              ;;
            -*)
              continue
              ;;
          esac
        fi
        case "$arg" in
          .|./|..|../|:|:/|"*")
            deny "Stage target paths explicitly instead of \`git add $arg\`. See ~/.claude/CLAUDE.md §Git & Code."
            ;;
          # Magic pathspecs such as `:!file` can still match the whole tree.
          :*) ;;
          *) has_path=1 ;;
        esac
      done
      if [ "$add_all" -eq 1 ] && [ "$has_path" -eq 0 ]; then
        deny "Stage target paths explicitly: \`git add -A\` / \`git add --all\` is allowed only with paths. See ~/.claude/CLAUDE.md §Git & Code."
      fi
      ;;

    push)
      local after_dd=0
      local skip_next=0
      local arg
      for arg in "$@"; do
        if [ "$skip_next" -eq 1 ]; then
          skip_next=0
          continue
        fi
        if [ "$after_dd" -eq 0 ]; then
          if [ "$arg" = "--" ]; then
            after_dd=1
            continue
          fi
          case "$arg" in
            --repo|--receive-pack|--exec|-o|--push-option)
              skip_next=1
              continue
              ;;
            --force|--force-*|--delete|--mirror|--prune)
              deny "Force or destructive \`git push\` (\`$arg\`) is blocked; present the exact push command for the user to run if approved."
              ;;
            --*)
              continue
              ;;
            -*[fd]*)
              deny "Force or branch-deleting \`git push\` (\`$arg\`) is blocked; present the exact push command for the user to run if approved."
              ;;
            -*)
              continue
              ;;
          esac
        fi
        case "$arg" in
          +*|:*)
            deny "Force or branch-deleting refspec (\`$arg\`) on \`git push\` is blocked; present the exact push command for the user to run if approved."
            ;;
        esac
      done
      ;;
  esac
}

check_gh() {
  local sub1="" sub2=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -R|--repo|--hostname)
        shift
        [ $# -gt 0 ] && shift
        ;;
      --*=*|-*)
        shift
        ;;
      *)
        sub1="$1"
        shift
        break
        ;;
    esac
  done

  [ -n "$sub1" ] || return 0

  case "$sub1" in
    pr|repo)
      while [ $# -gt 0 ]; do
        case "$1" in
          -R|--repo|--hostname)
            shift
            [ $# -gt 0 ] && shift
            ;;
          --*=*|-*)
            shift
            ;;
          *)
            sub2="$1"
            shift
            break
            ;;
        esac
      done
      if [ "$sub1" = "pr" ] && [ "$sub2" = "merge" ]; then
        deny "Merging pull requests (\`gh pr merge\`) is blocked; leave the merge to the user."
      fi
      if [ "$sub1" = "repo" ] && [ "$sub2" = "delete" ]; then
        deny "Deleting repositories (\`gh repo delete\`) is blocked."
      fi
      ;;
    api)
      local has_merge_path=0
      local is_write=0
      local prev=""
      local arg
      for arg in "$@"; do
        case "$arg" in
          */pulls/*/merge|pulls/*/merge)
            has_merge_path=1
            ;;
          PUT|POST|PATCH|DELETE)
            if [ "$prev" = "-X" ] || [ "$prev" = "--method" ]; then
              is_write=1
            fi
            ;;
          -XPUT|--method=PUT|-f*|-F*|--field*|--raw-field*|--input*)
            is_write=1
            ;;
        esac
        prev="$arg"
      done
      if [ "$has_merge_path" -eq 1 ] && [ "$is_write" -eq 1 ]; then
        deny "Merging pull requests via \`gh api .../pulls/<n>/merge\` is blocked; leave the merge to the user."
      fi
      ;;
  esac
}

while IFS= read -r seg; do
  # shellcheck disable=SC2086
  set -- $seg
  [ $# -eq 0 ] && continue

  while [ $# -gt 0 ]; do
    case "$1" in
      *=*)
        case "$1" in
          [A-Za-z_]*=*) shift ;;
          *) break ;;
        esac
        ;;
      command|builtin|noglob|time|nice|nohup|if|then|elif|else|while|until|do|'!'|'{')
        shift
        ;;
      env)
        shift
        while [ $# -gt 0 ]; do
          case "$1" in
            -u|-C|-S) shift; [ $# -gt 0 ] && shift ;;
            -*|[A-Za-z_]*=*) shift ;;
            *) break ;;
          esac
        done
        ;;
      timeout)
        shift
        while [ $# -gt 0 ]; do
          case "$1" in
            -k|-s|--kill-after|--signal) shift; [ $# -gt 0 ] && shift ;;
            -*) shift ;;
            [0-9]*) shift; break ;;
            *) break ;;
          esac
        done
        ;;
      mise)
        if [ "${2:-}" = "exec" ] || [ "${2:-}" = "x" ]; then
          shift 2
          while [ $# -gt 0 ]; do
            if [ "$1" = "--" ]; then
              shift
              break
            fi
            shift
          done
        else
          break
        fi
        ;;
      *)
        break
        ;;
    esac
  done

  [ $# -gt 0 ] || continue
  prog="$1"
  shift

  case "$prog" in
    git|*/git)
      check_git "$@"
      ;;
    gh|*/gh)
      check_gh "$@"
      ;;
  esac
done <<EOF
$segments
EOF

exit 0
