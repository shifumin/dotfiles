---
name: pull
description: "リモートの最新変更を現在のブランチに取り込む。未コミット変更を自動stash→pull→popで保護し、git config pull.rebaseを尊重してコンフリクトも可能な範囲で自動解決する。「pullして」「最新を取得」「リモートから引っ張って」「pull」「最新化して」「リモートを反映」「fetchして取り込んで」で使用。"
---

# Pull

リモートの最新変更を現在のブランチに取り込む。

- Claude Code のサンドボックス環境では、通信失敗と読み取り専用パス（`.claude/skills` 等）の書き戻し途中停止を防ぐため、`git fetch`・`git stash`・`git pull`・コンフリクト継続/中止コマンドは最初からサンドボックス外で実行する
- `git pull --force` や `git reset --hard origin/<branch>` は使わない（ユーザーから明示依頼された場合のみリスクを説明したうえで実行する）

## 処理フロー

### 1. 状態確認

以下を並列で実行する:

- `git status --porcelain`（未コミット変更・unmerged エントリの有無）
- `git branch --show-current`（空なら detached HEAD）
- `git rev-parse --abbrev-ref '@{upstream}'`（失敗なら追跡ブランチなし）
- `git config pull.rebase`
- `git fetch`

既存の未完了統合（`git status --porcelain` に `U` / `AA` / `DD` がある、`git rev-parse -q --verify MERGE_HEAD` が成功、または `test -e "$(git rev-parse --git-path rebase-merge)"` / `rebase-apply` が真）と、`git rev-list --count 'HEAD..@{upstream}'` の件数で分岐する:

| 状況 | 対応 |
|---|---|
| 既存の未完了 merge / rebase または unmerged ファイルあり | stash・pull を行わず、`git status` を報告して終了 |
| detached HEAD（ブランチ名が空） | pull を中止し、ブランチのチェックアウトを案内して終了 |
| 追跡ブランチなし | pull を中止。`origin/<branch>` があれば `git branch --set-upstream-to=origin/<branch>` を提案、無ければ「pull 対象がない」と報告して終了 |
| 取り込む変更が `0` 件 | 「最新です」と報告して終了 |
| 取り込む変更が `1` 件以上 | ステップ 2 へ進む |

### 2. 未コミット変更の退避

ステップ 1 の `git status --porcelain` が空でなければ、untracked を含めて退避する。バックグラウンド処理の別 stash と混同しないよう、前後の `refs/stash` を比較して SHA を控える:

```bash
bash <<'SCRIPT'
set -euo pipefail
BEFORE=$(git rev-parse -q --verify 'refs/stash' || true)
git stash push -u -m "auto-stash before pull at $(date +%Y-%m-%dT%H:%M:%S)"
AFTER=$(git rev-parse -q --verify 'refs/stash' || true)
if [ -n "$AFTER" ] && [ "$AFTER" != "$BEFORE" ]; then
  echo "STASH_CREATED=1 STASH_SHA=$AFTER"
else
  echo "STASH_CREATED=0"
fi
SCRIPT
```

- `STASH_CREATED=0`（`.gitignore` 対象のみ等）ならステップ 4 の `stash pop` はスキップする
- `Saved working directory...` 出力後に `Operation not permitted` で途中停止した場合は、stash 保存済みで作業ツリーが中途半端な状態のため stash を再実行せず `git stash list` と `git status` を報告する（残存差分が `git diff --quiet 'stash@{0}' -- <path>` で stash と同一なら、該当変更を戻してからサンドボックス外で pull → `git stash pop` で復旧可能）

### 3. Pull 実行とコンフリクト処理

非対話環境でのエディタ起動ハングを防ぐため `GIT_EDITOR=true` を付け、`git config pull.rebase` に従って実行する:

| `pull.rebase` の値 | 実行コマンド |
|---|---|
| `true` / `interactive` | `GIT_EDITOR=true git pull --rebase`（`interactive` も非対話で実行） |
| `merges` / `preserve` | `GIT_EDITOR=true git pull --rebase=merges` |
| `false` / 未設定 | `GIT_EDITOR=true git pull --no-edit` |

コンフリクトなく完了したらステップ 4 へ進む。コンフリクト発生時は次で処理する:

1. **リポジトリ固有ルールの優先**: リポジトリの `AGENTS.md` / `CLAUDE.md` にコンフリクト方針があれば最優先で従う
2. **一般リポジトリの自動解決範囲**: 指定が無い場合は、意図が一意に定まる非競合の変更（別セクション・別関数・別 import の追加など）のみ両側を残して統合する。**同一箇所の論理競合・modify/delete 競合・lockfile の競合は手作業で混ぜない**
3. **解決不能なファイルが 1 つでも残る場合**: 競合ファイル一覧を控えたうえで統合を中止し、元の状態へ戻してから報告して終了する:
   - rebase 中（`test -e "$(git rev-parse --git-path rebase-merge)" || test -e "$(git rev-parse --git-path rebase-apply)"`）: `git rebase --abort`
   - merge 中（`git rev-parse -q --verify MERGE_HEAD`）: `git merge --abort`
   - ステップ 2 で `STASH_CREATED=1` だった場合は、`git rev-parse -q --verify 'stash@{0}'` が `STASH_SHA` と一致することを確認してから `git stash pop` で未コミット変更を復元する
4. **全ファイル解決できた場合**: `git add <resolved-files>` 後、rebase 中なら `GIT_EDITOR=true git rebase --continue`（後続コミットで再競合したら 1〜4 を繰り返す）、merge 中なら `git commit --no-edit` で完了し、解決内容をステップ 5 で報告する

### 4. stash 復元

ステップ 2 で `STASH_CREATED=1` だった場合のみ、`git rev-parse -q --verify 'stash@{0}'` が `STASH_SHA` と一致することを確認してから `git stash pop` を実行する（不一致なら `git stash list` で該当位置を確認し、特定できなければ pop せず報告する）。

- **成功**: ステップ 5 へ進む
- **コンフリクト発生**: **自動解決を試みず、stash を残したまま**ユーザーへ報告する（pull 自体は完了済みであること、`git stash list` の残存状態、`pop` / `drop` はユーザー判断であることを伝える）
  - ユーザーが upstream 側の採用を承認したら `git checkout HEAD -- <file>` で戻す（stash pop では `--theirs` が stash 側を指すため使わない）。`git diff HEAD -- <file>` が空かつ対象 stash の SHA が `STASH_SHA` と一致することを確認してから `git stash drop` する

### 5. 結果報告

`ORIG_HEAD`（merge・rebase 問わず pull 実行前の `HEAD` を指す。`HEAD@{1}` は rebase 完了後に `HEAD` と一致するため使わない）を基準に報告する:

- 取り込んだ upstream コミット数と概要（`git log 'ORIG_HEAD..@{upstream}' --oneline`）
- 変更されたファイル数（`git diff ORIG_HEAD..HEAD --stat`）
- 自動 stash → pop の有無、コンフリクト自動解決の対象ファイルと判断内容
- リポジトリの `AGENTS.md` / `CLAUDE.md` に pull 後の手順（`dotfiles` の `./setup.sh` 等）があれば実行し、その結果
