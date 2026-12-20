# Herdr

`herdr` コマンド（`launch-herdr.sh`・`watch-herdr.sh` を含む）はまずサンドボックス内で実行し（Claude Code は `settings.json` でソケット許可済み）、`PermissionDenied` または `Operation not permitted` で落ちたときだけサンドボックス外で再実行する（`launch-herdr.sh` の出力に `pane=` があればペインは作成済みのため再実行しない）。CLI の詳細は `herdr` skill と `herdr --help` に従う。

## 起動

```bash
~/.claude/skills/delegate-work/scripts/launch-herdr.sh \
  "$brief_dir/<slug>.md" \
  [--name <slug>] \
  [--kind <codex|claude|gemini|...>] \
  [--cwd <作業ディレクトリの絶対パス>] \
  [--direction <right|down>] \
  [-- <エージェント追加引数...>]
```

- 省略時の既定: `--name` は依頼ファイル名から拡張子を除いて正規化したもの（衝突時は接尾辞が付くため以降は出力の `agent=` を使う）、`--kind` は `codex`（追加引数に承認・サンドボックス指定がなければ `--approve-for-me` を自動付与）、`--cwd` は `$PWD`、`--direction` は縦横比で自動判定（フォーカス維持）
- 出力はパイプで切らず、最終行の要約（`pane=... agent=... kind=... cwd=... direction=... status=... file=...`）から `pane=` と `agent=` を控える
- 別ブランチの既存 worktree 等で作業させる場合は `--cwd` にそのディレクトリを渡す（Codex の `workspace-write` 対象を実作業ツリーと一致させるため）。現チェックアウトは切り替えさせず、新規 worktree が要る場合のみ依頼文でリポジトリの手順に従わせる
- 非ゼロ終了時は開いたペインを勝手に閉じず、次で対処する:
  - 要約行がない: エラー出力で原因を確かめ、`herdr pane list` で意図しないペインが残っていないか確認する
  - `status=start_failed` / `agent_not_ready` / `status=blocked`: ペインは作成済み。出力された画面末尾（なければ `herdr pane read <pane> --source visible`）でエラーや承認ダイアログを確認し、ユーザーに確認してから進める
  - `agent_prompt_stalled` / `timeout`: 依頼が届いている可能性があるため再送せず、`herdr agent get <agent>` と `herdr agent read <agent> --source visible` で状態と入力欄を確かめてから判断する

報告する起動先は `pane`（ペイン ID）・`direction`（分割方向）・`agent`（エージェント名）。

## 既存の担当先への追加依頼

- 同じ対象を担当して生存中のエージェントがあれば（`herdr agent get <agent>` で確認）、新ペインは立てない（初見の目でのレビューを求められたとき、または既に終了しているときだけ新ペインで起動する）
- `idle` または `done` なら、先に `herdr agent read <agent> --source recent-unwrapped --lines 60` でユーザーとの直接やりとりを確認し、差分の依頼文ファイルを書き出して `herdr agent prompt <agent> "次のファイルの追加依頼を読んで、すべて実行してください: <絶対パス>（最後に日本語で報告してください）" --wait --until working --until blocked --timeout 15000` で送る（非ゼロ終了や `blocked` 時の対処は起動時と同じ）
- `working` または `blocked` なら同一ファイルの競合や `agent_blocked` を避けるため新ペインも送信もせず、現在の状態をユーザーに伝えて判断を仰ぐ

## 見張りの終了通知が来たら

起動直後と追加依頼の送信直後に、次を Bash の `run_in_background: true` で実行して見張る（自分の `$HERDR_PANE_ID` は渡さない）:

```bash
~/.claude/skills/delegate-work/scripts/watch-herdr.sh "<agent>"
```

終了通知が届いたら、出力の `STATE=`（と `TITLE=`・`MSG=`）に応じて次を行う:

- `done` / `idle`: `herdr agent read "<agent>" --source recent-unwrapped --lines 120`（空なら `--source visible`）で完了報告を読み、項目ごとの対応状況を報告する。子がファイルを変更していれば差分レビューに進む。読み終えたら `herdr pane close "<pane>"` で委譲で開いたペインを閉じ（ペイン移動で ID が変わっていれば `herdr agent get "<agent>"` で今の ID を確かめる）、閉じたことと「追加指示が要れば `resume-session` で開き直せる」ことを報告に添える。閉じるのはこの分岐だけで、`blocked`・`gone`・`error`・`timeout` のときと、自分の `$HERDR_PANE_ID` や委譲で開いていないペインは閉じない。読んだ画面の入力欄に文字が残っていれば、ユーザーが続きを打ちかけているため閉じずにその旨を伝える（未送信の入力は `resume-session` でも戻らない）
- `blocked`: 承認や質問で止まっているため、`herdr agent read "<agent>" --source visible --lines 40` で画面を確認し、ユーザーにそのペインでの返事をお願いする（返事後に再開したら再度見張りを仕掛ける）
- `gone` / `error` / `timeout`: エージェントが生存中なら `herdr agent get "<agent>"` と `herdr agent read "<agent>" --source visible --lines 60`、終了してペインだけ残っていれば `herdr pane read "<pane>" --source recent-unwrapped --lines 60` で画面を確かめ、ユーザーに報告する

## 状況の確認

`herdr agent list` で起動済みエージェントを洗い出し、このセッションで任せたものを `herdr agent get <agent>`（状態）と `herdr agent read <agent> --source recent-unwrapped --lines 60`（承認ダイアログ等の画面確認は `--source visible`）で確かめる。
