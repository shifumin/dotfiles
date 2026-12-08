---
name: gmail
description: "Gmailのメール検索・本文取得・迷惑メール削除・単一カテゴリ整理・ラベル変更を行う。「メール検索」「〜からのメール」「未読確認」「請求書メール探して」「迷惑メール確認/削除」「Social/プロモーションタブ整理」等で使用。複数カテゴリ一括整理は cleanup-inbox-mail が優先。"
---

# Gmail操作

`gws` をラップする `scripts/gmail.py`（`<base>` は本 `SKILL.md` があるディレクトリの絶対パス）で Gmail の検索・詳細取得・スパム削除・ラベル変更を行う。

- **境界**: 複数カテゴリの一括整理（迷惑メール＋購入・ソーシャル・プロモーション等）は `cleanup-inbox-mail` を使う。完全削除（expunge）と添付ファイル保存は未対応（スパム削除はゴミ箱移動止まり）
- **件数確認 vs 操作実行**: 変更を指示する動詞（「削除して」「整理して」「アーカイブして」「消して」「ラベルを付けて」等）が無く、件数・状況を尋ねる疑問形または判別不能な発話は **件数確認のみ**（安全側）として扱い、確認質問を出さず一覧表示で終了する
- **変更前の全件表示と同意**: `trash` / `modify` の前には必ず対象全件をテーブル表示し（`〜等` での省略禁止）、**ユーザーの明示的な同意** を得てから同意された ID のみ実行する

## 1. メール検索

```bash
python3 -B "<base>/scripts/gmail.py" search --query '<クエリ>' --max <N> [--labels]
```

- **クエリ変換の固有基準**:
  - 固有名詞の「〜からのメール」は部分一致の `from:<語幹>` を既定にする（ドメイン明示時のみ `from:example.co.jp`）
  - 相対期間: 「最近」「先月」→ `newer_than:1m`、「最新」「直近」「今週」→ `newer_than:7d`
- **`--max` 既定**: 検索 `20` / バッチ操作 `50` / 「全件・全部見たい」`200` / 件数明示時は明示値

## 2. メール詳細取得

本文が必要なメールだけ `get` で取得する（一覧への概要補足は `--max-body 500`、全文は省略）:

```bash
python3 -B "<base>/scripts/gmail.py" get "<message_id>" [--max-body 0]
```

## 3. バッチ操作（スパム管理・カテゴリ整理・汎用ラベル操作）

| 操作 | クエリ | 実行コマンド |
|---|---|---|
| スパム管理 | `in:spam` | `trash <id1> <id2> ...` |
| 単一カテゴリ整理（Social / Promotions / Updates / Forums / Purchases） | `category:<name> is:unread` | `modify --ids ... --remove INBOX --remove UNREAD --operation-name "アーカイブして既読に"` |
| 汎用ラベル操作 | `<任意クエリ>` | `modify --ids ... [--add <LABEL>] [--remove <LABEL>]`（システム ID とユーザーラベル表示名の両方を受け付ける。一覧確認は `labels` サブコマンド） |

1. **一覧表示**:
   ```bash
   python3 -B "<base>/scripts/gmail.py" search --query '<クエリ>' --max 50 --format table --heading '<見出し>'
   ```
   - 0 件時はスクリプトの出力のみ伝えて終了する（確認質問なし）
   - **件数確認モード**: 出力テーブルをそのまま表示して終了する（見出しはユーザー発話の語彙を優先）
   - **操作実行モード**: 全件テーブルを省略せず表示し、「これらのメール（N件）を<操作名>しますか？」と確認する
2. **実行（明示同意後のみ）**:
   ```bash
   python3 -B "<base>/scripts/gmail.py" trash <id1> <id2> ...
   python3 -B "<base>/scripts/gmail.py" modify --ids <id1> <id2> ... --remove INBOX --remove UNREAD --operation-name "アーカイブして既読に"
   ```

## 認証エラー時

認証エラー（`AUTH_ERROR` / exit 2：401 `Failed to get token` や 403 `insufficientPermissions`）が発生した場合、**エージェントは再認証コマンドを自動実行せず**、ユーザーへ以下の手順を提示して実行してもらう（対話ブラウザ OAuth が必要なため）。

```bash
gws auth logout
gws auth login --scopes https://www.googleapis.com/auth/spreadsheets,https://www.googleapis.com/auth/gmail.modify,https://www.googleapis.com/auth/calendar,https://www.googleapis.com/auth/drive
```

- `gws auth login -s gmail` のような部分スコープ指定は他サービス（calendar / drive / spreadsheets）のスコープを上書きし、以後それらが 403 になるため禁止
- `gws auth logout` を挟まず再ログインすると、`gws auth status` が `token_valid: true` を返しても実 API が 403 のまま残る stale token 現象が起きる
- 読み取り専用の認証状態確認（403 解消判定には使わない）: `python3 -B "<base>/scripts/gmail.py" auth-status`
