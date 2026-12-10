#!/bin/bash
# AI ツールのキャッシュ・ランタイムデータを Time Machine の対象外にする（macOS 専用・冪等）
# - tmutil addexclusion（-p なし）は xattr による sticky な除外で、移動しても外れず sudo も不要
# - 親を除外すると子を戻せないため、会話履歴や手書き設定を含むディレクトリは「残す子以外」を個別に除外する
#   （後から増えた子は setup.sh の再実行で除外される）
# - tmutil はシンボリックリンクを辿りリンク先（dotfiles）を除外してしまうため、リンクは常にスキップする
set -euo pipefail
shopt -s nullglob dotglob

[[ "$(uname -s)" == "Darwin" ]] || exit 0

# tmutil addexclusion は 1 回の呼び出しが数秒かかるため、未除外のパスを集めて最後にまとめて渡す
pending=()

exclude() {
  local path="$1"
  [[ -e "$path" && ! -L "$path" ]] || return 0
  if [[ "$(tmutil isexcluded "$path")" == "[Excluded]"* ]]; then
    echo "OK:      $path"
  else
    pending+=("$path")
  fi
}

# dir 直下の子のうち、残すパターン（glob）に一致しないものを除外する
exclude_children_except() {
  local dir="$1"
  shift
  [[ -d "$dir" && ! -L "$dir" ]] || return 0
  local child pattern
  for child in "$dir"/*; do
    for pattern in "$@"; do
      # shellcheck disable=SC2053 # pattern を glob として照合する
      [[ "${child##*/}" == $pattern ]] && continue 2
    done
    exclude "$child"
  done
}

app_support="$HOME/Library/Application Support"

exclude "$HOME/Library/Caches"
exclude "$HOME/Library/pnpm"
exclude "$app_support/Codex"
exclude "$app_support/Antigravity"
exclude "$HOME/.grok"

# 会話履歴・手書き設定・ユーザー作成物を残し、キャッシュ・バイナリ・ログ・認証情報（再ログインで復元）を除外する
exclude_children_except "$HOME/.claude" \
  projects history.jsonl handoffs channels
exclude_children_except "$HOME/.codex" \
  sessions archived_sessions history.jsonl session_index.jsonl 'state_*.sqlite*' 'thread_history_*.sqlite*' \
  memories 'memories_*.sqlite*' attachments config.toml rules
exclude_children_except "$HOME/.cursor" \
  projects mcp.json cli-config.json argv.json
exclude_children_except "$HOME/.gemini" \
  antigravity antigravity-cli config settings.json projects.json
exclude_children_except "$app_support/Claude" \
  claude_desktop_config.json claude-code-sessions local-agent-mode-sessions
exclude_children_except "$app_support/Cursor" \
  User

if [[ ${#pending[@]} -gt 0 ]]; then
  printf 'EXCLUDE: %s\n' "${pending[@]}"
  # 走査後に消えた一時ファイル（*.sqlite-wal 等）は tmutil がエラーにするが、残りのパスは処理される
  tmutil addexclusion "${pending[@]}" || echo "WARN: some paths could not be excluded (see above)"
fi
