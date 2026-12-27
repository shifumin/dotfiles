---
name: check-pr-readiness
description: "PR のマージ前残タスク（コンフリクト・未解決スレッド・レビュー本文・bot レビュー・必須チェック・ラベル・approve）を全観点 1 パスで点検し表で返す。「このPRでやること残ってない？」「マージできる状態？」「マージを防いでいるものは？」「残タスク確認」等、PR の完了確認では必ず使う。対象外: 指摘対応（review-pr-comments）、コードレビュー、ライブラリ更新PR（review-library-update）。"
---

# PR マージ前の残タスク点検

PR URL または番号（省略時は現在ブランチの PR、特定できなければ確認）を受け取り、部分確認で「残りなし」と答えず全 7 観点を 1 パスで点検して表で返す（依頼・承認なしでコメント・ラベル変更・re-run・resolve・マージ等の書き込みは行わない）。

## 手順

以下を並列実行する（`<PR URL>` が未確定で現在リポジトリの `owner/repo` も不明なら先に `gh pr view` の `url` で確定する。`gh pr checks --required` は未設定時に exit 1 を返すため `&&` で他コマンドと繋がない。PR 未発見・権限エラー時は URL 形式と `gh auth status` を案内し、`state` が `MERGED` / `CLOSED` ならその旨を報告して終了する）:

```bash
gh pr view [<number> | <url>] --json number,url,state,headRefOid,baseRefName,mergeable,mergeStateStatus,reviewDecision,reviewRequests,labels,isDraft
/usr/bin/env python3 -B -I ~/.claude/skills/review-pr-comments/scripts/pr_comments.py fetch "<PR URL>"
gh pr checks [<number> | <url>] --required --json name,state,bucket,workflow,event,startedAt,completedAt,link
gh pr diff [<number> | <url>]
```

| # | 観点 | 確かめ方 |
|---|---|---|
| 1 | マージ可否・コンフリクト | `mergeable`（`UNKNOWN` なら数秒置いて 1 回再取得）と `mergeStateStatus`（`BEHIND` は base 追従要）。`CONFLICTING` ならローカルクローン（現作業ツリーまたは `ghq list -p -e "github.com/<owner>/<repo>"`）があれば**ブランチを切り替えず** `git -C <clone> fetch origin "<baseRefName>" "pull/<number>/head"` → `git -C <clone> merge-tree --write-tree --name-only "origin/<baseRefName>" "<headRefOid>"` で競合ファイルまで出す |
| 2 | 未解決スレッド | `unresolved_threads`。人間レビュアー起点スレッドで PR 作成者（`pr.author.login`）が最終発言（`comments[-1].user`）のものだけ `他者待ち`、それ以外（未返信・再指摘・`comments[0].is_bot: true` の未 resolve・自己メモ）は `要対応` |
| 3 | レビュー本文の指摘 | `reviews_with_body` の指摘・質問（bot の Outside diff / Nitpick 等や人間レビュー本文）に、後続の `issue_comments`（`created_at > submitted_at`）で返信がないもの |
| 4 | bot レビュー | `bot_reviews` の各 bot 最新レビューの `commit_id` が `headRefOid` と一致するか（不一致や `reviewRequests`・チェック実行中は `進行中`）。`reviews_with_body` / `issue_comments` に `Reviews paused`・スキップ・制限等が出ていれば `要対応`（bot 未使用なら `✅`） |
| 5 | 必須チェック | `--required` の `bucket`（`fail` / `cancel` は `要対応`、`pending` は `進行中`）。必須チェック未設定（`no required checks reported`）なら `--required` を外して全チェックを見る（`no checks reported` なら CI なし）。同一 `workflow` / `name` に複数実行がある場合は `startedAt`・`event` で最新実行か古い実行の残骸か区別する |
| 6 | ラベル・approve・draft | リポジトリ必須ラベル（`labels`）、`reviewDecision`（`CHANGES_REQUESTED` は `要対応`、`REVIEW_REQUIRED` や `reviewRequests` 残存は未依頼なら `要対応`・依頼済みなら `他者待ち`）、`isDraft` |
| 7 | 本文と差分のずれ | `pr.body` と `gh pr diff` の食い違い・記載漏れに気づいた点だけ挙げ、更新は `update-pr-description` に委ねる |

## 報告

```markdown
| # | 観点 | 状態 | 内容 |
|---|---|---|---|
| 1 | マージ可否・コンフリクト | ✅ / 要対応 / 進行中 / 他者待ち | ... |
```

`要対応` は「次に何をするか」まで書く。全観点が `✅` のときだけ「マージ可能」と言い切る（個別指摘の対応要否精査・resolve は `review-pr-comments`、コメント・Approve 投稿は `draft-github-comment`）。

## 失敗チェックへの対処

再実行やラベル操作を依頼された場合は次に従う:

- ラベル付与や承認などイベント起点の workflow を re-run すると元のイベントのペイロードで再判定されるため、ラベルの付け直しなど新しいイベントで起こし直す
- 同じ concurrency group の実行を同時に re-run しない（互いにキャンセルされる）
- 完了待ちは固定秒数の `sleep` ではなく、PR 監視ツール（`watch_pull_request` 等）があればそれを使い、無ければポーリングで API 枠を消費しない `gh event listen` で待つ（Claude Code では `Monitor` で実行する）:

  ```bash
  gh event listen --resource "<PR URL>" --event com.github.pull_request.check_suite.status.changed.v1 --follow --timeout 30m
  ```

  - 接続前のイベントは届かないため、接続後に一度 `gh pr checks` で現在の状態を確認する
  - イベントは check suite が 1 つ完了するごとに届くため、受信のたび（タイムアウトの exit 8 でも）`gh pr checks` で残りを確認し、全て完了したら listen を止める
  - PR に紐づかない単独の workflow run は `gh run watch <run-id>`、Event Streams が使えない環境（プレビュー未有効・GHES 等）の PR は `gh pr checks --watch` で待つ
