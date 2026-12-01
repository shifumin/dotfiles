---
name: resume-session
description: "過去の Claude Code / Codex セッションを PR番号・チケットキー・キーワードで検索し、Herdr 内なら分割ペインで再開する（Herdr 外は再開コマンドを案内）。「〇〇をやっていたセッションある？」「前のセッションに移動したい」「横で開き直して」「resume-session」等で使用。対象外: 現セッションの引き継ぎ（session-handoff）、セッション振り返り（review-sessions）。"
---

# 過去セッションを探して横で開き直す

## 手順

1. ユーザーの言葉から検索語を決める
   - PR 番号やチケットキー（`PROJ-123`）など識別性の高い語を優先する。一般的な語は複数並べて AND で絞る
   - ハイフン始まりの語を渡すときは `--` の後ろに置く
2. 検索する（サンドボックス内で動く）:
   ```bash
   ~/.claude/skills/resume-session/scripts/search-sessions.sh <語> [<語>...]
   ```
   - 既定は今の `cwd` のプロジェクト、直近 60 日。0 件なら `--all`（全プロジェクト）→ `--all --days 180` の順に広げる
   - それでも 0 件なら語を緩めて 1 回だけ再検索し、見つからなければ試した条件を伝えて終える
   - 出力は TSV で、列は `tool id modified prompt_hits user_hits cwd first_prompt`
3. 対象セッションを選ぶ。1 位を機械的に選ばず列を読んで判断する
   - `prompt_hits`: ユーザーが打った発言（添付付きを含む）に語が出た回数。最も強い根拠
   - `user_hits`: ツール結果や委譲メッセージも含む回数。別セッションからの委譲で始まった場合は `prompt_hits` が 0 でもここが大きい
   - `first_prompt` と `modified` で、その主題のセッションか偶然触れただけかを見分ける
   - 1 件に絞れたら確認せず次へ進む。拮抗していれば上位 3〜5 件を「ツール・ID・最終更新・最初の発言」で示し、選んでもらう
4. 再開する
   - 検索結果の `cwd` が存在しない場合（削除済み worktree 等）は開かず、ツール・ID・元 `cwd`・ディレクトリ不在の旨を伝えて終える
   - `test "${HERDR_ENV:-}" = 1` が成り立てば、サンドボックス外で実行する（Herdr のソケットはサンドボックス内から開けない）:
     ```bash
     ~/.claude/skills/resume-session/scripts/open-in-herdr.sh --tool <claude|codex> --id <id> --cwd <検索結果の cwd>
     ```
     - 向き指定があれば `--direction right|down`、フォーカス維持の希望があれば `--no-focus` を付ける（既定は横長なら右・縦長なら下、新ペインへフォーカス移動）
     - 出力はパイプで切らない（最終行の `pane=... agent=...` が要約）
   - Herdr 外では開かず、再開コマンド（`claude --resume <id>` / `codex resume <id>`。`cwd` が違えば `cd '<cwd>' && ` を前に付ける）を伝える
5. 結果を報告する
   - Herdr 内では画面末尾で再開を確認し、ツール・セッション ID・pane ID・エージェント名と、何をしていたセッションかを 1〜2 文で添える
   - 起動失敗や画面エラー時は、開いたペインを勝手に閉じず pane ID・エラー内容・画面末尾を報告する

## 注意

- `--cwd` には検索結果の `cwd` を渡す。`claude --resume` は別ディレクトリで実行すると見つからない
- 呼び出し元の Claude / Codex セッション自身と Codex のサブエージェント（guardian レビュー等）は検索結果から除外される
