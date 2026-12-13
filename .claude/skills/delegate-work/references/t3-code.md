# T3 Code

既定は通常スレッド（`t3_thread_launch`）で起動する（本スキルの起動を通常スレッド作成へのユーザー承認として扱う）。左サイドバーに並び人も書き込め、質問や完了は子が `t3_thread_send` で親へ知らせる（子側の送信許可は全体指示書の **T3 Code** 項目）。「サブで」「サブエージェントで」と明示されたときだけ末尾の「サブエージェント起動」に従う。

## 起動

1. スレッドで初めて委譲するときは `orchestrator_capabilities` を 1 回呼び、指定のエージェント種別（有効かつ利用可能モデルあり）・モデルが使えるか確かめる（使えなければその旨を伝えて止め、別の種別へ勝手に切り替えない）
2. 現在のスレッドの `threadId`・`environmentId`・タイトルを控える（`t3_thread_list` の `currentThreadId`、または先頭ページになければ `orchestrator_capabilities` の `parentThreadId` を `t3_thread_read` して `thread.title` と `thread.link`［`t3-thread://v2/<environmentId>/<threadId>`］から取得）
3. 依頼文ファイルの「完了条件」末尾に次を追記する:
   ```markdown
   - 前提の矛盾や結果が大きく変わる未決の設計判断で確認が必要になったら、このスレッドで聞く（選択式の質問ツールを使う場合を含む）前に、t3-code MCP の `t3_thread_send`（未宣言ならツール検索で読み込む）で親スレッド（threadId `<現在の threadId>`）へ `mode: "queue"` で確認待ちの要点（回答はこのスレッドで直接待つ旨）を短く送る
   - 最後に t3-code MCP の `t3_thread_send`（未宣言ならツール検索で読み込む）で、親スレッド（threadId `<現在の threadId>`）へ `mode: "queue"` で上の報告を送る。送れなければ、その理由をこのスレッドで返答する
   ```
4. `t3_thread_launch` を呼ぶ:
   - `title`: 依頼文の `<作業の題名>`（短い日本語の主題。接頭辞や時刻は付けない）
   - `message`: 依頼文の全文を入れ、末尾に `依頼文ファイル: <絶対パス>` を添える（子は会話履歴を持たない）
   - `modelSelection`: `{ instanceId, model }`（推論設定等の指定時のみ `options` を追加）。`instanceId` の既定は `codex`（Claude は `claudeAgent`、Gemini は `antigravity`、Grok は `cursor`）。`model` 未指定時は `orchestrator_capabilities` で該当 provider の先頭モデルを選ぶ（`cursor` で Grok 指定時は `"default"`［Auto］を除いた先頭の `grok-*` を選ぶ）
   - `delegatedFrom`: 手順 2 で控えた `{ environmentId, threadId, title }`
   - `projectId`: 対象リポジトリが現在のプロジェクトと違うときだけ `t3_project_list` で引いた `id` を渡す（依頼文のパスだけでは子の作業先は切り替わらない。未登録ならユーザーに確認する）
   - `workspaceStrategy`:
     - プロジェクトルートのチェックアウトで作業させる: 省略（親自身が worktree 上にいても、省略すると親の worktree ではなくプロジェクトルートになる）
     - 親と同じ worktree または既存の別 worktree で作業させる: `{ type: "existing_worktree", worktreePath }`（親が worktree 上か不明なら `t3_worktree_status` で確認）
     - ブランチや PR を分けて新規 worktree で作業させる: `{ type: "worktree", baseRef, startFromOrigin }`（未コミット変更は持ち込まれない。依頼文の `作業ツリー` は「起動時の作業ディレクトリ」とする）
   - `notifyOnCompletion`: `true`（子の最初の実行が質問で止まったとき等にも親が一度起こされるため、質問前の `t3_thread_send` 送り忘れに気づける）
   - `runtimeMode`: 省略する（親の権限を引き継ぐ）

返った `threadId` を控え、報告する起動先には返った `link` をそのまま記載する。

## 既存の担当先への追加依頼

- 新しく起動する前に、同じ対象（ファイル・記事・PR・ブランチ）をこのセッションから任せた通常スレッドがないか確かめる（控えを失っていれば下の「状況の確認」で探す）
- 担当スレッドがあれば新しいスレッドは立てず（編集の衝突を防ぐため）、先に `t3_thread_read` で最新状態とユーザーとの直接やりとりを確認して現地での決定と矛盾しないようにしたうえで、追加修正・レビューともそのスレッドへ `t3_thread_send` で送る（次の作業として積む既定は `mode: "queue"`［待機中なら即開始］、実行中作業の軌道修正のみ `mode: "steer"`。「初見の目で見てほしい」ときだけ新規スレッドを立てる）
- `message` は依頼文と同じ項目（`やること`・`やらないこと`・起動手順 3 の親への連絡条件を含めた `完了条件`）にし、背景・作業環境は差分だけ書いて末尾に `依頼文ファイル: <絶対パス>` を添える
- 報告する送り先は返った `link`（そのまま記載）。状況の確認と完了後の扱いは新規起動と同じにする（`delegate_task` で起動したサブエージェントには `t3_thread_send` を使わず、新規に `delegate_task` を呼ぶ）

## 完了後

子の `t3_thread_send`（`[T3 Code: the agent in T3 thread "<threadId>" sent this message, not the user.]` 付き）または初回実行終了の通知（`notifyOnCompletion`）でこのスレッドが起こされる。まず `t3_thread_read` で子の最新状態を確かめる（既に案内済みの質問待ちや、ユーザーが子スレッドで直接回答して続行・解決済みなら重複して反応しない）。

- **質問・確認待ち**: 勝手に答えず、回答の中継もしない。子の `link` と確認の要点だけ伝え、子スレッドで直接回答してもらう（ユーザーが親スレッドで回答の代行を明示したときだけ、未回答を確かめたうえで子へ送る）
- **完了報告**: 依頼の結果として扱い、子の最終返答と食い違いがないか確かめてから項目ごとの対応状況を報告する。子がファイルを変更していれば差分レビューに進み（別 worktree の場合は `thread.worktreePath` の差分を見る）、一連の作業（commit・push 等）まで完了したら必要に応じて子スレッドを `t3_thread_organize`（`action: "settle"`）で畳む

## 状況の確認

- 控えた `threadId` ごとに `t3_thread_read` で `thread.status`（`running` / `waiting` / `completed` / `failed` / `interrupted` 等）と最新の返答を確かめる
- 控えを失った（`/compact` 後等）ときは、`t3_thread_list`（別プロジェクトを含む可能性があれば `allProjects: true`）から `createdBy: "agent"` のスレッドを取り、`t3_thread_read`（`afterPosition: -1, limit: 1` で先頭メッセージを取得）の `senderThreadId` が現在のスレッドと一致するものを選ぶ
- `thread.pendingRequestCount` が 1 以上なら `t3_pending_request` で `action: "list"` → 返った `requestId` で `action: "read"`（いずれも `threadId` に子を指定）の順に質問を読む。`status` が `"waiting"` で `pendingRequestCount` が `0` なら権限承認待ちのため、子スレッドで承認するようユーザーに伝える
- `completed` なのに報告が届いていなければ、子の最終返答を読んで報告する

## サブエージェント起動

`delegate_task` を使う。完了で親が自動で起こされるため、依頼文に `t3_thread_send` の条件は足さない（子は右パネルの Subagents タブに出て、親を Stop すると子も止まる）。

- `task`・`title`・`target.providerInstanceId`・`target.projectId`: 通常スレッドの `message`・`title`・`instanceId`・`projectId` と同じ（モデル・推論設定は指定時のみ `target.model` / `target.options` を渡し、`cursor` で Grok 指定時は `target.model` に先頭の `grok-*` を明示する）
- `isolation`: 親と同じチェックアウト（親が worktree 上ならその worktree）は `shared`（既定）、新規 worktree で分けるなら `worktree`（親の HEAD から作成。既存別 worktree は指定不可）
- `role`: 作業内容に合わせる（`implementation` / `research` / `review` / `test` 等）。`runtimeMode`・`mode` は省略する
- 返った `taskId` を控え、返った `next` に従う（報告する起動先は子スレッドの `link` をそのまま記載）
- 完了で起こされたら `task_status` で `workState` が `result_available` かを確かめ、`latestTerminalStatus`（`completed` 以外は失敗・中断）と `summary` から報告する
- 状況の確認で控えがなければ `t3_thread_list`（`includeSubagents: true`、必要に応じ `allProjects: true`）を `parentThreadId` が現在のスレッドのものに絞り、進捗と質問・承認待ちは上の「状況の確認」と同じ手順で確かめる（`task_status` は完了で起こされた後にだけ読む）
