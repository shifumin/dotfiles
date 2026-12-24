# Rex

`rex` コマンド（`launch-rex.sh` を含む）はまずサンドボックス内で実行し（Claude Code では `settings.json` でソケット許可済み）、`operation not permitted` やソケット接続エラーで落ちたときだけサンドボックス外で再実行する（出力に `block=` があれば作成済みのため再実行しない）。CLI の詳細は `rex` skill と `rex --help` に従う。

## 起動と確認

1. 起動スクリプトを実行する（出力はパイプで切らず、最終行の要約からフル ID の `block=` と `label=` を控える）:
   ```bash
   ~/.claude/skills/session-handoff/scripts/launch-rex.sh \
     "$HOME/.claude/handoffs/<ファイル名>" \
     [--kind <claude|codex|agy>] \
     [--model <model>] \
     [--direction <right|down|tab>]
   ```
   - `--kind`（Claude Code は `claude`、Codex は `codex`、Antigravity は `agy`）は省略すると現在のブロックの `program_status` から自動判定する
   - `--direction` は省略時 `right`（呼び出し元にフォーカス維持）。別タブ指定があれば `tab`、モデル指定があれば `--model <model>` を付ける
2. 以降の `rex` コマンドにはフル ID の `<block>` を渡す。`rex block call -b "<block>" program_status` と `rex capture -b "<block>" --trim | tail -n 40` で初期応答を終えて指示待ち（`state` が `idle` / `done`、または `program_status` が空でも画面末尾が入力待ちプロンプト）になったことを確認し、ブロック ID・ラベル・ファイルパスを報告する
   - まだ `working` なら少し待って再確認し、フォルダ・フックの信頼確認等で `blocked` ならそのペインでの確認を案内する

## 応答の訂正

誤った前提や却下済みの案があれば次で訂正を送ってから報告する（自分の `$REX_BLOCK` には送らない）:

```bash
rex send -b "<block>" "<訂正内容>" &&
  rex send-key -b "<block>" enter
```

送信後に `rex capture -b "<block>" --trim | tail -n 30` で受理を確認し、入力欄に残ったままなら `rex send-key -b "<block>" enter` を 1 回だけ送る。
