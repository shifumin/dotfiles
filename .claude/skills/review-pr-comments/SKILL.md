---
name: review-pr-comments
description: "PRレビューコメント・レビュー本文の指摘を精査し修正要否と方針を提案、承認後に返信・botのresolveまで行う（レビュアー側の対応確認も可）。「レビューコメント対応」「PRコメント対応」「未解決の指摘を精査」「must/imo/askを判定」「指摘が直ったか確認」「CodeRabbit対応の妥当性」等で使用。対象外: PRレビュー（reviewing-pr）、文面作成のみ（draft-github-comment）、マージ前点検（check-pr-readiness）。"
---

# PR レビューコメント対応

PR レビューの指摘を精査して修正必要性と方針を提案し、承認後に返信（`draft-github-comment`）と bot スレッドの resolve まで行う。

| 入力 | 対象 |
|---|---|
| コメント URL（`#discussion_r<id>` / `#r<id>` / `#issuecomment-<id>`） | そのコメント 1 件とスレッド文脈 |
| レビュー URL（`#pullrequestreview-<id>`） | そのレビュー配下の全スレッド＋レビュー本文の指摘 |
| PR URL / 番号のみ | 未解決レビュースレッド全件＋レビュー本文の未返信指摘 |
| 貼り付けた指摘（`must`/`imo`/`nits`/`ask` 等） | 貼られた指摘全件（ラベルの妥当性も判定） |
| PR URL ＋「対応確認」「直ったか」（レビュアー側） | 自分と bot の指摘（解決済みスレッド・レビュー本文含む）が最新 head で妥当に直ったか（§6） |

対象が特定できなければユーザーに確認する（PR 番号のみは現在リポジトリの PR URL に補完）。

## 1. コメント・スレッド・diff の取得

URL 入力時は同梱の `pr_comments.py`（REST / GraphQL 全ページ取得）と `gh pr diff` を並列実行する（§6 のみ `--include-resolved` を付ける）:

```bash
/usr/bin/env python3 -B -I ~/.claude/skills/review-pr-comments/scripts/pr_comments.py fetch [--include-resolved] "<URL>"
gh pr diff <number> --repo <owner>/<repo>
```

| URL | 主な出力キー |
|---|---|
| PR | `unresolved_threads` / `resolved_thread_count`（`--include-resolved` 時は `resolved_threads` も返却） / `reviews_with_body` / `bot_reviews` / `issue_comments` / `viewer` |
| `#pullrequestreview-` | `review` / `threads` / `issue_comments` |
| `#discussion_r` / `#r` | `thread` / `target_comment` |
| `#issuecomment-` | `target_comment` / `issue_comments` |

- **レビュー本文の見落とし防止**: 差分外の指摘（`Outside diff range comments` / `Nitpick comments` 等）は行コメントにならず `reviews_with_body` にだけ載る。本文内の指摘も 1 件ずつ対象にし、見出しを引用した返信が `issue_comments` に後続しているかで返信済みを判定する
- **0 件時**: 対象の未解決スレッド・未返信のレビュー本文指摘が 0 件なら、解決済み件数と bot レビュー完了有無（`bot_reviews` の最新 `commit_id` と `pr.headRefOid` の一致・進行中コメントの有無）を 1〜3 行で報告して終了する
- **outdated・外部参照**: `line` が `null` の場合は `original_line` と `original_commit_id` を使う。コメント内の GitHub PR/Issue は `gh`、一般 Web URL は `ax` で取得し、private repo 添付画像（`user-attachments` 等）は認証なし取得では落ちるため `gh auth token` 認証付き取得かユーザー確認で扱う

## 2. 対象コードと規約の調査

ローカルクローン（現作業ツリーまたは `ghq list -p -e "github.com/<owner>/<repo>"`）を確認する。**ブランチは切り替えず**、`HEAD` が `pr.headRefOid` と一致し未コミット差分が無い場合のみ直接読み、不一致時や outdated 時点（`original_commit_id`）の確認は `git -C <clone> show "<oid>:<path>"`（未取得なら先に `git -C <clone> fetch origin "pull/<number>/head"`）、クローンが無ければ `gh api "repos/<owner>/<repo>/contents/<path>?ref=<oid>" -H "Accept: application/vnd.github.raw"` で読む。

- 対象ファイル・呼び出し元/テスト等の影響範囲と、リポジトリの `AGENTS.md` / `CLAUDE.md` / `.claude/rules/` の固有規約を確認する（PR クローズ・マージ済みでも最新 diff・返信・base ブランチを確認して分析する）

## 3. 修正必要性の判断基準

各指摘を **`必要`** / **`要検討`**（設計方針の相違・トレードオフがある提案） / **`不要`**（対応済み・指摘者の撤回や誤解・前提不成立・変更要求を含まない確認/承認コメント）で判定する。

- **修正コストを理由に `不要` にしない**（`AGENTS.md` Principle 3）。あるべき状態に近づく提案を「好みの範囲」「得が小さい」「後で対応」で切らない
- **`不要` にはコード・仕様・データの根拠を示す**（反映済みはコミットや別 PR の箇所、撤回・誤解はスレッド経緯を明記）。根拠を示せなければ `要検討` にし、決めるための調査項目を書く
- **差分外・引き継ぎ中の指摘は `要検討`**: 指摘は妥当だが原因が PR の差分外にある場合や、上位設計・別 PR へ引き継ぎ中の未反映事項は `不要` にせず `要検討` とし、差分外の根拠とこの PR で直すか別チケットにするかを明記する

## 4. 報告フォーマット

### 単一指摘

```markdown
## レビューコメント分析
### PR概要
- **タイトル**: {PRタイトル} / **ブランチ**: {head} → {base}

### 対象コメント
- **投稿者**: @{user}（PR作者本人の自己コメント/返信なら注記）
- **対象**: {path}:{line}（issue comment は「PR全体」、outdated は `{path}:{original_line} (outdated)`）
- **指摘内容**: {要約}

### 修正必要性: {必要 / 不要 / 要検討}
**判断理由**:
- {根拠}

### 修正方針（※「不要」なら節ごと省略、「要検討」は `### 修正方針（検討中の選択肢）`）
#### 方針1: {方針名}
- **変更内容 / メリット / デメリット**
**推奨**: 方針{X}（理由）

### 次のステップ
1. {具体的アクション}
```

### 複数指摘

1 件ずつ分析したうえで一覧表にまとめ、**`必要`・`要検討` のものだけ**修正方針を書く（`ラベル妥当性` 列は貼り付け指摘時のみ埋める）:

```markdown
| # | 指摘（投稿者） | ラベル妥当性 | 修正必要性 | 根拠 file:line | 方針 |
```

## 5. 返信と resolve（承認後）

- **返信**: `draft-github-comment` スキルの手順に従い、本人の過去コメント文体に合わせて下書きし、承認後に投稿する。「それぞれ返信」と依頼されたら全件へ返信し、返さないものがあれば理由を確認する
- **resolve**: **bot の指摘（`is_bot: true`）で対応方針が確定したものに限る**（人間のレビュアーの指摘は本人に任せる）:
  ```bash
  /usr/bin/env python3 -B -I ~/.claude/skills/review-pr-comments/scripts/pr_comments.py resolve "<thread_id>"
  ```
- **再確認**: 修正 push・返信・resolve の後に PR URL で `fetch` をやり直し、未解決スレッド数、未返信のレビュー本文指摘、bot（CodeRabbit 等）のレビューが最新 `pr.headRefOid` に対して完了しているかを 1〜3 行で報告する（pending なら完了後に再確認すると伝える）

## 6. レビュアー側の対応確認

1. `fetch --include-resolved` で自分（`viewer`）と bot（`is_bot: true`）の全スレッド（解決済み含む）と `reviews_with_body` を取り、指摘時の commit（`original_commit_id` / `commit_id`）から最新 `pr.headRefOid` までの差分と照合する
2. 各指摘を「対応済み / 一部対応 / 未対応 / 対応方針が不適切」で判定し、bot の指摘に対する PR 作成者の返信・見送り理由の妥当性も判定する
3. 未返信・未 resolve の一覧を添えて表で報告する（返信や Approve 投稿まで依頼された場合は承認後に `draft-github-comment` で投稿する）

## エラー処理・使い分け

- PR 未発見・アクセス権エラー時は URL 形式と `gh auth status` を案内する
- PR 自体のコードレビューは `reviewing-pr`、対応方針が決まっているコメント・返信の作成は `draft-github-comment`、マージ前の全観点点検は `check-pr-readiness` を使う
