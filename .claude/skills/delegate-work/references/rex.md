# Rex

`rex` コマンド（`launch-rex.sh`・`watch-rex.sh` を含む）はまずサンドボックス内で実行し、`operation not permitted` やソケット接続エラーで落ちたときだけサンドボックス外で再実行する（`launch-rex.sh` の出力に `block=` があればペインは作成済みのため再実行しない）。CLI の詳細は `rex` skill と `rex --help` に従う。

## 起動

```bash
~/.claude/skills/delegate-work/scripts/launch-rex.sh \
  "$brief_dir/<slug>.md" \
  [--name <slug>] \
  [--kind <codex|claude|agy>] \
  [--model <model>] \
  [--cwd <作業ディレクトリの絶対パス>] \
  [--direction <right|down|tab>] \
  [-- <エージェント追加引数...>]
```

- 省略時の既定: `--name` は依頼ファイル名から拡張子を除いて正規化したブロックラベル、`--kind` は `codex`（追加引数に承認・サンドボックス指定がなければ `--approve-for-me` を自動付与）、`--cwd` は `$PWD`、`--direction` は `right`（呼び出し元にフォーカス維持。ユーザーが「別タブで」と言ったときは `tab` で同じセッションに新しいタブを開く）。初期プロンプトは起動引数（`codex` は位置引数、`claude` は `--` の後、`agy` は `-i`）で渡される
- 出力はパイプで切らず、最終行の要約（`block=... window=... label=... kind=... cwd=... direction=... status=... file=...`）から `block=`（フル ID）・`window=`・`label=`・`direction=` を控える（以降の `rex` コマンドにはラベル重複を避けるためフル ID の `<block>` を渡す）。`status=started` でも出力の画面末尾（または `rex block call -b <block> program_status`）にフォルダ・フックの信頼確認や承認待ち（`state: "blocked"`）が出ていれば、報告時にそのペインでの確認を案内する
- 別ブランチの既存 worktree 等で作業させる場合は `--cwd` にそのディレクトリを渡す（Codex の `workspace-write` 対象を実作業ツリーと一致させるため）。現チェックアウトは切り替えさせず、新規 worktree が要る場合のみ依頼文でリポジトリの手順に従わせる
- 非ゼロ終了時は開いたブロックを勝手に閉じず、次で対処する:
  - 要約行がない: エラー出力で原因を確かめ、`rex block ls --short=false --json` で意図しないブロックが残っていないか確認する
  - `status=start_failed`: ブロックは作成済みだが起動直後にプロセスが終了している。出力された画面末尾（なければ `rex capture -b <block> --trim | tail -n 30`）でエラーを確認し、ユーザーに確認してから進める
  - `status=started` で非ゼロ終了（画面取得失敗等）: 初期プロンプト付きでプロセスは起動済みのため再実行せず、`rex block call -b <block> process` と `rex capture -b <block> --trim | tail -n 40` で状態と承認ダイアログの有無を確認する

報告する起動先は `block`（ブロック ID）・`window`（タブ）・`label`・`direction`。

## 既存の担当先への追加依頼

- 同じ対象を担当して生存中のブロックがあれば（`rex block call -b <block> process` が成功し `.last_exit` が `null`）、新ペインは立てない（初見の目でのレビューを求められたとき、または既にブロックが閉じている／`.last_exit != null` で終了しているときだけ新ペインで起動する）
- 先に `rex block call -b <block> program_status` と `rex capture -b <block> --trim | tail -n 60` でユーザーとの直接やりとりと現在の状態を確認する（Codex・Claude Code・Antigravity CLI は OSC 7501 で `.records` に `state` を報告するが、未報告で空配列になる場合もあるため必ず画面末尾も確認する）
- 入力待ち（`state` が `idle` / `done`、または `records` が空でも画面末尾がプロンプト入力欄で待機中）のときだけ、差分の依頼文ファイルを書き出して次で送る（自分の `$REX_BLOCK` には送らない）:
  ```bash
  rex send -b "<block>" "次のファイルの追加依頼を読んで、すべて実行してください: <絶対パス>（最後に日本語で報告してください）" &&
    rex send-key -b "<block>" enter
  ```
  送信後に `rex capture -b "<block>" --trim | tail -n 30` で入力が受理されて動き始めたか（入力欄に残ったままなら `rex send-key -b "<block>" enter` を 1 回だけ送る）を確認する
- 作業中または承認・質問待ち（`state` が `working` / `blocked`、または画面上で実行中・承認ダイアログ表示中）なら、同一ファイルの競合や誤入力を避けるため新ペインも送信もせず、現在の状態をユーザーに伝えて判断を仰ぐ

## 見張りの終了通知が来たら

起動直後と追加依頼の送信直後に、次を Bash の `run_in_background: true` で実行して見張る（自分の `$REX_BLOCK` は渡さない）:

```bash
~/.claude/skills/delegate-work/scripts/watch-rex.sh "<block>"
```

終了通知が届いたら、出力の `STATE=`（と最後の `program_status` の `TITLE=`・`MSG=`）に応じて次を行う:

- `done` / `idle`: `rex capture -b "<block>" --trim --unwrap | tail -n 120`（フルスクリーン TUI で整形が崩れる場合は `--unwrap` なし）で完了報告を読み、項目ごとの対応状況を報告する。子がファイルを変更していれば差分レビューに進む。読み終えたら委譲で開いたものを閉じ、閉じたことと「追加指示が要れば `resume-session` で開き直せる」ことを報告に添える:
  - `direction=tab` で `rex block ls -w "<window>" -q --short=false` が `<block>` だけなら `rex window close "<window>"`（`window=unknown` なら `rex block inspect "<block>" --json` の `.block.window_id` を使う）
  - それ以外（分割ペイン、またはタブに他のブロックがある）は `rex block close "<block>"`
  - 閉じるのはこの分岐だけ。`blocked`・`gone`・`error`・`timeout` のときと、自分の `$REX_BLOCK` を含むタブや委譲で開いていないブロックは閉じない。読んだ画面の入力欄に文字が残っていれば、ユーザーが続きを打ちかけているため閉じずにその旨を伝える（未送信の入力は `resume-session` でも戻らない）
- `blocked`: 承認や質問で止まっているため、`rex capture -b "<block>" --trim | tail -n 40` で画面末尾を確認し、ユーザーにそのペインでの返事をお願いする（返事後に再開したら再度見張りを仕掛ける）
- `gone` / `error` / `timeout`: ブロックが残っていれば `rex block call -b "<block>" process` と `rex capture -b "<block>" --trim | tail -n 60` で画面・終了状態を確かめ（既に閉じていれば `TITLE=`・`MSG=` と作業ツリーの状態を手がかりにし）、ユーザーに報告する

## 状況の確認

控えた `block`（控えを失った場合は `rex block ls --short=false --json` から `label` 等で特定）ごとに、次で状態と画面を確かめる:

- `rex block call -b <block> process`: プロセス生存（`.last_exit == null` と `.foreground`）または終了コード
- `rex block call -b <block> program_status`: OSC 7501 の状態報告があれば `.records[0]` 等の `state`（`working` / `blocked`［`kind`: `permission`・`question`・`auth`］/ `idle` / `done` / `error`）と `title`・`msg`
- `rex capture -b <block> --trim | tail -n 60`: 実際の画面出力・承認ダイアログ・入力待ちプロンプト（`program_status` が空のエージェントでは画面から状態を判断する）
