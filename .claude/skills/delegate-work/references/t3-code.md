# T3 Code

既定は通常スレッド（`t3_thread_launch`）で起動する。左のサイドバーに並び、人も開いて書き込める。完了は子が `t3_thread_send` で親へ報告して知らせる（子側の許可は全体指示書の **T3 Code** 項目）。「サブで」と言われたときだけ「サブエージェントで起動する場合」に従う。

## 起動

1. スレッドで初めて委譲するときは `orchestrator_capabilities` を 1 回呼び、指定のエージェント種別・モデルが使えるか確かめる（使えなければその旨を伝えて止め、別の種別へ勝手に切り替えない）
2. `t3_thread_list` の `currentThreadId` と結果の `link`（`t3-thread://v2/<environmentId>/...`）から、現在のスレッドの `threadId`・`environmentId`・タイトルを控える
3. 依頼文の「完了条件」の末尾に次を足す:
   ```markdown
   - 最後に t3-code MCP の `t3_thread_send` で、親スレッド（threadId `<現在の threadId>`）へ `mode: "queue"` で上の報告を送る。送れなければ、その理由をこのスレッドで返答する
   ```
4. `t3_thread_launch` を呼ぶ:
   - `message`: 依頼文の本文をそのまま入れ、末尾に依頼文ファイルの絶対パスを記録として添える（子は会話の履歴を持たない）
   - `title`: 依頼文の `<slug>`
   - `modelSelection`: `{ instanceId, model }`。`instanceId` の既定は `codex`（Claude は `claudeAgent`、Gemini は `antigravity`、Grok は `cursor`）。`model` はユーザーの指定がなければ `orchestrator_capabilities` で該当 provider の先頭に出たもの
   - `delegatedFrom`: 手順 2 で控えた `{ environmentId, threadId, title }`
   - `projectId`: 依頼文に書いたパスでは子の作業先は変わらない。対象リポジトリが現在のプロジェクトと違うときは `t3_project_list` で引いた `projectId` を渡す（未登録ならユーザーに確認する）
   - `workspaceStrategy`: 省略でプロジェクトのチェックアウト。ブランチや PR を分けるなら `{ type: "worktree", baseRef, startFromOrigin }`、既存 worktree なら `{ type: "existing_worktree", worktreePath }`（未コミットの変更は新規 worktree へ持ち込まれない）
   - `runtimeMode`: 省略する（親の権限を引き継ぐ）

報告する起動先は返った `link`。返った `threadId` を控える。

## 完了後

子の報告が `[T3 Code: the agent in T3 thread "<threadId>" sent this message, not the user.]` 付きで届き、このスレッドが起こされる。報告は依頼の結果として扱い、`t3_thread_read` で子の最終返答と食い違いがないか確かめてから、項目ごとの対応状況を報告する。子がファイルを変更していれば差分レビューに進む。

## 状況の確認

控えた `threadId` ごとに `t3_thread_read` で `status`（`running` / `completed` / `failed` 等）と最新の返答を確かめる。控えを失った（`/compact` 後等）ときは、`t3_thread_list` の `createdBy: "agent"` のスレッドを `t3_thread_read` し、最初のメッセージの `senderThreadId` が現在のスレッドのものを選ぶ。`pendingRequestCount` が 1 以上なら `t3_pending_request`（`action: "list"` / `"read"`、`threadId` に子）で質問を読む。承認待ちはこれに出ないため、子スレッドで承認するようユーザーに伝える。完了しているのに報告が届いていなければ、最終返答を読んで報告する。

## サブエージェントで起動する場合

`delegate_task` を使う。完了で親が自動で起こされるため、依頼文に報告送信の条件は足さない。子は右パネルの Subagents タブに出て、親を Stop すると子も止まる。

- `task`・`title`・`target.providerInstanceId`・`target.projectId`: 上の `message`・`title`・`instanceId`・`projectId` と同じ考え方で入れる（モデルや推論設定は指定があるときだけ `target.model` / `target.options`）
- `isolation`: 親のチェックアウトなら `shared`（既定）、ブランチや PR を分けるなら `worktree`（親の HEAD から新規に作り、既存 worktree は指定できない）
- `role`: 作業内容に合わせる（`implementation` / `research` / `review` / `test` 等）。`runtimeMode`・`mode` は省略する
- 返った `taskId` を控え、返った `next` に従う
- 完了で起こされたら `task_status` で `workState` が `result_available` かを確かめ、`latestTerminalStatus`（`completed` 以外は失敗・中断）と `summary` から報告する
- 状況の確認は `t3_thread_list`（`includeSubagents: true`）を `parentThreadId` が現在のスレッドのものに絞る。`task_status` は完了で起こされた後にだけ読む
