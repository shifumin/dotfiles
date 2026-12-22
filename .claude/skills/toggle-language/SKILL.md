---
name: toggle-language
description: "Claude Code のペルソナ（Output Style）を全プロジェクト一括で ON/OFF トグルする。「outputStyleトグル」「ペルソナ切り替え/オフ/オン」「キャラ設定をオフ」「素のClaude Codeに戻して」「toggle language」等で使用。language キー（応答言語）は変更しない。"
---

# Output Style トグル

`~/.claude/settings.json` の `outputStyle` キーを外す／戻すことで、全プロジェクトのペルソナを切り替える。実行中の Claude Code セッションにも次のメッセージから反映される。

1 つのプロジェクトだけ変えたい場合は、組み込みの `/output-style <スタイル名>` を案内する（保存先はそのプロジェクトの `.claude/settings.local.json`）。プロジェクト側に `outputStyle` があるとそちらが優先され、このトグルは効かない。

## 手順

1. 同梱スクリプトを実行する:
   ```bash
   bash <SKILL_DIR>/scripts/toggle.sh
   ```
2. 標準出力に応じて報告する。`ERROR:` のときは exit 1 で終わり、`settings.json` は変更されていない:

| 出力 | 対応 |
|---|---|
| `TOGGLED: OFF (backup: {value})` | `{value}` を OFF にし、次のメッセージから素の Claude Code に戻ると伝える |
| `TOGGLED: ON (restored: {value})` | `{value}` を ON に戻し、次のメッセージから反映されると伝える |
| `ERROR: NOT_WRITABLE ({path})` | Claude Code の Bash サンドボックス内では書き込めないため、サンドボックス外で再実行する。外でも出る場合は `{path}` の権限を確認するよう案内 |
| `ERROR: NO_BACKUP` | すでに OFF で、戻す値の記録もないと伝える。ON にしたい場合は `~/.claude/settings.json` に `"outputStyle": "<スタイル名>"` を追加するよう案内 |
| `ERROR: INVALID_JSON ({path})` | 標準エラーの `jq` の出力を添えて、JSON の修正を案内 |
| `ERROR: SETTINGS_NOT_FOUND` / `NOT_READABLE` / `JQ_NOT_FOUND` | 設定ファイルの有無／読み取り権限／`jq` のインストールを確認するよう案内 |
| 上記以外の失敗 | 標準エラーの内容をそのまま伝える |
