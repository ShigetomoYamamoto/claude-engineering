---
name: git-workflow
description: Git workflow reference for commits, branching, and PRs. Covers Conventional Commits format, branch naming conventions, and PR description templates. Use when committing, naming a work branch, or writing a PR.
---

# Git Workflow Reference

## Conventional Commits

### Format

```
<type>: <description>

<optional body>
```

### Type table

| type | When to use |
|------|-------------|
| `feat` | 新機能の追加 |
| `fix` | バグ修正 |
| `refactor` | 機能変更を伴わないコード改善 |
| `docs` | ドキュメントのみの変更 |
| `test` | テストの追加・修正 |
| `chore` | ビルド設定・依存関係などの雑務 |
| `perf` | パフォーマンス改善 |
| `ci` | CI/CD 設定の変更 |
| `build` | ビルドシステム・外部依存の変更 |
| `style` | フォーマットなど、コードの意味に影響しない変更 |
| `revert` | 以前のコミットの取り消し |

### Rules

- description は**日本語**で「何をしたか」を端的に記述（50文字以内目安）
- 変更の背景や理由が非自明な場合は body に補足する
- Co-Authored-By 行は追加しない（Claude Code 既定では付与されるため、各マシンの settings の `attribution` で無効にする。未設定のマシンでは手動で外す）
- Write the commit message to a file and use `git commit -F <file>` (the deny rule for `--no-verify` also matches an inline message that contains that text)

### Example

```
fix: 倉庫番ゲームで岩にキャラが重なる問題を修正

プレイヤーと岩の衝突判定が移動後の座標で行われていなかったため、
同一セルに重複配置されるケースを修正。
```

---

## Branch Naming

### Prefix table

| 目的 | Prefix | 説明 | Example |
|------|--------|------|---------|
| 新規追加 | `feature` | 新しい機能や画面の追加 | `feature/employee_csv_export_20251202` |
| 変更 | `update` | 既存機能の仕様変更・改善 | `update/salary_calculation_logic_20251202` |
| 修正 | `fix` | バグ修正・不具合対応 | `fix/night_shift_attendance_display_20251202` |
| 削除 | `remove` | 機能や要素の削除・非表示 | `remove/parent_company_alcohol_check_20251202` |
| リファクタリング | `refactor` | コード品質改善（機能変更なし） | `refactor/dashboard_service_20251202` |
| 緊急修正 | `hotfix` | 本番環境の緊急対応 | `hotfix/login_error_20251202` |

### Naming rules

1. Prefix は上記対応表に従う
2. 目的部分はスネークケース（snake_case）
3. 日付は YYYYMMDD 形式で末尾に付与
4. Format: `{prefix}/{summary}_{date}`

### AI judgment guide (when purpose is unclear)

- 「〜を追加する」「新しい〜を作る」→ `feature`
- 「〜を変更する」「〜を改善する」（バグ以外）→ `update`
- 「〜が動かない」「エラーが出る」「〜のバグ」→ `fix`
- 「〜を削除する」「〜を非表示にする」→ `remove`
- 「コードを整理」「リファクタリング」（機能変更なし）→ `refactor`
- 「緊急」「本番で〜」「至急対応」→ `hotfix`

---

## Pull Request

Base: the repository's default branch on GitHub, so leave `--base` out unless the person names another one.

Write the description in Japanese with these sections, in this order.

```markdown
## 承認が要る文書の変更
<要件定義書・基本設計書が変わったか。`bash scripts/check.sh` の出力>

## 変わること
- <利用者から見て何がどう変わるか、なぜか>

## 基準ごとの結果
| 番号 | 基準 | 結果 | 確かめ方 |
|---|---|---|---|
| S1-AC1 | <基準の文> | OK / NG | <テスト名や手順> |

## 動く物の触り方
1. 起動: <命令>
2. 開く場所: <URL や画面>
3. 試すこと: <操作と、期待する結果>

## 確かめられなかったこと
- <確かめていない点と理由。なければ「なし」>
```

- 承認が要る文書の変更: 先頭に置く。変わっていれば、どこがどう変わったかを1〜2行で足し、承認を頼む。
- 変わること: 差分の一覧ではなく、読む人に分かる言葉で書く。
- 基準ごとの結果: 基準の番号は文書のものをそのまま使う。実際に動かした結果だけを書く。CI がなければ、そう書く。
- 動く物の触り方: 人はコードを見ない。この手順だけで試せるように書く。
- 確かめられなかったこと: 隠さず書く。
