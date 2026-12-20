#!/bin/bash
set -euo pipefail

DOTFILES_DIR="$(cd "$(dirname "$0")" && pwd)"

# ── mise shims を PATH に追加（npx 等の検出のため） ──
# .zshrc.custom と同じパスを参照（新規シェルセッション前でも npx を見つけられる）
if [[ -d "$HOME/.local/share/mise/shims" ]]; then
  export PATH="$HOME/.local/share/mise/shims:$PATH"
fi

# ── ディレクトリ単位のシンボリックリンク ──
# 内容が全てdotfiles管理のディレクトリ
dir_links=(
  ".config/git/hooks"
  ".config/nvim"
  ".config/ghostty"
  ".config/sheldon"
  ".config/karabiner"
)

# ── ファイル単位のシンボリックリンク ──
file_links=(
  ".codex/AGENTS.md"
  ".config/git/ignore"
  ".config/herdr/config.toml"
  ".config/rex/init.lua"
  ".config/tinycast/settings.json"
  ".default-gems"
  ".default-npm-packages"
  ".gemrc"
  ".gitconfig"
  ".local/bin/cf-md"
  ".obsidian.vimrc"
  ".pryrc"
  ".rspec"
  ".tigrc"
  ".zprofile"
  ".zshrc"
  ".zshrc.alias"
  ".zshrc.custom"
  "Library/LaunchAgents/com.shifumin.herdr.plist"
)

# ── .claude/ 内の個別シンボリックリンク ──
# .claude/にはClaude Codeのランタイムデータ（cache, sessions等）があるため
# ディレクトリ丸ごとではなく管理対象のみ個別にリンクする
claude_links=(
  ".claude/settings.json"
  ".claude/statusline.py"
  ".claude/hooks"
  ".claude/rules"
  ".claude/output-styles"
)

link_path() {
  local source="${1%/}"
  local target="$2"

  if [[ ! -e "$source" ]]; then
    echo "SKIP (source not found): $source"
    return
  fi

  # 既に正しいシンボリックリンクならスキップ
  if [[ -L "$target" && "$(readlink "$target")" == "$source" ]]; then
    echo "OK:   $target"
    return
  fi

  # 既存の実ファイル/ディレクトリをバックアップ（既存 .bak はタイムスタンプで退避）
  if [[ -e "$target" && ! -L "$target" ]]; then
    local backup="$target.bak"
    if [[ -e "$backup" ]]; then
      backup="$target.bak.$(date +%Y%m%d-%H%M%S)"
    fi
    mv "$target" "$backup"
    echo "BACKUP: $target -> $backup"
  fi

  mkdir -p "$(dirname "$target")"
  ln -sfn "$source" "$target"
  echo "LINK: $target -> $source"
}

link_item() {
  local item="$1"
  link_path "$DOTFILES_DIR/$item" "$HOME/$item"
}

write_generated_file() {
  local target="$1"
  local content="$2"

  if [[ -f "$target" && ! -L "$target" ]] && [[ "$(cat "$target")" == "$content" ]]; then
    echo "OK:   $target"
    return
  fi

  mkdir -p "$(dirname "$target")"
  local tmp
  tmp="$(mktemp "${target}.XXXXXX")"
  printf '%s\n' "$content" >| "$tmp"
  chmod 644 "$tmp"
  command mv -f "$tmp" "$target"
  echo "GEN:  $target"
}

json_escape() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

render_antigravity_skills_json() {
  local paths=()
  if [[ -d "$DOTFILES_DIR/.gemini/skills" ]]; then
    paths+=("$DOTFILES_DIR/.gemini/skills")
  fi
  paths+=("$HOME/.agents/skills")

  printf '{\n  "entries": [\n'
  local i last=$((${#paths[@]} - 1))
  for i in "${!paths[@]}"; do
    local comma=","
    [[ "$i" -eq "$last" ]] && comma=""
    printf '    {\n      "path": "%s"\n    }%s\n' "$(json_escape "${paths[$i]}")" "$comma"
  done
  printf '  ]\n}'
}

# dotfiles 配下を指す壊れたシンボリックリンクだけ安全に削除する
prune_broken_links() {
  local dir="$1"
  [[ -d "$dir" ]] || return 0
  local entry target
  for entry in "$dir"/*; do
    [[ -L "$entry" && ! -e "$entry" ]] || continue
    target="$(readlink "$entry")"
    case "$target" in
      "$DOTFILES_DIR"/*)
        command rm -f "$entry"
        echo "PRUNE: $entry (broken link to $target)"
        ;;
    esac
  done
}

echo "=== dotfiles setup ==="

# ── エージェント用グローバル指示書の生成 ──
# 共有の .agents/AGENTS.md と persona 正本 (.claude/output-styles/emma.md) から
# .codex/AGENTS.md と .gemini/config/GEMINI.md を生成してからリンクする（冪等）
"$DOTFILES_DIR/.codex/build-agents.sh"

for item in "${dir_links[@]}" "${file_links[@]}" "${claude_links[@]}"; do
  link_item "$item"
done
link_path "$DOTFILES_DIR/.agents/AGENTS.md" "$HOME/.claude/CLAUDE.md"

# ── .claude/skills/ の自作スキル個別リンク ──
# skills/を丸ごとリンクすると gh skill install が置くサードパーティ実体と共存できないため
# 自作スキル（実ディレクトリ）のみ個別にリンクする
# Codex 等 universal (.agents/skills) 経由でスキルを読むツールにも見えるよう、
# .claude/skills と .agents/skills の両方にリンクする
mkdir -p "$HOME/.claude/skills"
mkdir -p "$HOME/.agents/skills"
for skill_dir in "$DOTFILES_DIR/.claude/skills"/*/; do
  skill_name="$(basename "$skill_dir")"
  # シンボリックリンク（サードパーティスキル）はスキップ
  if [[ -L "${skill_dir%/}" ]]; then
    echo "SKIP (third-party skill): $skill_name"
    continue
  fi
  link_path "$skill_dir" "$HOME/.claude/skills/$skill_name"
  link_path "$skill_dir" "$HOME/.agents/skills/$skill_name"
done

# ── Antigravity 向け設定 ──
# グローバル設定ルート ~/.gemini/config/ はランタイムファイル（config.json, projects/ 等）と
# 同居するため、管理対象のみ個別にリンク・生成する
# - skills.json は Antigravity の customization.go が "~/" を展開できず絶対パスを要求するため、
#   リポジトリに実パスをコミットせず setup.sh で生成する（Gemini 専用スキルも entries 経由で読む）
link_path "$DOTFILES_DIR/.agents/AGENTS.md" "$HOME/.gemini/config/AGENTS.md"
link_path "$DOTFILES_DIR/.gemini/config/GEMINI.md" "$HOME/.gemini/config/GEMINI.md"
write_generated_file "$HOME/.gemini/config/skills.json" "$(render_antigravity_skills_json)"

# ── 自作スキルの YAML フロントマター検証 ──
# YAML として不正なフロントマター（クォートなしの ": " 等）や name 欠落があると
# エージェントがスキルを一覧から静かに落とすことがあるため事前検証する
if command -v ruby &>/dev/null; then
  "$DOTFILES_DIR/scripts/validate-skill-frontmatter.sh" \
    "$DOTFILES_DIR/.claude/skills" "$DOTFILES_DIR/.gemini/skills"
fi

# ── サードパーティスキルのインストール ──
# .claude/skills.txt に定義されたスキルを gh skill install でインストール
# claude-code（~/.claude/skills）と universal（~/.agents/skills）の両方に実体を配置し、
# 更新は gh skill update が両配置をまとめて扱う
# スキップ条件（冪等）:
#   - ピン無しエントリ: 両配置先に SKILL.md が存在すればスキップ
#   - ピン付きエントリ(@タグ/SHA): 加えて導入済み ref がピンと一致すればスキップ
# 存在だけで判定すると skills.txt のピンを更新しても再インストールされず、
# 手元が古いまま取り残されるため、ピン付きは ref まで突き合わせる
skills_file="$DOTFILES_DIR/.claude/skills.txt"
if [[ -f "$skills_file" ]]; then
  if command -v gh &>/dev/null && gh skill --help &>/dev/null; then
    # 導入済みスキルの ref を一度だけ取得（"<install path>\t<version>" の行）
    # 取得できなかった場合、ピン付きは ref 不一致とみなして再インストールされる
    # （毎回 INSTALL 行が出るので気付ける。黙って古いまま残るより安全）
    installed_refs="$(gh skill list --scope user --json path,version --jq '.[] | "\(.path)\t\(.version)"' 2>/dev/null)"

    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line%%#*}"
      line="$(echo "$line" | xargs)"
      [[ -z "$line" ]] && continue

      read -r source_repo skill_ref target_scope _ <<< "$line"
      # skill_ref は名前 / リポジトリ内パス(…/SKILL.md) / @タグ・SHA付き のいずれにも対応
      skill_base="${skill_ref%@*}"
      skill_base="${skill_base%/SKILL.md}"
      skill_name="$(basename "$skill_base")"

      want_ref=""
      [[ "$skill_ref" == *@* ]] && want_ref="${skill_ref##*@}"

      if [[ "$target_scope" == "universal" ]]; then
        install_agents=("universal")
        install_paths=("$HOME/.agents/skills/$skill_name")
      else
        install_agents=("claude-code" "universal")
        install_paths=("$HOME/.claude/skills/$skill_name" "$HOME/.agents/skills/$skill_name")
      fi

      install_reason=""
      for install_path in "${install_paths[@]}"; do
        if [[ ! -e "$install_path/SKILL.md" ]]; then
          install_reason="not installed"
          break
        fi
      done
      if [[ -z "$install_reason" && -n "$want_ref" ]]; then
        for install_path in "${install_paths[@]}"; do
          have_ref="$(printf '%s\n' "$installed_refs" | awk -F'\t' -v p="$install_path" '$1 == p { print $2; exit }')"
          if [[ "$have_ref" != "$want_ref" ]]; then
            install_reason="ref ${have_ref:-unknown} -> $want_ref"
            break
          fi
        done
      fi

      if [[ -z "$install_reason" ]]; then
        echo "SKIP (already installed): $skill_name"
      else
        echo "INSTALL: $skill_name from $source_repo ($install_reason)"
        for agent in "${install_agents[@]}"; do
          gh skill install "$source_repo" "$skill_ref" --agent "$agent" --scope user --force
        done
      fi
    done < "$skills_file"
  else
    echo "WARN: gh skill not available (requires GitHub CLI >= 2.90.0), skipping third-party skill installation"
  fi
fi

# ── herdr スキルをインストール済みバイナリ同梱版に同期 ──
# herdr 更新後に setup.sh を流せば SKILL.md が追従する（差分が出たら commit する）
"$DOTFILES_DIR/.claude/sync-herdr-skill.sh" || echo "WARN: herdr skill sync failed"

# ── playwright-cli 公式スキルをインストール済み CLI 同梱版に同期 ──
# リポジトリには vendoring せず、ローカル @playwright/cli が同梱する公式スキルを直接配置する
sync_playwright_cli_skill() {
  if ! command -v playwright-cli &>/dev/null; then
    echo "SKIP (playwright-cli not installed): playwright-cli skill sync"
    return 0
  fi
  local pw_entry pw_agent pw_dir
  for pw_entry in "claude:$HOME/.claude/skills/playwright-cli" "agents:$HOME/.agents/skills/playwright-cli"; do
    pw_agent="${pw_entry%%:*}"
    pw_dir="${pw_entry#*:}"
    command rm -rf "$pw_dir"
    NO_UPDATE_NOTIFIER=1 playwright-cli install --skills="$pw_agent" --global
  done
}
sync_playwright_cli_skill || echo "WARN: playwright-cli skill sync failed"

# ── Cursor エディタのシンボリックリンク ──
# Cursor設定は ~/Library/Application Support/ にあるため
# 標準のlink_itemパターンに合わないので個別にリンク
cursor_source="$DOTFILES_DIR/Cursor"
cursor_target="$HOME/Library/Application Support/Cursor/User"
if [[ -d "$cursor_source" ]]; then
  mkdir -p "$cursor_target"
  for f in "$cursor_source"/*; do
    link_path "$f" "$cursor_target/$(basename "$f")"
  done
fi

# ── AI ツールのキャッシュ類を Time Machine の対象外にする（macOS のみ・冪等） ──
"$DOTFILES_DIR/scripts/exclude-from-time-machine.sh" || echo "WARN: Time Machine exclusion failed"

# ── 削除・移行済みリンクの自動掃除 ──
# 旧 ~/.gitignore symlink（.config/git/ignore へ分離済み）
if [[ -L "$HOME/.gitignore" && "$(readlink "$HOME/.gitignore")" == "$DOTFILES_DIR/.gitignore" ]]; then
  command rm -f "$HOME/.gitignore"
  echo "PRUNE: $HOME/.gitignore (migrated to ~/.config/git/ignore)"
fi
for prune_dir in \
  "$HOME/.claude" \
  "$HOME/.claude/skills" \
  "$HOME/.agents/skills"; do
  prune_broken_links "$prune_dir"
done

# ── 権限設定 ──
karabiner_json="$DOTFILES_DIR/.config/karabiner/karabiner.json"
if [[ -f "$karabiner_json" ]]; then
  chmod 600 "$karabiner_json"
fi
echo ""
echo "=== done ==="
