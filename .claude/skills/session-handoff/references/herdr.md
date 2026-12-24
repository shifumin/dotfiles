# Herdr

`herdr` コマンド（`launch-herdr.sh` を含む）はまずサンドボックス内で実行し（Claude Code では `settings.json` でソケット許可済み）、`PermissionDenied` または `Operation not permitted` で落ちたときだけサンドボックス外で再実行する（出力に `pane=` があればペインは作成済みのため再実行しない）。CLI の詳細は `herdr` skill と `herdr --help` に従う。

## 起動と確認

1. 起動スクリプトを実行する（出力はパイプで切らず、最終行の要約から `pane=` と `agent=` を控える）:
   ```bash
   ~/.claude/skills/session-handoff/scripts/launch-herdr.sh \
     "$HOME/.claude/handoffs/<ファイル名>" \
     [--kind <claude|codex|agy|...>] \
     [--model <model>] \
     [--direction <right|down>]
   ```
   - `--kind` は `herdr agent start --kind` の値（Claude Code は `claude`、Codex は `codex`、Antigravity は `agy` 等）。省略時は現在のペインから自動取得を試みる
   - `--direction` は省略時 `right`（フォーカス維持）。モデル指定があれば `--model <model>` を付ける
2. 出力された `agent read` 末尾と要約の `status=` で次セッションが指示待ちになったことを確認し、pane ID・エージェント名・ファイルパスを報告する（終了コード 0 でも `status=blocked` の場合は承認・入力待ちのため、出力末尾を確認してそのペインでの確認を案内する）
3. 非ゼロ終了時の扱い:
   - `status=start_failed` / `agent_not_ready`: ペインは作成済み。出力末尾（なければ `herdr pane read "<pane>" --source visible`）でエラーや起動時の承認待ちを確認して報告する
   - `agent prompt` の `timeout` / `agent_prompt_stalled`: 届いている可能性があるため再送せず、`herdr agent get "<agent>"` と `herdr agent read "<agent>" --source recent-unwrapped --lines 40` で状態を確認する

## 応答の訂正

誤った前提や却下済みの案があれば `herdr agent prompt "<agent>" "<訂正内容>" --wait --timeout 180000` で訂正を送ってから報告する（自分の `$HERDR_PANE_ID` には送らない）。
