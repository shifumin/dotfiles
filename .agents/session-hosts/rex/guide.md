# Rex

- `rex`（下のスクリプトを含む）はまずサンドボックス内で実行し、`operation not permitted` やソケット接続エラーで落ちたときだけサンドボックス外で再実行する。CLI の詳細は `rex` skill と `rex --help` に従う
- 相手の識別子は「開く」の出力にある `block=`（フル ID）。`rex` には必ず `-s "<block>" -b "<block>"` と両方渡す（`-b` だけでは自分と同じセッションの中しか探さず、別セッションのブロックは開いていても `not found` になる）
- 自分の `$REX_BLOCK` には送信・見張り・終了をしない

## 開く

```bash
~/.agents/session-hosts/rex/open.sh brief <依頼文ファイル> [オプション] [-- <エージェント追加引数...>]
~/.agents/session-hosts/rex/open.sh handoff <引き継ぎファイル> [オプション]
~/.agents/session-hosts/rex/open.sh resume <claude|codex|agy> <セッション ID> --cwd <元の cwd> [オプション]
```

- `--kind <claude|codex|agy>`: 省略時、`brief` は `codex`、`handoff` は自分と同じ種別。`codex` には承認・サンドボックス指定がなければ `--approve-for-me` が付く
- `--model <model>` / `--cwd <絶対パス>`（既定 `$PWD`）/ `--name <ラベル>`
- `--direction <right|down|tab>`: 既定は `right`。「別タブで」なら `tab`（同じセッションの新しいタブ）
- `--session <名前>`: 「別セッションで」と Rex のセッションを指定されたとき、そのセッションの新しいタブで開く（なければ作る）。名前が分からなければ聞く。「新しいセッションで続き」のようにエージェントのセッションを指すときは付けない
- `--no-focus`: `resume` は開いた先へフォーカスを移すため、移さないときに付ける（ほかは常に移さない）

出力はパイプで切らず、最終行の要約から `block=`・`session=`・`session_created=`・`label=` を控える。報告する起動先はこの 4 つのうち `block`・`label` と開いた場所（向き・タブ・セッション名）。画面末尾にフォルダ・フックの信頼確認や承認待ちが出ていれば、そのペインでの確認を案内する。

非ゼロ終了時は、要約行があればブロックは作成済みなので再実行しない:

- 要約行がない: エラー出力で原因を確かめ、`rex block ls -A` に意図しないブロックが残っていないか見る
- `status=start_failed`: 起動直後に終了している。画面末尾のエラーを確かめ、ユーザーに確認してから進める
- `status=started`: 起動済みで画面の取得だけ失敗している。「状態と画面」で確かめる

## 送る

「状態と画面」で入力待ち（`idle` / `done`、または `program_status` が空で入力欄待ち）かつ入力欄に打ちかけの文字がないと確かめてから送る:

```bash
rex send -s "<block>" -b "<block>" "<本文>" && rex send-key -s "<block>" -b "<block>" enter
```

送信後に画面を見て、入力欄に残ったままなら `send-key` の `enter` を 1 回だけ送り直す。

## 状態と画面

- `rex block call -s "<block>" -b "<block>" process`: `.last_exit` が `null` なら生存中
- `rex block call -s "<block>" -b "<block>" program_status`: `.records[0]` の `state`（`working` / `blocked` / `idle` / `done` / `error`）・`title`・`msg`。空配列なら画面で判断する
- `rex capture -s "<block>" -b "<block>" --trim --unwrap | tail -n 60`: 画面（整形が崩れるなら `--unwrap` なし。長い報告は行数を増やす）
- Claude Code の入力欄（`❯`）に文字が見えたら、`rex capture -s "<block>" -b "<block>" --format=vt --trim | grep -a '❯' | tail -n 1 | cat -v` で確かめる。`❯` の後の文字の直前に `^[[2m`（薄い文字）が付いていれば次の指示の候補で、打ちかけの入力には付かない
- 控えを失ったら、`rex session ls` のセッションごとに `rex block ls -s "<セッション ID>" --short=false --json` を見て `label` から探す

## 見張る

```bash
~/.agents/session-hosts/rex/watch.sh "<block>"
```

`STATE=` のうち `gone` は「終了した、または見張り中に閉じられた」、`not_found` は「最初から見つからない」（既に閉じられたか、ID・接続先の誤り。`rex block ls -A --short=false` で確かめる）。開いているブロックを読めないだけのときは `error` になる。

## 閉じる

```bash
rex block close -s "<block>" "<block>"
```

タブの最後のブロックならタブも閉じる。`session_created=yes` で `rex block ls -s "<session>" -q` が空になったら、作ったセッションも `rex kill "<session>"` で閉じる。
