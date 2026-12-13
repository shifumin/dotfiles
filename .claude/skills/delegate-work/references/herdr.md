# Herdr

`herdr` コマンドはまずサンドボックス内で実行し（Claude Code は `settings.json` でソケット許可済み）、`PermissionDenied` または `Operation not permitted` で落ちたときだけサンドボックス外で再実行する。詳細な CLI 仕様は `herdr` skill と `herdr --help` に従う。

## 起動

ペインを分割してエージェントを起動し、依頼文ファイルのパスを渡す。

```bash
~/.claude/skills/delegate-work/scripts/launch-herdr.sh \
  "$brief_dir/<slug>.md" \
  [--name <slug>] \
  [--kind <codex|claude|gemini|...>] \
  [--cwd <作業ディレクトリの絶対パス>] \
  [--direction <right|down>] \
  [-- <エージェント追加引数...>]
```

- 省略時の既定: `--name` は依頼ファイル名、`--kind` は `codex`（`--approve-for-me` 自動付与）、`--cwd` は `$PWD`、`--direction` はペイン縦横比から自動判定（フォーカス維持）
- 別ブランチの既存 worktree 等で作業させる場合は `--cwd` にそのディレクトリを渡す（Codex の `workspace-write` サンドボックス対象を実作業ツリーと一致させるため）。ユーザーの現チェックアウトは切り替えさせず、新規 worktree が要る場合はリポジトリの手順に従わせる
- 出力はパイプで切らない（最終行の `pane=... agent=... kind=... cwd=... direction=... status=... file=...` が要約）
- 非ゼロ終了時は開いたペインを勝手に閉じず、次で対処する:
  - `agent_not_ready` / `status=blocked`: 出力された画面末尾（承認ダイアログ等）を確認し、ユーザーに確認してから進める
  - `agent_prompt_stalled` / `timeout`: 依頼が既に届いている可能性があるためそのまま再送せず、`herdr agent get <agent>` と `herdr agent read <agent> --source visible` で状態と入力欄を確かめてから判断する

報告する起動先は `pane_id`・分割方向・エージェント名。

## 完了後

完了は通知されない。ユーザーに完了を伝えられたら `herdr agent read <agent> --source visible` で完了報告を読み、項目ごとの対応状況を報告して差分レビューに進む。

## 状況の確認

`herdr agent list` で起動済みエージェントを洗い出し、このセッションで任せたものを `herdr agent get <agent>`（状態）と `herdr agent read <agent> --source visible`（画面末尾）で確かめる。
