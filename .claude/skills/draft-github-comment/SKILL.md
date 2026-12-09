---
name: draft-github-comment
description: "GitHub の PR/Issue コメント・返信（レビュー指摘・レビュー本文指摘への返信、Approve/動作確認、質問回答）を本人の過去コメント文体に合わせて作成し、依頼時は承認後に投稿する。「このコメントに返して」「PRにコメントして」「返信の下書きを見せて」等で使用。対象外: 対応要否判断・resolve（review-pr-comments）、PR レビュー（reviewing-pr）、Slack 投稿（draft-slack-message）。"
---

# GitHub コメントの作成

本人が書いたと読める文面を、相手（人か bot か）や返信の種類に合わせて毎回本人の過去コメントから文体を取って作る。

- **承認なしで投稿しない**: 「返信して」「コメントして」など投稿を頼まれた依頼でも、まずチャットで承認を得てから投稿する（投稿指示がなければチャット提示で終了）
- スレッドの resolve は行わない（必要時は `review-pr-comments` に従う）

## 手順

### 1. 投稿先の確認と過去コメント取得

| 対象 | 投稿先 |
|---|---|
| 行コメント（レビュースレッド） | そのスレッドへの返信 |
| レビュー本文内の指摘（差分外・Nitpick 等、行コメントでないもの） | PR コメント（冒頭で指摘の見出し等を `>` 引用し対象を明示） |
| Approve を伴うコメント（動作確認＋Approve 等） | PR Review（`APPROVE`） |
| PR / Issue 全体（Approve なしの動作確認・質問回答等） | PR / Issue コメント |

投稿先（スレッド全体、または PR / Issue の前後コメント）を読んで相手の呼び名（機能名・クラス名・チケット）に表記を揃えつつ、並行して本人の過去コメントを取得する:

```bash
/usr/bin/env python3 -B -I ~/.claude/skills/draft-github-comment/scripts/fetch_my_comments.py \
  --repo "<owner>/<repo>" \
  [--pr <number>] \
  [--target-user "<reviewer_login>"] \
  [--limit 10]
```

- 相手の種類（人か bot か）と返信の種類（対応報告・見送り・質問回答・Approve/動作確認）が近いものを重視する
- 0 件または少ない場合（取得不可時を含む）は、`AGENTS.md` のルールと対象リポジトリの既存コメントの雰囲気に合わせる

### 2. 文面を書く

相手ごとの過去コメントの文体（人には短く砕けた返信、bot には理由を箇条書きにした丁寧な返信など）に、`AGENTS.md` の「Posts as the user」ルールと次の制約を重ねる。

- 過去コメントにない言い回し（例:「おっしゃるとおりです」）は使わない
- 対応コミットは短い SHA のリンクで示す（`[abc1234](https://github.com/<owner>/<repo>/pull/<n>/commits/<full_sha>)`）。未 push ならリンク欄をプレースホルダのまま提示し、push 後に差し替えてから投稿する（プレースホルダのまま投稿しない）
- 見送る場合は根拠（コード・仕様・データ）を添えて理由を書く
- 指摘を受けて本人の過去コメントの誤りが分かった場合は一言触れる
- 依頼にない話題を足さない

### 3. 提示と投稿（投稿は承認後のみ）

文面をチャットへ提示する（参照した過去コメントがあればリンク 1〜2 件を添える）。投稿指示がなければここで終了する。

投稿依頼時は承認後に投稿し、返却された URL（スレッド返信なら対象スレッド / `in_reply_to_id`）を読み返して投稿先を確認する:

- **MCP ツール利用可能時**: PR スレッド返信・PR コメントは `pull_request_respond`（スレッド返信は GraphQL の `reviewThreadId` `PRRT_...` を渡し、`resolved` は指定しない）、Approve 付きは `pull_request_review`（`verdict: "approve"`, `expectedHeadSha`, `body`）、Issue コメントは `comment_on_issue`（URL 指定）を優先する
- **`gh` CLI（MCP 非対応時）**: 改行やバッククォート破損を防ぐため末尾 `XXXXXX` の `mktemp` ファイル経由で渡す:
  ```bash
  tmp="${TMPDIR:-/tmp}"
  BODY_FILE=$(mktemp "${tmp%/}/gh-comment.XXXXXX")
  trap 'command rm -f "$BODY_FILE"' EXIT
  cat >| "$BODY_FILE" <<'EOF'
  <承認済み本文>
  EOF

  # スレッド返信（<root_comment_id> は in_reply_to_id が null の先頭コメント数値 ID。返信 ID は不可）
  gh api "repos/<owner>/<repo>/pulls/<n>/comments/<root_comment_id>/replies" -F "body=@$BODY_FILE"
  # PR / Issue コメント
  gh api "repos/<owner>/<repo>/issues/<n>/comments" -F "body=@$BODY_FILE"
  # Approve 付きレビュー投稿
  gh pr review <n> --repo "<owner>/<repo>" --approve --body-file "$BODY_FILE"
  ```
