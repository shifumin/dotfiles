---
name: audit-public-repo
description: "公開リポジトリのファイル内容と Git 履歴（コミット・diff・メタデータ）を精査し、個人情報・業務情報・秘匿情報の混入を検出・修復支援する。「公開リポジトリ監査」「個人情報チェック」「秘匿情報チェック」「業務情報が入ってないか確認」「dotfiles監査」「履歴に機密がないか」「audit-public-repo」などのリクエストで使用。"
---

# Public Repository Audit

公開リポジトリ（および公開予定のリポジトリ）を対象に、ファイル内容と Git 履歴から個人情報・業務情報・秘匿情報の混入を検出し、承認後に段階的な修復と履歴書き換えを支援する。`<SKILL_DIR>` は本 `SKILL.md` があるディレクトリの絶対パス（symlink 先の実体パス）を指す。

## 引数とモード

グローバルショートカットより本表の引数を優先して解釈する。

| 引数 / 指定 | モード | 検査対象 |
|---|---|---|
| 引数なし / `full` | 全量監査（既定） | tracked ＋ `.gitignore` 外の untracked ＋ 全 Git 履歴（`--all`。公開済みリモート ref とローカル限定 ref を区別） |
| `unpushed` | 未 push 監査 | ワーキングツリー変更（staged / unstaged / untracked）＋ `'@{upstream}..HEAD'` |
| `diff` | 差分監査 | ワーキングツリー変更（staged / unstaged / untracked）のみ |
| `staged` | コミット前ゲート | staged diff の追加行・新規ステージ済み危険ファイルのみ（Critical 検出で exit 1） |
| `pre-push` | push 前ゲート | `pre-push` フック（`~/.config/git/hooks/pre-push`）から呼ばれ、push 対象の未リモートコミット（追加行・追加ファイル名・コミットメッセージ）を検査（Critical 検出で exit 1） |
| `<rev>..<rev>` / `<rev>` | 範囲監査 | 指定リビジョン範囲のコミット履歴 |

- `.gitignore` 対象は現行ツリーでは除外し、過去履歴への混入のみ検出する
- 非公開リポジトリでも公開前チェックとして続行し、レポート冒頭に `visibility` を明記する

## 設定ファイルとマスク原則

- **Allowlist（任意）**: `~/.config/public-audit-allowlist.txt`（1 行 1 ルール、`#` コメント可）。完全・部分一致リテラルのほか `re:<正規表現>`、`path:<glob>`、リポジトリ限定プレフィックス `repo:<owner/repo> <ルール>` に対応
- **マスク原則**: 検出した秘匿情報・個人情報・業務情報は、チャット・レポートに生出力しない。必ず先頭・末尾だけ残した伏せ字マスク（例: `ghp_****abcd`, `ab****@ex****.com`）と、ファイル・行・コミット SHA で特定できるように報告する

## 処理フロー

### Phase 1 — 機械スキャン

対象リポジトリでスキャナを実行する。出力が省略された場合は `--format json` で全件を取得する。

```bash
/usr/bin/env python3 -B -I "<SKILL_DIR>/scripts/scan.py" \
  --mode <full|unpushed|diff|staged|range> [--range "<rev-range>"]
```

- **サンドボックスでの `visibility` / Allowlist 確認**: スキャン処理自体はローカルで完結する。`Visibility: UNKNOWN` になった場合（Claude Code のサンドボックス内では `gh` が TLS エラーになる等）は、`scan.py` をやり直さず `gh repo view <owner/repo> --json visibility` だけをサンドボックス外で確認する。`Allowlist` が `unreadable` と表示された場合のみ `scan.py` をサンドボックス外で再実行する
- **公開済み ref とローカル限定 ref の区別**: `full` モードは全 ref（`--all`）を走査しつつ、各履歴検出と走査コミット数に到達範囲（`published`＝リモート追跡 ref 到達可、`tag-only`、`local-branch`、`local-only (refs/t3)` 等のツール固有ローカル ref）を付与する。既に公開済みかで緊急度と対応（ローテーションや force push の要否）が変わるため混同しない

### Phase 2 — AI 意味精査（文脈チェック）

正規表現では拾えないリスクを、対象ファイルと履歴を実際に読んで精査する。

1. **機械スキャン検出箇所の真偽判定**: プレースホルダ・テスト用ダミー・公開サービスの送信元アドレス・記入例などの誤検知を切り分ける（勝手に隠さず「誤検知候補」として件数と理由を添える）
2. **現行ツリーの文脈精査**: Phase 1 の `Worktree Text Inventory`（`.` 始まりのパスを含む）を対象に、スキル・ルール・設定・スクリプト・ドキュメント・テストを優先して読む（量が多い場合は種別ごとに分割・並列で読み、未読範囲があれば「未精査範囲」に明記する）。特に**出力例・テストフィクスチャ・コメント**に紛れた文書/個人 ID、内部 PR・チケット番号、個人的な予定や地名、会社・部署・取引先・社内ツール/チャンネル名を探す
3. **履歴差分の文脈精査（`full` / `unpushed` / `range`）**: その場で検索コマンドを組み立てず（`.` 始まりのパス漏れや現行行の再読を防ぐため）、同梱スクリプトで「削除・改名された過去パス」「コミットメッセージ全文（件名＋本文）」「現行ファイルに無い過去の追加行（SHA・到達範囲・行番号付き）」を標準出力で取得して読む（生テキストを含むため一時ファイルへ書き出さない）:
   ```bash
   /usr/bin/env python3 -B -I "<SKILL_DIR>/scripts/history_only.py" \
     --mode <full|unpushed|range> [--range "<rev-range>"] \
     --section <summary|paths|messages|lines|all> [--path "<glob>"] [--offset 0 --limit 400]
   ```
   - まず `--section summary` で件数を把握し、`paths`・`messages` と `lines`（多い場合は `--path` や `--offset` / `--limit` で分割）を精査する
   - 既定（`--refs standard`）は `branches` / `tags` / `remotes` を対象とする。`refs/t3` 等の非ブランチローカル ref も文脈精査する場合は `--refs all` を付ける
4. **所在と真偽の裏付け**:
   - 行番号は目算せず、現行ファイルの実番号、または `scan.py` / `history_only.py` の `L<行>`・`git show <sha>:<path>` で照合する
   - 日付付きの予定・地名・ID 等が実物か架空例か迷うときは推測で決めつけず、整合性（日付と曜日の対応、前後の文脈など）を確認し、判別できなければ根拠を添えて「要確認」とする

### Phase 3 — 重大度付きレポート出力

機械スキャンと AI 意味精査を統合し、以下の基準で重大度を分類して報告する。

| 重大度 | 基準 |
|---|---|
| **Critical** | トークン・API キー・秘密鍵・パスワード・認証付き URL・`.env` 等の資格情報ファイル（現行・履歴問わず） |
| **High** | 個人情報（本名・個人メール・電話番号・実在の予定/ID 等）・業務情報（会社名・社内 URL/ID/番号等）・非 noreply の Git メタデータメール・公開ハンドルと異なるローカルユーザー名パス |
| **Medium** | プライベート IP・社内ドメイン候補・履歴上の要注意ファイル（`.sqlite`/`.dump`/`.bak` 等）・真偽要確認の記述 |
| **Low / Info** | 公開ハンドルと一致するローカル絶対パス（`/Users/<owner>/...`）・`.DS_Store` 等の無害なゴミ・誤検知候補 |

レポートに含める項目:
1. 監査メタ情報（リポジトリ、`visibility`、スコープ、走査コミット数の内訳［`published` / 未 push ブランチ・タグ / `local-only` ref］、ファイル数）
2. 重大度別の検出一覧（種別 / 現行・公開済み履歴・ローカル限定 ref の区分 / 場所［`パス:行` または `SHA` と `パス:行`］ / マスク済み検出値 / 推奨対応）
3. 未精査範囲（バイナリや対象外とした範囲があれば明記）

Critical / High / Medium が 0 件なら、確認済み範囲と Low/Info（あれば）を簡潔に報告して終了する。

### Phase 4 — 段階的な修復支援（承認必須）

承認なしでファイル編集・履歴書き換え・push を行わない。検出内容に応じて次の順で提案し、承認を得た範囲のみ実行する。

#### 1. 漏洩済みクレデンシャルの即時ローテーション案内（最優先）

`published`（またはリモートタグ）に含まれるトークン・秘密鍵・パスワードが見つかった場合、**Git 履歴を書き換えても漏洩済みかつ GitHub 上で旧 SHA から参照され得る**旨を明示し、該当キーの失効・再発行を最優先で依頼する。

#### 2. 現行ファイルの修正（承認後）

- プレースホルダ化（例: `YOUR_API_KEY`, `<company>`, `$HOME/...`）、ローカル専用ファイル（`.gitignore` 管理下や `~/.config/`）への分離、誤混入ファイルの削除（`git rm` または `command rm -f`）と `.gitignore` 追記を行う
- 許容する誤検知は、希望があれば `~/.config/public-audit-allowlist.txt` への追記を提案する
- 続けて履歴も書き換える場合は、現行ファイルの修正を先にコミットしてから手順 3 に進む（書き換え後の最新 tree を一致させ手元と同期しやすくするため）

#### 3. Git 履歴の書き換え（破壊的操作 — 別途明示承認必須）

公開ブランチ等の履歴に Critical / High が残っている場合のみ進める。手元の作業リポジトリで直接 `git filter-repo` を実行せず（`origin` 削除や全ローカル ref 改変を避けるため）、**外部 mirror バックアップ ＋ 分離した作業用 clone** で行う。

1. **前提確認・バックアップ・作業用 clone 作成**:
   - `git filter-repo --version`（未導入なら `brew install git-filter-repo` を案内）、未コミット変更なし、リモート URL・対象ブランチの現在 SHA・リモートタグ（`git ls-remote --tags origin`）を確認する
   - リポジトリ外へ mirror バックアップを取り、`--no-local --single-branch --no-tags` で対象ブランチだけの作業用 clone を作る（オブジェクト共有を切り、`refs/t3/*` 等のローカル ref やタグを混ぜない）:
     ```bash
     ORIG_URL="$(git remote get-url origin)"
     OLD_SHA="$(git rev-parse origin/main)"
     B="$HOME/.local/share/audit-backups/$(basename "$PWD")-$(date +%Y%m%d-%H%M%S).git"
     WORK="$(mktemp -d "${TMPDIR:-/tmp}/audit-rewrite.XXXXXX")"
     mkdir -p "$(dirname "$B")" && git clone --mirror . "$B"
     git clone --no-local --single-branch --branch main --no-tags . "$WORK"
     ```
2. **書き換えコマンドの事前提示と実行（`"$WORK"` 内のみ）**:
   具体的な置換対象とコマンドを提示し、承認後に `"$WORK"` に対してのみ実行する（置換用の一時ファイルは実行直後に `command rm -f` で即削除する）:
   - 特定ファイルの履歴除去: `git -C "$WORK" filter-repo --invert-paths --path <path>`
   - ファイル本文の置換: `mktemp` に `literal:<対象>==><置換語>` を書き `git -C "$WORK" filter-repo --replace-text "$REPL"`
   - コミットメッセージの置換: `mktemp` に同形式で書き `git -C "$WORK" filter-repo --replace-message "$MSG_REPL"`（`--replace-text` と同時指定可）
   - Author/Committer メール修正: `mktemp` に mailmap を書き `git -C "$WORK" filter-repo --mailmap "$MAILMAP"`
3. **全 commit 突き合わせ検証と再スキャン**:
   - 元のブランチと `"$WORK"` のブランチを全 commit で突き合わせ、① commit 数（空 commit 除去分を除く）、② 最新 `HEAD^{tree}`、③ 各 commit の作者・日時（mailmap 対象を除く）、④ 各 commit の変更行とメッセージの差分が狙った箇所だけであることを確認する
   - `"$WORK"` に対して `scan.py --mode full --repo "$WORK" --remote-url "$ORIG_URL"` と `history_only.py --repo "$WORK"` を実行し、対象が消えたことを確認する
4. **リモート反映とタグ整理（ユーザー実行コマンドを提示 — 別途明示承認必須）**:
   force push とリモート ref 削除（`--force*` / `--delete` / `:<ref>`）は安全フックでブロックされるため、影響を説明して承認を得たら、**ユーザーに実行してもらうコマンド**を提示する（ユーザーのシェルには変数が無いため、`$WORK` などは実際の値に展開して書く）:
   - ブランチ反映（`filter-repo` 後の `"$WORK"` には `origin` が無いため、書き換え前 SHA の lease と push 先 URL を明示する）:
     ```bash
     git -C "$WORK" push --force-with-lease="refs/heads/main:$OLD_SHA" "$ORIG_URL" main:main
     ```
   - 書き換え前の履歴を指すリモートタグ・他ブランチがある場合は、その削除コマンド（例: `git push origin --delete <tag>` と手元の `git tag -d <tag>`）も併せてユーザー実行用として提示する
   - 併せて次の注意点を伝える:
     - 反映・タグ削除後も、**GitHub 上では旧 commit SHA を URL で直接指定すると参照できる**（サーバー側 GC やサポートへの削除依頼まで残るほか、PR・既存フォークにも残る）
     - 他端末では再 clone または `git fetch` 後の reset が必要になる。済むまで pull・push をしない（pull すると新旧の履歴が混ざり、push すると除去した内容がリモートに戻る）
5. **手元リポジトリの同期と後片付け**:
   - ユーザーの push 完了後、手元リポジトリで `git fetch --prune origin` を実行する
   - 作業ツリーに未コミット変更がなく `git rev-parse HEAD^{tree}` と `git rev-parse origin/main^{tree}` が一致することを確かめ、`git reset --soft origin/main` で手元の `main` を合わせる（`git reset --hard` は権限設定で拒否されるため。tree が異なる場合のみユーザーに `git reset --hard origin/main` を依頼する）
   - 作業用 clone を削除する（`command rm -rf "$WORK"`）。手元リポジトリに `refs/t3/*` 等のローカル限定 ref がある場合、そこには書き換え前の commit が残り `scan.py --mode full` で `local-only` として表示される旨を補足する
   - 他端末を含め問題がないと確認できたら、除去前の情報が残っている `$B` を削除するよう案内する
