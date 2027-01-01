#!/usr/bin/env bash
# 検査の入口。手元でも CI でも `bash scripts/check.sh` だけを実行する。
# 使い方: このファイルを scripts/check.sh に置き、run_checks の中身をプロジェクトの命令に書き換える。
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

# 1つでも失敗したら、そこで止まって失敗で終わる。1行に1つの命令を書き、&& や || でつながない。
run_checks() {
  echo "検査の命令がまだ書かれていません。scripts/check.sh の run_checks を書き換えてください。" >&2
  exit 1
  # 例:
  # npm run lint
  # npm run typecheck
  # npm test
  # npm run test:integration
}

# 承認が要る文書が、この変更で変わったかを知らせる。変わっていたら PR の先頭に書く。
report_approved_docs() {
  local base="${BASE_REF:-}" ref from changed
  if [ -z "$base" ]; then
    for ref in origin/HEAD origin/develop origin/main develop main; do # origin/HEAD は GitHub の既定ブランチ
      if git rev-parse --verify --quiet "$ref^{commit}" >/dev/null; then base="$ref"; break; fi
    done
  fi
  if [ -z "$base" ] || ! from="$(git merge-base "$base" HEAD)"; then
    echo "比べる元のブランチが見つからず、要件定義書と基本設計書の変更を確かめられません。BASE_REF を指定してください。" >&2
    exit 1
  fi
  # ここは set -e が効かないので、失敗を自分で見る（失敗を「変わっていません」にしない）
  if ! changed="$(
    git -c core.quotepath=off diff --name-only --no-renames "$from" -- docs/requirements.md docs/basic-design &&
      git -c core.quotepath=off ls-files --others --exclude-standard -- docs/requirements.md docs/basic-design
  )"; then
    echo "要件定義書と基本設計書の変更を確かめられません。上の git のエラーを直してください。" >&2
    exit 1
  fi
  if [ -n "$changed" ]; then
    echo "【要確認】要件定義書か基本設計書が変わっています。PR の先頭に書き、承認をもらってください。"
    printf '%s\n' "$changed" | sed 's/^/- /'
  else
    echo "要件定義書と基本設計書は変わっていません。"
  fi
}

report="$(report_approved_docs)"
printf '%s\n' "$report"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then printf '%s\n' "$report" >>"$GITHUB_STEP_SUMMARY"; fi

run_checks
echo "検査はすべて通りました。"
