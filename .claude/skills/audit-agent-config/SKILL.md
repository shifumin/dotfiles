---
name: audit-agent-config
description: "git 管理下のエージェント設定・指示書（Skill / Rule / AGENTS.md / Output Style）を監査し、語彙汚染・冗長・重複・AI進化で自明化した記述・スクリプトのバグを除いて再設計する。単発改善・定期横断監査・全件棚卸し・スキル棚卸しに対応。対象外: memory（memory-inventory）、会話ログ分析（review-sessions）。"
---

# エージェント設定・指示書の監査と再設計

元の判断基準と安全策を保ったまま、継ぎ足し編集ではなくゼロベースで簡潔・一貫した構成へ組み直す。

## モードと対象

| モード | トリガー | 対象 |
|---|---|---|
| **単発リファクタ** | スキル名・ファイル・ディレクトリを指定 | 指定対象と付属ファイル（`references/`, `scripts/`, `tests/` 含む） |
| **定期横断監査** | 引数なし、「定期監査」「コンテキスト汚染チェック」「脱臭監査」 | グローバル設定（`~/.claude`, `~/.agents`）・Output Style・現ワークスペース（各ルートの前回監査以降の差分＋静的シグナル検出分） |
| **全件棚卸し** | 「全部見直したい」「1つずつ見ていきたい」など | リポジトリ全階層の `AGENTS.md`・`CLAUDE.md`・`GEMINI.md`・`.claude/{rules,agent_docs,output-styles}`（生成物含む） |
| **スキル棚卸し** | 「スキル棚卸し」「未使用スキル」「手動専用候補」 | `dotfiles` と対象リポジトリ（個人 vault 等）の全スキル |

- **編集境界**: 直接編集するのは個人管理の `dotfiles`・個人リポジトリ・`CLAUDE.local.md` のみ。チーム共有リポジトリの設定は診断と PR 用改善案の提示に留め、vendored / サードパーティスキルも直接編集しない
- **対象外**: auto memory（`~/.claude/projects/<project>/memory/`、git 管理外）は編集せず `memory-inventory` を案内する

## 調査で集める情報

編集前に次を確認する。

- **正本と付属ファイル**: symlink 先の実体パスを特定し、`references/`・`scripts/`・`tests/` まで読む
- **変更履歴**: 直近の `git log` で過去の不具合対応や追記の意図を把握する
- **周辺ルールと実在確認**: 関連スキル・`AGENTS.md`・`CLAUDE.md`・`.claude/rules/`・`MEMORY.md` を読み、重複・矛盾・記述規約（言語、公開リポ制約）を把握する。編集対象への参照元（見出し名・番号・パス）を `grep` で押さえて参照切れを防ぎ、本文中で参照するスキル・ツール・ファイルの実在を `~/.claude/skills`・`~/.agents/skills`・`settings.json` の `enabledPlugins`（`~/.claude/plugins/cache/`）・`which <cmd>` で確かめる（不在を理由に削るときは確認した場所を報告に添える）
- **実物と CLI 仕様**: 対象 CLI の `--help` や実データと突き合わせ、記述と実運用のズレを拾う

## 実行手順

同梱スクリプトはシェル関数ラップや環境変数の影響を避けるため `/usr/bin/env python3 -B -I` で呼ぶ（`<SKILL_DIR>` は `~/.claude/skills/audit-agent-config` または `~/.agents/skills/audit-agent-config` の実体パス）。

### 単発リファクタ手順

1. **調査**: 「調査で集める情報」を集めて正本と前提を把握する
2. **診断と確認**: 下の 4 観点で問題点を整理して報告し、設計判断が分かれる点（2〜3 点以内）だけ確認する（「お任せ」「全部直して」の指示があれば確認を省く）
3. **再設計**: 継ぎ足し編集せず、安全策と判断基準を守りながら全体を一貫した構成へ組み直す
4. **検証**: 「種別ごとの安全策と検証」を実施する
5. **報告**: 変更点と検証結果を報告する。コミット・push はユーザーの指示があってから行う（依頼時は対象ファイルのみ明示的に `git add` してコミットし、push は `push` スキルへ委譲する）

### 定期横断監査モード

1. **プリスキャン**（既定で非 git のサードパーティと vendored スキルは除外。含める場合は `--include-third-party`、全件表示は `--all`、他リポ追加は `--extra-root <dir>`）:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . [--extra-root <dir>]
   ```
   - `MEMORY_HINT:` が出たプロジェクトがあれば、報告に `memory-inventory` の実行推奨を添える
   - `CLEAN` なら異常なし（＋`MEMORY_HINT` があれば案内）を報告し、手順 4 で監査日時を記録して終了する
2. **精査と再設計**: 検出されたファイルを編集境界に従い「単発リファクタ手順」で診断・再設計・検証する（`CHANGED(scripts)` や `[skill-ref]` が出たスキルは `scripts/`・`references/` も点検する）
3. **Output Style への還元**: 新しい汚染パターンが繰り返し見つかった場合のみ `.claude/output-styles/*.md` への禁止ガード追記を提案する
4. **監査日時の記録**: プリスキャンと同じ `--workspace` / `--extra-root` を渡し、今回監査したルートの時刻マップだけ更新する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . [--extra-root <dir>] --mark-done
   ```

### 全件棚卸しモード

1. **一覧化**: 生成物も含めてリポジトリ全階層の対象を取得する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . --all --include-generated
   ```
2. **役割の整理**: 各ファイルの **区分**（プロジェクト / グローバル正本 / 生成物 / symlink 元）・**手編集の可否**・**生成元**（ビルドスクリプトと元ファイル）を表で示す
3. **優先順に改訂**: 常時注入されるファイルから 1 件ずつ「単発リファクタ手順」で診断・合意・再設計を進め、最後に残件数を報告する

### スキル棚卸しモード

1. **集計**: 全スキルの Scope（`own` / `vendored`）・`description` 文字数・ハーネス別起動回数（Claude Code / Codex / Antigravity の Manual・Auto）・他スキルや設定ファイル（`AGENTS.md`, `rules`, `hooks` 等）からの参照・最終更新日を取得する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/skill_inventory.py [--root <dir> ...]
   ```
2. **判定**: `own` スキルを対象に次の基準で分類し、変更候補を表で提案する（`vendored` は編集候補から外す）

| 判定 | 基準 |
|---|---|
| **削除** | 起動 0 回で被参照がなく（または代替スキルがあり）役割が重なる |
| **統合** | 入力が違うだけで目的が同じ |
| **`disable-model-invocation`** | 副作用が大きい、または常に手動で起動する |
| **短縮** | `description` が 240 字超、または複数行 |

3. **制約の明記**: 現端末に残っている各ハーネスのログ保持期間内のみの集計であり、他端末や外部ボット経由の起動は含まれない旨を報告に添える

## 診断の 4 観点

### 1. 語彙汚染・表現・陳腐化の掃除
常時注入される Rule・指示書・Output Style を最優先で確認する。
- **AI 進化で自明化した記述の削除**: 一般言語/シェル知識、自明なツール対応表、見れば分かるファイル一覧、フック自体が強制・エラー返却する仕様の二重説明を削り、AI が推論できない環境固有の罠・個人の好み・デフォルト判断を覆す方針に絞る
- **簡潔さと具体語**: 1 文 1 要件を基本に、前置き・反復・過剰強調（誇張副詞や強い禁止語）・行動を変えないメタ語りや日付ログを削り、文脈なしでは意味がぼやける抽象ラベルを具体語へ直す
- **文体と言語の統一**: 常体／敬体の混在や不自然な直訳調を整え、英語指定ファイル（`AGENTS.md`, `CLAUDE.md`, `.claude/rules/*.md` 等）は英語を保つ

### 2. 構造・スコープ・重複・参照の整理
- **常時注入スコープの適正化**: 全プロジェクトに常時注入されるファイル（`AGENTS.md` / `~/.claude/rules/` 等）に特定プロジェクト・単一場面専用の記述が混ざっていれば、プロジェクト設定・個別スキル・対象ファイル冒頭コメントへ移す。実質 1 行参照だけの薄いラッパーは直リンク化による廃止も検討する
- **重複と仕様コピーの排除**: ファイル内・ファイル間の同じルールの反復を削り（根拠が独立している場合は両方残す）、別スキルやフックの数値・コマンド仕様は再掲せず正本への参照へ置き換える
- **構成と `description`**: 細分化しすぎた見出しや使われなくなった分岐を表・箇条書きへ畳んで上から読める順に並べ、Skill の `description` は **単一行・240 字以内** に収める

### 3. 仕様の穴・スクリプトのバグと責務分離
主に Skill・Command・付属スクリプトが対象。
- **仕様の明確化と責務分離**: 出力形式・空/該当なし時の扱い・似た項目間の境界・分岐漏れ・複数出力先間の不一致を潰し、長大な `bash` ブロックは `scripts/` や `references/` へ切り出す（1〜2 回しか使わない処理の無理な抽象化や要件外オプションは足さない）
- **スクリプトとインライン bash の点検**:
  - `SKILL.md` / `.claude/commands/*.md` 本文（コードブロック内を含む）に、スラッシュコマンド展開で置換されて壊れる `$<digit>`（`$` に続く `0`〜`9`）が無いか（環境変数渡しや `awk` の `$(1)` を使う）
  - リトライ上限到達時の exit 0 素通り、`set -u` 下の未定義変数（`${TMPDIR:-/tmp}` 等）、固定一時ファイルや連打・同時実行での名前衝突（`mktemp` 化）、失敗時の識別子・直前出力の消失が無いか
  - macOS `/bin/bash`（3.2）や zsh 固有の罠（`noclobber` の `>|`、未クォートの `'@{u}'`、`rm`/`cp`/`mv` の `-i` エイリアス回避 `command rm -f` 等）を踏んでいないか

### 4. 環境・マルチエージェント整合性・Output Style
- **注入範囲の整合性**: `CLAUDE.md`・`CLAUDE.local.md`・`.claude/rules/*.md` は Claude Code 専用である一方、`AGENTS.md`・`SKILL.md`・`.claude/agent_docs/*.md`・`.claude/output-styles/*.md`（`.codex/build-agents.sh` で Codex・Antigravity にも展開される正本）はマルチエージェント共有であることを踏まえ、共有側に未スコープの固有ツール名（`AskUserQuestion`, `WebFetch`, `Read`/`Edit` ツール, `scratchpad` 等）や単一環境固定値を混ぜない（ハーネス別の分岐を書く場合は `Claude Code では ...` のように明示する）
- **Output Style 固有**: 簡潔さルールとの矛盾、象徴フレーズ発火条件の二重定義、作品固有セリフや他キャラ名の直書き、禁止ガードを欠いた許可ルールの過剰拡張が無いか

## 種別ごとの安全策と検証

- **共通**:
  - 既存の判断基準・エッジケース対策・安全策（削除禁止、再送禁止、確認必須など）を落とさない
  - 公開リポジトリでは実名・固有ホームパス・社内情報・機密を書かない（`~`・`$HOME`・プレースホルダを使う）
- **Rule / 指示書 / Output Style**:
  - 生成物があるリポジトリでは再生成とドリフト検証を行う（`dotfiles` の `AGENTS.md` / `.claude/output-styles/*.md` 更新時は `.codex/build-agents.sh` と `--check`）
- **Skill / スクリプト**:
  - `name` をディレクトリ名と一致させ、`description` に `: ` や `#` を含む場合はダブルクォートで囲む。変更後は厳格な YAML 検証を通す（`dotfiles` は `mise exec -- ./scripts/validate-skill-frontmatter.sh`、個人 vault は `mise exec -- ./.agents/sync-skills.sh --check`）
  - スキルの追加・改名・削除時はリンク同期と参照更新まで行う（`dotfiles` は `./setup.sh`、個人 vault は `.agents/sync-skills.sh` 実行とリポジトリ全体の旧名 `grep`）
  - 新設・変更したスクリプトには `chmod +x` を付け、構文チェック（`bash -n` / `/usr/bin/env python3 -B -I -c "import ast, pathlib; ..."`）と正常系・境界値・異常系のテストを行う
