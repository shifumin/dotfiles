---
name: audit-agent-config
description: "git 管理下のエージェント設定・指示書（Skill / Rule / AGENTS.md / Output Style）を監査し、モデル既知の知識や汎用観点の列挙・語彙汚染・冗長・重複・スクリプトのバグを除いて発火条件と固有の手続きへ再設計する。単発改善・定期監査・全件/スキル棚卸し・知識重複のスリム化に対応。対象外: memory（memory-inventory）、会話ログ分析（review-sessions）。"
---

# エージェント設定・指示書の監査と再設計

固有の判断基準と安全策を保ったまま、モデルが既に持つ知識を削ぎ落とし、継ぎ足し編集ではなくゼロベースで一貫した構成へ組み直す。

## モードと対象

| モード | トリガー | 対象 |
|---|---|---|
| **単発リファクタ** | スキル名・ファイル・ディレクトリを指定 | 指定対象と付属ファイル（`references/`, `scripts/`, `tests/` 含む） |
| **定期横断監査** | 引数なし、「定期監査」「コンテキスト汚染チェック」「脱臭監査」 | グローバル設定（`~/.claude`, `~/.agents`, `~/.codex`, `~/.gemini`）・Output Style・現ワークスペース（前回監査以降の差分＋静的シグナル検出分） |
| **全件棚卸し** | 「全部見直したい」「1つずつ見ていきたい」など | リポジトリ全階層の `AGENTS.md`・`CLAUDE.md`・`GEMINI.md`・`REVIEW.md`・`.claude/{rules,agent_docs,output-styles}`（生成物含む。スキルも含む依頼では続けて「スキル棚卸し」を行う） |
| **スキル棚卸し** | 「スキル棚卸し」「未使用スキル」「手動専用候補」「知識と重複するスキルの最適化」「スキルのスリム化」 | `dotfiles` と対象リポジトリ（個人 vault 等）の全スキル |

- **編集境界**: 直接編集するのは個人管理の `dotfiles`・個人リポジトリ・`CLAUDE.local.md` のみ。チーム共有リポジトリの設定は診断と PR 用改善案の提示に留め、vendored / サードパーティスキルも直接編集しない
- **対象外**: auto memory（`~/.claude/projects/<project>/memory/`、git 管理外）は編集せず `memory-inventory` を案内する
- **モデル更新時**: 公式の `prompt-audit`（Claude Code では `/doctor prompt-audit` か `claude-api` スキル）の観点も確認する。古い指示に当てはまっても、ユーザーの好み・環境固有の要件・安全策は残す

## 調査で集める情報

- **正本と変更履歴**: symlink 先の実体パスと付属ファイル（`references/`, `scripts/`, `tests/`）を読み、直近の `git log` で過去の修正意図を把握する
- **周辺ルールと実在確認**: 関連スキル・`AGENTS.md`・`CLAUDE.md`・`.claude/rules/`・`MEMORY.md` との重複・矛盾と、編集対象への参照元（`grep`）を確認する。本文中の参照スキル・ツール・ファイルの実在を `~/.claude/skills`・`~/.agents/skills`・`settings.json` の `enabledPlugins`（`~/.claude/plugins/cache/`）・`which <cmd>` で確かめ、不在を理由に削るときは確認した場所を報告に添える
- **実物と CLI 仕様**: 対象 CLI の `--help` や実データ出力と突き合わせ、記述と実運用のズレを拾う

## 実行手順

- **スクリプト実行**: 同梱スクリプトは `/usr/bin/env python3 -B -I` で呼ぶ（`<SKILL_DIR>` は `~/.claude/skills/audit-agent-config` または `~/.agents/skills/audit-agent-config` の実体パス）
- **実行履歴の記録**: 個人 vault（現ワークスペースまたは `dotfiles` と同一親配下の `my-vault`）に `001_note/audit-agent-config実行履歴.md` がある環境では、各モード完了時（`CLEAN` や提案のみを含む）に `## 履歴` 先頭へ `- [[YYYY-MM-DD]]`（同日ブロックがあればその先頭）で「モード: 対象」と主な変更・判定・見送り事項を 2 スペースインデントで追記し、`set_updated_at.py`（無ければフロントマター手編集）で `updated_at` を更新する

### 単発リファクタ手順

1. **調査**: 「調査で集める情報」を集めて正本と前提を把握する
2. **診断と確認**: 下の 4 観点で問題点を報告し、設計判断が分かれる点（2〜3 点以内）だけ確認する（「お任せ」「全部直して」の指示があれば省く）
3. **再設計と検証**: 全体を組み直し、「種別ごとの安全策と検証」を実施する
4. **報告**: 変更点と検証結果を報告する。コミット・push は、作業先の指示書に決まりがあればそれに従い、なければユーザーの指示があってから行う（対象ファイルのみ明示的に `git add` し、push 後に `HEAD` と `@{u}` の一致を確認する）

### 定期横断監査モード

1. **プリスキャン**（既定で非 git サードパーティと vendored スキルは除外。含める場合は `--include-third-party`）:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . [--extra-root <dir>]
   ```
   - `MEMORY_HINT:` が出たプロジェクトは `memory-inventory` の実行推奨を報告に添える
   - `SETTINGS_HINT:` が出た設定ファイル（`.claude/settings*.json`）は、Auto mode の分類器をバイパスする広い `permissions.allow` や `settings.local.json` に蓄積した旧許可ルールの整理を編集境界に従って提案・実施する
   - `CLEAN` なら異常なしを報告し、手順 4 で監査日時を記録して終了する
2. **精査と再設計**: 検出ファイルを編集境界に従い「単発リファクタ手順」で診断・再設計・検証する（`CHANGED(scripts)` や `[skill-ref]` が出たスキルは `scripts/`・`references/` も点検する）
3. **Output Style への還元**: 新しい汚染パターンが繰り返し見つかった場合のみ `.claude/output-styles/*.md` への禁止ガード追記を提案する
4. **監査日時の記録**: 手順 1 と同じ `--workspace` / `--extra-root` を渡して対象ルートの時刻マップを更新する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . [--extra-root <dir>] --mark-done
   ```

### 全件棚卸しモード

1. **一覧化**: 生成物も含めて全階層の対象を取得する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/scan_agent_config.py --workspace . --all --include-generated
   ```
2. **役割の整理**: 各ファイルの **区分**（プロジェクト / グローバル正本 / 生成物 / symlink 元）・**手編集の可否**・**生成元**（ビルドスクリプトと元ファイル）を表で示す
3. **優先順に改訂**: 常時注入ファイルから 1 件ずつ「単発リファクタ手順」で改訂を進め、残件数を報告する（スキルも含む依頼では続けて「スキル棚卸しモード」を行う）

### スキル棚卸しモード

1. **集計**: Scope（`own` / `vendored`）・`description` 文字数・Markdown 行数（`Lines`: `SKILL.md`＋`references/*.md`）・ハーネス別起動回数（Claude Code / Codex / Antigravity の Manual・Auto）・他スキルや設定（`AGENTS.md`, `rules`, `hooks` 等）からの被参照・最終更新日を取得する:
   ```bash
   /usr/bin/env python3 -B -I <SKILL_DIR>/scripts/skill_inventory.py [--root <dir> ...]
   ```
2. **判定**: `own` スキルを次の基準で分類し、変更候補を表で提案する（`vendored` は編集対象外。「本文スリム化」は行数だけで決めず、起動回数や行数が多いスキルの `SKILL.md` / `references/` を実際に読んで知識重複の有無を確かめる）

| 判定 | 基準 |
|---|---|
| **削除** | 起動 0 回で被参照がなく（または代替スキルがあり）役割が重なる |
| **統合** | 入力が違うだけで目的が同じ |
| **`disable-model-invocation`** | 副作用が大きい、または常に手動で起動する |
| **`description` 短縮** | `description` が 240 字超、または複数行 |
| **本文スリム化** | モデル既知の専門知や汎用観点の列挙で肥大化しており、「発火＋手続き＋固有基準」へ絞れる（起動回数×行数が大きいものを優先） |

3. **改訂と制約の明記**: 合意した候補は「単発リファクタ手順」で再設計・検証する。起動回数は現端末のログ保持期間内のみの集計であり、他端末や外部ボット経由の起動は含まれない旨を報告に添える

## 診断の 4 観点

### 1. モデル既知知識の削除と「発火＋手続き」への純化
- **専門知・汎用観点列挙の削除**: 上位モデルが既に持つ一般知識・専門知の解説や、教科書的な分野・チェック観点の網羅列挙は、コンテキストを浪費するだけでなく注意を列挙項目へ固定して列挙外の見落としを招くため削る（軽量モデル専用と明記されたスキルを除く）。見れば分かるファイル一覧・自明なツール対応表・フックや CLI が自体で強制/エラー返却する仕様の二重説明も削る
- **残す 3 要素とハードルールの昇格**: Skill・指示書は①**知識の発火**（起動条件 `description` と、目的・前提・視座の短いフレーミング）、②**固有の手続きと契約**（ローカルスクリプト/CLI・正本パス・入出力形式・確認ゲート・安全策）、③**デフォルト判断を覆す固有基準**（個人の好み・閾値・重要度定義・誤検出除外ルール・環境固有の罠）だけに絞る。1 回でも破られると巻き戻せない `never` / `always` 系の制約はプロンプト頼みにせず、`permissions.deny`・フック・`scripts/check.sh`（CI）での決定論的強制へ昇格できないか判定する（Auto mode 分類器向けに理由付きの平文 1 文だけ指示書に残す）

### 2. 語彙汚染・スコープ・重複の整理
- **語彙汚染の除去**: 常時注入ファイル（Rule・指示書・Output Style）を最優先に、応答語彙へ伝染する誇張副詞・強い禁止語・過去障害の日付ログや行動を変えないメタ語りを削り、文脈なしでは意味がぼやける抽象ラベルを具体語へ直す
- **スコープと正本の一本化**: 全プロジェクト常時注入ファイル（`AGENTS.md` / `~/.claude/rules/` 等）の単一プロジェクト・単一場面専用記述はプロジェクト設定・個別スキル・対象ファイル冒頭へ降ろし、1 行参照だけの薄いラッパーは直リンク化を検討する。別スキル・フックの数値/コマンド仕様コピーは正本参照へ置き換える
- **Skill `description`**: 発火条件と対象外に絞り、**単一行・240 字以内** に収める

### 3. 入出力契約・責務分離とハーネス固有の罠
- **責務分離**: 入出力形式・0 件時の扱い・隣接スキルとの境界を明確にし、長大な `bash` ブロックや参照表は `scripts/`・`references/` へ切り出す（1〜2 回しか使わない処理の無理な抽象化や要件外オプションは足さない）
- **ハーネス・環境固有のスクリプト罠**:
  - `SKILL.md` / `.claude/commands/*.md` 本文（コードブロック内を含む）に、スラッシュコマンド展開で置換されて壊れる `$<digit>`（`$` に続く `0`〜`9`）が無いか（環境変数渡しや `awk` の `$(1)` を使う）
  - macOS `/bin/bash`（3.2）非互換構文や `AGENTS.md` の zsh 制約違反を踏んでいないか

### 4. マルチエージェント整合性と Output Style
- **注入範囲の整合性**: Claude Code 専用（`CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules/*.md`）とマルチエージェント共有（`AGENTS.md`, `SKILL.md`, `.claude/agent_docs/*.md`, `.claude/output-styles/*.md`）を区別し、共有側に未スコープの固有ツール名（`AskUserQuestion`, `WebFetch`, `TodoWrite`, `Read`/`Edit` ツール, `scratchpad` 等）や単一環境固定値を混ぜない（ハーネス別分岐は `Claude Code では ...` と明示する）
- **Output Style 固有**: 簡潔さルールとの矛盾、象徴フレーズ発火条件の二重定義、作品固有セリフや他キャラ名の直書き、禁止ガードを欠いた許可ルールの過剰拡張が無いか

## 種別ごとの安全策と検証

- **共通**:
  - モデルが推論できない固有の判断基準（個人の好み・閾値・誤検出除外など）・エッジケース対策・安全策（削除禁止、再送禁止、確認必須など）を落とさない（汎用的な専門知・観点列挙とは区別する）
  - 公開リポジトリでは実名・固有ホームパス・社内情報・機密を書かない（`~`・`$HOME`・プレースホルダを使う）
- **Rule / 指示書 / Output Style**:
  - 生成物があるリポジトリでは再生成とドリフト検証を行う（`dotfiles` の `.agents/AGENTS.md` / `.claude/output-styles/*.md` 更新時は `.codex/build-agents.sh` と `--check`）
- **Skill / スクリプト**:
  - `name` をディレクトリ名と一致させ、`description` に `: ` や `#` を含む場合はダブルクォートで囲む。変更後は厳格な YAML 検証を通す（`dotfiles` は `mise exec -- ./scripts/validate-skill-frontmatter.sh`、個人 vault は `mise exec -- ./.agents/sync-skills.sh --check`）
  - スキルの追加・改名・削除時はリンク同期と参照更新まで行う（`dotfiles` は `./setup.sh`、個人 vault は `.agents/sync-skills.sh` 実行とリポジトリ全体の旧名 `grep`）
  - 新設・変更したスクリプトには `chmod +x` を付け、構文チェック（`bash -n` / `/usr/bin/env python3 -B -I -c "import ast, pathlib; ..."`）と正常系・境界値・異常系のテストを行う
