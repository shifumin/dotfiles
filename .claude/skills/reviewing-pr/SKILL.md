---
name: reviewing-pr
description: "PR をレビューし、変更の要約・重要度（must/imo/nits/ask）付きの指摘・Before/After 修正案を報告する。「PRレビュー」「PRを見て」「review-pr」「PRをレビューして」等で使用。対象外: 指摘対応・返信（review-pr-comments）、ライブラリ更新PR（review-library-update）、マージ前点検（check-pr-readiness）。"
---

# PR レビュー

PR URL または番号（省略時は現在ブランチの PR、特定できなければ確認）を受け取り、変更内容を精査してチャットへ報告する（GitHub への投稿は行わない）。

## 1. PR 情報・diff・既存コメントの取得

PR 読み取り MCP ツール（`pull_request_read`）が使える環境では `include: ["body", "threads", "comments", "diff"]`, `includeResolved: true` で取得する（`truncated` 時は `nextCursor` で続きを取得）。CLI 環境では以下を並列実行する:

```bash
gh pr view <number> --repo <owner>/<repo> \
  --json title,body,state,author,url,headRefName,headRefOid,baseRefName,files,additions,deletions,changedFiles
gh pr diff <number> --repo <owner>/<repo>
gh api --paginate "repos/<owner>/<repo>/pulls/<number>/comments" \
  --jq '.[] | {user: .user.login, path, line: (.line // .original_line), body, html_url}'
gh api --paginate "repos/<owner>/<repo>/pulls/<number>/reviews" \
  --jq '.[] | select((.body // "") != "") | {user: .user.login, state, body, html_url}'
gh api --paginate "repos/<owner>/<repo>/issues/<number>/comments" \
  --jq '.[] | {user: .user.login, body, html_url}'
```

- PR 未発見 / 404 時は URL 形式と `gh auth status` を案内して終了する
- diff が途切れたファイルは手順 2 で全文を読むか、`gh api --paginate "repos/<owner>/<repo>/pulls/<number>/files"` の `patch` を取る
- 既存コメント（人間・bot の行コメント・レビュー本文・PR コメント、解決済み含む）と同じ指摘は新規の指摘に数えない

## 2. PR head 時点のファイルと規約の確認

ローカルクローン（現作業ツリーまたは `ghq list -p -e "github.com/<owner>/<repo>"`）を確認する。**ブランチは切り替えず**、`HEAD` が `headRefOid` と一致し未コミット差分が無い場合のみ直接読み、不一致時は `git -C <clone> show "<headRefOid>:<path>"`（未取得なら先に `git -C <clone> fetch origin "pull/<number>/head"`）、クローンが無ければ `gh api "repos/<owner>/<repo>/contents/<path>?ref=<headRefOid>" -H "Accept: application/vnd.github.raw"` で読む（取得不可時は diff のみでレビューし、その旨を報告する）:

- 新規追加ファイル・変更 100 行以上のファイル・diff が途切れたファイルの全文、および波及確認に必要な呼び出し元/先
- リポジトリの `AGENTS.md` / `CLAUDE.md`（および `.claude/rules/` 配下）の固有規約をレビュー基準に追加

## 3. 出力フォーマット

```markdown
## PR情報
- **タイトル**: {タイトル}
- **作成者**: @{author}
- **状態**: {OPEN/MERGED/CLOSED}
- **ブランチ**: {head} → {base}

## やりたいこと / やったこと
{description からの要約}

## 変更内容のまとめ
### `{path/to/file}`
- **変更行**: L{start}-L{end}
- **変更概要**: {概要}

## 良い点
- {優れている点}

## 指摘事項
### 1. [{must/imo/nits/ask}] {問題の概要}
- **ファイル**: `{path/to/file}:{line}`（PR diff 上でコメントする位置）
- **問題点**: {影響}
- **必要な理由**: {直さない場合に起きること}
- **発生経路**: {変更行 → 経由する呼び出し → 失敗箇所}（差分外のファイルが絡む場合は必須）
- **区分**: 本 PR で新規発生 / 既存の問題

**Before**:
```{lang}
{PR head 時点の実ファイルから正確に引用した現在コード}
```

**After**:
```{lang}
{修正案}
```

## 既存コメントと重複（該当がある場合のみ）
- @{user}: {指摘の要約}（{リンク。MCP で URL 未取得時は `{path}:{line}`}）

## description整合性
✅ 整合性あり / ⚠️ 差異あり（詳細）

## 総評
{評価・重要度別の新規指摘件数}
**承認推奨**: ✅ 承認可 / ⚠️ 条件付き / ❌ 要修正（「本 PR で新規発生」の must があれば ❌、新規 must 無しで確認要の ask・description 差異・未検証範囲があれば ⚠️、それ以外は ✅）
```

- 重要度は `must` / `imo` / `nits` / `ask`（`review-pr-comments` と共通）を使い、`must` 以外は任意の提案だと分かるように書く
- 問題なしの項目は「指摘事項」に書かない（0 件なら `なし`）。パスはリポジトリルート相対、行番号は PR head 時点の実ファイルで確認した値のみを使う（削除箇所のみ base 側）
- コード変更の指摘は `Before` / `After` の両方を記載し、設計方針・テスト戦略などコード外の指摘は文章で説明する
- 指摘への対応・返信・resolve は `review-pr-comments`、GitHub へのコメント・Approve 投稿は `draft-github-comment` を使う
