# T3 Code

## 起動

スレッドで初めて委譲するときは `orchestrator_capabilities` を 1 回呼び、指定のエージェント種別・モデルが使えるか確かめる（使えなければその旨を伝えて止め、別の種別へ勝手に切り替えない）。そのうえで `delegate_task` を呼ぶ。

- `task`: 依頼文ファイルの本文をそのまま入れ、末尾に依頼文ファイルの絶対パスを記録として添える（子は会話の履歴を持たない）
- `title`: 依頼文の `<slug>`
- `target.providerInstanceId`: 既定は `codex`。Claude は `claudeAgent`、Gemini は `antigravity`、Grok は `cursor`。モデルや推論設定はユーザーの指定があるときだけ `target.model` / `target.options` に入れる
- `target.projectId`: 依頼文に書いたパスでは子の作業先は変わらない。対象リポジトリが現在のプロジェクトと違うときは `t3_project_list` で引いた `projectId` を渡す（未登録ならユーザーに確認する）
- `isolation`: 親のチェックアウトでそのまま作業させるなら `shared`（既定）、ブランチや PR を分けるなら `worktree`（親の HEAD コミットから新規に作るため、未コミットの変更は含まれず、既存 worktree も指定できない。必要ならユーザーに確認する）
- `role`: 作業内容に合わせる（`implementation` / `research` / `review` / `test` 等）
- `runtimeMode`・`mode`: 省略する（親の権限を引き継ぎ、非同期で起動する）

返った `taskId` を控え、返った `next` に従う。報告する起動先は子スレッドの `link`（`t3-thread://...`）で、子は右パネルの Subagents タブから人も開いて書き込める（親を Stop すると子も止まる）。

## 完了後

子が完了するとこのスレッドが自動で起こされる。`task_status` で `workState` が `result_available` かを確かめ、`latestTerminalStatus`（`completed` 以外は失敗・中断として扱う）と `summary` から項目ごとの対応状況を報告する。子がファイルを変更していれば差分レビューに進む（`isolation: "worktree"` なら子の worktree の差分を見る）。

## 状況の確認

`t3_thread_list`（`includeSubagents: true`）の結果を `parentThreadId` が現在のスレッドのものに絞り、作業中のものは `t3_thread_read` で進み具合を確かめる。質問待ちは `t3_pending_request`（`action: "list"` / `"read"`、`threadId` に子スレッド）で内容を読む。承認待ちはこれに出ないため、子スレッドで承認するようユーザーに伝える。`task_status` は完了で起こされた後にだけ読む（作業中に呼ばない）。
