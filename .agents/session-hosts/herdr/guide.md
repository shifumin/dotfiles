# Herdr

- `herdr`（下のスクリプトを含む）はまずサンドボックス内で実行し、`PermissionDenied` または `Operation not permitted` で落ちたときだけサンドボックス外で再実行する。CLI の詳細は `herdr` skill と `herdr --help` に従う
- 相手の識別子は「開く」の出力にある `agent=`（名前の衝突時は接尾辞が付く）と `pane=`
- 自分の `$HERDR_PANE_ID` には送信・見張り・終了をしない

## 開く

```bash
~/.agents/session-hosts/herdr/open.sh brief <依頼文ファイル> [オプション] [-- <エージェント追加引数...>]
~/.agents/session-hosts/herdr/open.sh handoff <引き継ぎファイル> [オプション]
~/.agents/session-hosts/herdr/open.sh resume <claude|codex|agy> <セッション ID> --cwd <元の cwd> [オプション]
```

- `--kind <claude|codex|agy|gemini|...>`: `herdr agent start --kind` の値。省略時、`brief` は `codex`、`handoff` は自分と同じ種別。`codex` には承認・サンドボックス指定がなければ `--approve-for-me` が付く
- `--model <model>` / `--cwd <絶対パス>`（既定 `$PWD`）/ `--name <エージェント名>`
- `--direction <right|down>`: 既定は `right`（別タブ・別セッションでは開けない）
- `--no-focus`: `resume` は開いた先へフォーカスを移すため、移さないときに付ける（ほかは常に移さない）

出力はパイプで切らず、最終行の要約から `pane=`・`agent=` を控える。報告する起動先は `pane`・`agent`・分割方向。`handoff` は最初の応答が終わるまで待って返る。終了コード 0 でも `status=blocked` なら、そのペインでの確認を案内する。

非ゼロ終了時は、要約行があればペインは作成済みなので再実行しない:

- 要約行がない: エラー出力で原因を確かめ、`herdr pane list` に意図しないペインが残っていないか見る
- `status=start_failed` / `status=blocked`: 画面末尾でエラーや承認待ちを確かめ、ユーザーに確認してから進める
- `agent_prompt_stalled` / `timeout`: 届いている可能性があるため再送せず、「状態と画面」で確かめてから判断する

## 送る

「状態と画面」で `idle` / `done` かつ入力欄に打ちかけの文字がないと確かめてから送る。非ゼロ終了や `blocked` の扱いは「開く」と同じ:

```bash
herdr agent prompt "<agent>" "<本文>" --wait --until working --until blocked --timeout 15000
```

返事まで待つなら `--until` を外して `--timeout 180000` にする。

## 状態と画面

- `herdr agent get "<agent>"`: 状態と今の pane ID（見つからなければ終了している）
- `herdr agent read "<agent>" --source recent-unwrapped --lines 60`: 画面（空のときや承認ダイアログを見るときは `--source visible`。長い報告は行数を増やす）
- Claude Code の入力欄（`❯`）に文字が見えたら、`herdr agent read "<agent>" --source visible --format ansi | grep -a '❯' | tail -n 1 | cat -v` で確かめる。`❯` の後の文字の直前に `^[[2m`（薄い文字）が付いていれば次の指示の候補で、打ちかけの入力には付かない
- 終了してペインだけ残っていれば `herdr pane read "<pane>" --source recent-unwrapped --lines 60`
- 控えを失ったら `herdr agent list` から探す

## 見張る

```bash
~/.agents/session-hosts/herdr/watch.sh "<agent>"
```

`STATE=` の `gone` は「エージェントが終了した、または見つからない」。

## 閉じる

```bash
herdr pane close "<pane>"
```

ペインの移動で ID が変わっていることがあるため、先に `herdr agent get "<agent>"` で今の ID を確かめる。
