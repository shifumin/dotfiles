# T3 Code

## 起動

スレッドで初めて委譲するときは `orchestrator_capabilities` を 1 回呼び、指定のエージェント種別・モデルが使えるか確かめる（使えなければその旨を伝えて止め、別の種別へ勝手に切り替えない）。そのうえで `delegate_task` を呼ぶ。

- `task`: 依頼文ファイルの本文をそのまま入れ、末尾に依頼文ファイルの絶対パスを記録として添える（子は会話の履歴を持たない）
- `title`: 依頼文の `<slug>`
- `target.providerInstanceId`: 既定は `codex`。Claude は `claudeAgent`、Gemini は `antigravity`、Grok は `cursor`。モデルや推論設定はユーザーの指定があるときだけ `target.model` / `target.options` に入れる
- `isolation`: 親のチェックアウトでそのまま作業させるなら `shared`（既定）、ブランチや PR を分けるなら `worktree`（親の HEAD コミットから作るため、未コミットの変更は含まれない。必要なら先にユーザーへ確認する）
- `role`: 作業内容に合わせる（`implementation` / `research` / `review` / `test` 等）
- `runtimeMode`・`mode`: 省略する（親の権限を引き継ぎ、非同期で起動する）

返った `taskId` を控え、報告する起動先は子スレッドの `link`（`t3-thread://...`）にする。

## 完了後

子が完了するとこのスレッドが自動で起こされる。`task_status` で `summary` を読み、項目ごとの対応状況を報告して差分レビューに進む（`isolation: "worktree"` なら子の worktree の差分を見る）。

## 状況の確認

`t3_thread_list`（`includeSubagents: true`）で子スレッドの状態を洗い出し、作業中のものは `t3_thread_read` で進み具合を確かめる。`task_status` は完了で起こされた後にだけ読む（作業中に呼ばない）。
