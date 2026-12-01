---
name: resume-session
description: "過去の Claude Code / Codex セッションを PR番号・チケット番号・キーワードで検索し、Herdr 内ならペインをスプリットして横で再開する（claude --resume / codex resume）。「〇〇をやっていたセッションある？」「前のセッションに移動したい」「あのセッションを横で開いて」「過去セッションを探して開き直して」「resume-session」等で使用。Herdr 外では検索結果と再開コマンドを伝えるだけにする。対象外: 今のセッションを引き継ぐ（session-handoff）、セッション全体の振り返り（review-sessions）。"
---

# 過去セッションを探して横で開き直す

## 手順

1. ユーザーの言葉から検索語を決める。PR URL なら PR 番号、Jira ならチケットキー（`PROJ-123`）のように、そのセッションにしか出ない語を選ぶ。一般的な語は複数並べて AND で絞る
2. 検索する（サンドボックス内で動く。10 秒前後かかる）:
   ```bash
   ~/.claude/skills/resume-session/scripts/search-sessions.sh <語> [<語>...]
   ```
   既定は今の cwd のプロジェクト、直近 60 日。0 件なら `--all`（全プロジェクト）、`--days 180` の順に広げる。出力は TSV で、列は `tool id modified prompt_hits user_hits cwd first_prompt`
3. 本命を決める。上から順に並んでいるが、機械的に 1 位を選ばず列を読んで判断する
   - `prompt_hits`: ユーザーが打った発言に語が出た回数。最も強い根拠
   - `user_hits`: ツール結果やサブエージェントの報告も含む回数。依頼が別セッションからの委譲で始まったセッションは `prompt_hits` が 0 でもここが大きい
   - `first_prompt` と `modified` で、その語を扱うために始めたセッションか、たまたま触れただけかを見分ける
   - 本命が 1 件に絞れたら確認せず次へ進む。拮抗していれば上位 3〜5 件を「ツール・ID・最終更新・最初の発言」で示し、選んでもらう
4. 開く
   - `test "${HERDR_ENV:-}" = 1` が成り立てば、サンドボックス外で実行する（Herdr のソケットはサンドボックス内から開けない）:
     ```bash
     ~/.claude/skills/resume-session/scripts/open-in-herdr.sh --tool <claude|codex> --id <id> --cwd <検索結果の cwd>
     ```
     ユーザーが向きを指定したら `--direction right|down` を付ける。既定は横長なら右、縦長なら下に分割し、新しいペインにフォーカスを移す
   - Herdr 外なら開かず、再開コマンド（`claude --resume <id>` / `codex resume <id>`、cwd が違えば `cd <cwd> && ` を前に付ける）を伝える
5. 出力末尾の画面で、再開したセッションが表示されたか確かめて報告する。どのツールのどのセッションか、何をしていたセッションかを 1〜2 文で添える

## 注意

- `--cwd` には検索結果の cwd を渡す。`claude --resume` は別のディレクトリで実行すると見つからない
- 呼び出し元のセッション自身と、Codex のサブエージェント（guardian レビューや並列レビュアー）は検索結果から除いている
