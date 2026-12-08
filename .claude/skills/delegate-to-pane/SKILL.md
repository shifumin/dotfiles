---
name: delegate-to-pane
description: "方針を決めた作業を、Herdr の新ペインで起動した別エージェント（既定は Codex）へ依頼文ファイルごと任せる。Herdr 内（HERDR_ENV=1）で「別ペインでやらせて」「Herdr で作業させて」「Codex に任せて」等で使用。対象外: 次セッション引き継ぎ（session-handoff）、過去セッション再開（resume-session）、バックグラウンドや他環境の委譲（codex:rescue 等）。"
---

# 別ペインのエージェントに作業を任せる

このセッションで決めた作業を、新しいペインのエージェントが会話の文脈なしで完遂できる依頼文ファイルにして渡す。

## 前提

- `test "${HERDR_ENV:-}" = 1` を最初に確認する。Herdr 外の場合、「別ペイン」「Herdr」または本スキルを明示されたときは Herdr 外である旨を伝えて止め、単に別エージェントへの委譲（「Codex に任せて」等）を求められただけなら現環境の委譲手段（T3 Code の `delegate_task`、Claude Code の `codex:rescue` 等）へ切り替える
- `herdr` コマンドはまずサンドボックス内で実行し（Claude Code は `settings.json` でソケット許可済み）、`PermissionDenied` または `Operation not permitted` で落ちたときだけサンドボックス外で再実行する。詳細な CLI 仕様は `herdr` skill と `herdr --help` に従う

## 手順

### 1. 未決事項を確認し、依頼文をファイルに書く

下の依頼文項目に未決のものが残っていれば、書く前にユーザーへ確認する。エージェント種別は指定がなければ `codex` にする。

一時ディレクトリを `mktemp -d` で作り、作業が分かる `<slug>.md`（例: `pr123-fix.md`）に書き出す（`XXXXXX` の後ろに拡張子を付けると macOS の `mktemp` で置換されないためディレクトリ側で作る）。API キー・トークン・パスワード等の秘匿情報は直書きせず在り処だけ記す。

```bash
tmp="${TMPDIR:-/tmp}"
brief_dir=$(mktemp -d "${tmp%/}/delegate-XXXXXX")
```

```markdown
# <作業の題名>

対象: <PR URL / ブランチ / HEAD SHA>
リポジトリ: <絶対パス>（現在のチェックアウトは切り替えない）

## 作業環境
<既存 worktree を使うか新規作成するか、従うスキル・規約、コマンドの実行方法>

## やること（決定済み）
1. **<項目>**: <場所（file:line と関数名または引用行）>。<変更内容と判断の根拠>。<追加・更新するテスト>

## やらないこと
- <検討して見送った項目と理由>

## 完了条件
- <通すテスト・lint>
- <コミット単位・メッセージ方針>
- push・PR 本文・コメントの編集はしない（ユーザーから明示指示がある場合のみ例外）
- 最後に、コミット一覧・項目ごとの対応・実行したテストと結果・迷った点を日本語で報告する
```

### 2. ペインを分割してエージェントへ依頼を渡す

```bash
~/.claude/skills/delegate-to-pane/scripts/launch-herdr.sh \
  "$brief_dir/<slug>.md" \
  [--name <slug>] \
  [--kind <codex|claude|gemini|...>] \
  [--cwd <作業ディレクトリの絶対パス>] \
  [--direction <right|down>] \
  [-- <エージェント追加引数...>]
```

- 省略時の既定: `--name` は依頼ファイル名、`--kind` は `codex`（`--approve-for-me` 自動付与）、`--cwd` は `$PWD`、`--direction` はペイン縦横比から自動判定（フォーカス維持）
- 別ブランチの既存 worktree 等で作業させる場合は `--cwd` にそのディレクトリを渡す（Codex の `workspace-write` サンドボックス対象を実作業ツリーと一致させるため）。ユーザーの現チェックアウトは切り替えさせず、新規 worktree が要る場合はリポジトリの手順に従わせる
- `--dangerously-bypass-approvals-and-sandbox` や `--dangerously-skip-permissions` 等のサンドボックス・権限バイパスは使わない
- 出力はパイプで切らない（最終行の `pane=... agent=... kind=... cwd=... direction=... status=... file=...` が要約）
- 非ゼロ終了時は開いたペインを勝手に閉じず、次で対処する:
  - `agent_not_ready` / `status=blocked`: 出力された画面末尾（承認ダイアログ等）を確認し、ユーザーに確認してから進める
  - `agent_prompt_stalled` / `timeout`: 依頼が既に届いている可能性があるためそのまま再送せず、`herdr agent get <agent>` と `herdr agent read <agent> --source visible` で状態と入力欄を確かめてから判断する

### 3. 報告して手を離す

完了を待ってポーリングはせず、次を伝えて終える。

- ペイン（`pane_id`・分割方向）とエージェント名・種別
- 依頼文ファイルの絶対パス
- 任せた項目の一覧と、任せていないこと（push 等）
- 残作業（完了報告の確認、差分レビュー、push）
