---
name: resume-session
description: "過去の Claude Code / Codex / T3 Code セッションを PR番号・チケットキー・キーワードで検索し、Herdr / Rex 内は分割ペインで再開、T3 Code 内はスレッドリンクを提示する（外部は再開コマンド案内）。「〇〇をやっていたセッションある？」「前のセッションに戻りたい」「横で開き直して」「resume-session」等で使用。対象外: 引き継ぎ（session-handoff）、振り返り（review-sessions）。"
---

# 過去セッションを探して再開する

## 1. 検索語を決める

PR 番号やチケットキー（`PROJ-123`）など識別性の高い語を優先する。一般的な語は複数並べて AND で絞る。

## 2. 環境に応じて検索・再開する

`t3_thread_search`（t3-code MCP）が使える環境では **T3 Code** を優先し、それ以外は **CLI 検索（Herdr / Rex / 外部）** を使う。

### T3 Code 内

1. `t3_thread_search` で現プロジェクトを検索する（タイトル・ブランチ・PR・本文が対象で、取り込み済みの Claude セッションも含まれる。アクティブスレッド限定・非網羅）
   - 0 件なら `t3_thread_list`（`allProjects: true`・タイトル一致の `titleContains`）や、`t3_project_list` で `projectId` を引いた別プロジェクトへの `t3_thread_search` で広げる
   - それでも 0 件、またはターミナル側の CLI セッションと分かっている場合は下の「CLI 検索」へフォールバックする
2. 現在のスレッド（`currentThreadId`）は除外する
   - 1 件に絞れたら必要に応じ `t3_thread_read` で確認し、スレッドの `link`（`t3-thread://...`）をそのまま記載して何をしていたスレッドかを 1〜2 文で添える
   - 拮抗していれば上位 3〜5 件を `link`（と一致元、タイトルだけで判別しにくい候補だけ `t3_thread_read` で確認した要点）で示して選んでもらう
3. 既定では `t3_thread_send` を呼ばない（勝手にターンを走らせない）。ユーザーからそのスレッドへメッセージを送って続行する明示依頼があったときだけ使う

### CLI 検索（Herdr / Rex 内・その他・T3 Code のフォールバック）

1. 検索する（サンドボックス内で動く。ハイフン始まりの語は `--` の後ろに置く）:
   ```bash
   ~/.claude/skills/resume-session/scripts/search-sessions.sh <語> [<語>...]
   ```
   - 既定は今の `cwd` のプロジェクト、直近 60 日。0 件なら `--all`（全プロジェクト）→ `--all --days 180` の順に広げる
   - それでも 0 件なら語を緩めて 1 回だけ再検索し、見つからなければ試した条件を伝えて終える
   - 出力は TSV で、列は `tool id modified prompt_hits user_hits cwd first_prompt`
2. 対象セッションを選ぶ。1 位を機械的に選ばず列を読んで判断する
   - `prompt_hits`: ユーザーが打った発言（添付付きを含む）に語が出た回数。最も強い根拠
   - `user_hits`: ツール結果や委譲メッセージも含む回数。別セッションからの委譲で始まった場合は `prompt_hits` が 0 でもここが大きい
   - `first_prompt` と `modified` で、その主題のセッションか偶然触れただけかを見分ける
   - 1 件に絞れたら確認せず次へ進む。拮抗していれば上位 3〜5 件を「ツール・ID・最終更新・最初の発言」で示し、選んでもらう
3. 再開・報告する
   - 検索結果の `cwd` が存在しない場合（削除済み worktree 等）は開かず、ツール・ID・元 `cwd`・ディレクトリ不在の旨を伝えて終える
   - `test "${HERDR_ENV:-}" = 1` が成り立てば実行する。サンドボックス内で動く（`settings.json` で Herdr のソケットを許可済み）。`PermissionDenied` で落ちたときだけサンドボックス外で再実行する:
     ```bash
     ~/.claude/skills/resume-session/scripts/open-in-herdr.sh --tool <claude|codex> --id <id> --cwd <検索結果の cwd>
     ```
     - 向き指定があれば `--direction right|down`、フォーカス維持の希望があれば `--no-focus` を付ける（既定は横長なら右・縦長なら下、新ペインへフォーカス移動）
     - 出力はパイプで切らない（最終行の `pane=... agent=...` が要約）
     - 成功時は画面末尾で再開を確認し、ツール・セッション ID・pane ID・エージェント名と何をしていたセッションかを 1〜2 文で報告する。起動失敗や画面エラー時は、開いたペインを勝手に閉じず pane ID・エラー内容・画面末尾を報告する
   - それ以外で `test -n "${REX_BLOCK:-}"` が成り立てば実行する（Rex 内で Herdr を動かしている場合は上の Herdr を優先）。まずサンドボックス内で実行し、`operation not permitted` やソケット接続エラーで落ちたときだけサンドボックス外で再実行する:
     ```bash
     ~/.claude/skills/resume-session/scripts/open-in-rex.sh --tool <claude|codex> --id <id> --cwd <検索結果の cwd>
     ```
     - 既定は右に分割。向き指定があれば `--direction right|down`、フォーカス維持の希望があれば `--no-focus` を付ける。出力はパイプで切らない（最終行の `block=...` が要約）
     - 成功時は画面末尾で再開を確認し、ツール・セッション ID・ブロック ID と何をしていたセッションかを 1〜2 文で報告する。起動失敗や画面エラー時は、開いたブロックを勝手に閉じずブロック ID・エラー内容・画面末尾を報告する
   - どちらでもない場合（T3 Code からのフォールバック含む）は開かず、再開コマンド（`claude --resume <id>` / `codex resume <id>`。`cwd` が違えば `cd '<cwd>' && ` を前に付ける）を伝える

## 注意

- CLI 再開時の `--cwd` には検索結果の `cwd` を渡す。`claude --resume` は別ディレクトリで実行すると見つからない
- `search-sessions.sh` は呼び出し元の Claude / Codex セッション自身と Codex のサブエージェント（guardian レビュー等）を検索結果から除外する
