#!/bin/sh
# claude-engineering:guard v1
# Git-native guard (see git-hooks/README.md). install.py copies this file, byte for byte, to
# <git common dir>/hooks/{pre-commit,pre-merge-commit,prepare-commit-msg,pre-push}; the hook name is basename "$0".
# It acts ONLY when CLAUDECODE=1 (Claude Code sets it in the shells it spawns): a human's
# terminal is never affected. It blocks
#   pre-commit, pre-merge-commit : a commit on a protected branch (detached HEAD and the first commit of an unborn HEAD pass)
#   pre-commit                   : a commit, on any branch, that adds a secret (by file name or by the shape of an added value)
#   prepare-commit-msg           : both again, because `-n` / `--no-verify`, in any spelling, skips the two hooks above but not this one
#   pre-push                     : any push whose remote ref is refs/heads/<protected> (update, force, delete)
# Protected branches: `git config claudeguard.protectedBranches` (space-separated shell globs;
# unset = default list below, empty = disabled). Fail-safe: an unexpected error in THIS script
# warns on stderr and exits 0; it never blocks by accident.

[ "${CLAUDECODE:-}" = 1 ] || exit 0

set -f # $pats is expanded unquoted below: never glob it against the filesystem
hook=${0##*/}
# "<name>/*" also covers branches such as release/1.0.
DEFAULT_PROTECTED='main main/* master master/* develop develop/* development development/*
 staging staging/* release release/* production production/* prod prod/* trunk trunk/*'

# Secret files, matched on the base name, ignoring case ("?: git quotes unusual names).
SECRET_NAMES='(^"?|/)(\.env(\..+)?|\.dev\.vars(\..+)?|.+\.env|.+\.(key|p12|pfx|pkcs12|jks|keystore|ppk|secret|kubeconfig|tfvars)|id_(rsa|dsa|ecdsa|ed25519)|kubeconfig|\.(netrc|pypirc|git-credentials|dockercfg)|credentials|(credentials|secrets?)\.(json|ya?ml|toml|ini|csv|txt|properties)|.*service-account.*\.json|[^/]*(private|secret|service|api|gcp)[^/]*[-_]key\.json|terraform\.tfstate(\..+)?)"?$'
# Exempt from the NAME check only (values are still scanned): samples, and files projects normally commit.
SAMPLE_NAMES='(\.(example|sample|template|dist)|(^"?|/)\.env\.(development|test)|\.d\.ts)"?$'
# Secret values: shapes that are rarely anything else.
SECRET_VALUES='(^|[^A-Za-z0-9_])(sk-[A-Za-z0-9]{20,}|sk-(ant|proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|[sr]k_live_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}|glpat-[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{36}|(AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}|xox[abeoprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})|-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY|_authToken[[:space:]]*=[[:space:]]*[A-Za-z0-9_-]{10,}'
# A quoted value given to a password-like name: printable ASCII, 12 or more, and it must hold a digit
# (message ids and placeholders have none). A value that starts with / or http(s):// is a route or URL: dropped.
ASSIGNMENT='(API_?KEY|SECRET(_KEY)?|PASSWORD|PASSWD)["'\'']?[[:space:]]*[:=][[:space:]]*["'\''][!#%&(-;=?-z|~]{12,}["'\'']'

warn() { echo "[claudeguard] 警告: ガード処理で想定外のエラー ($1)。ブロックせず続行します。" >&2; }

load_patterns() { # exit status of `git config --get`: 0 = value (may be empty), 1 = unset, other = error
  pats=$(git config --get claudeguard.protectedBranches 2>/dev/null)
  case $? in 0) ;; 1) pats=$DEFAULT_PROTECTED ;; *) warn config; exit 0 ;; esac
}

protected() { # $1 = short branch name
  for p in $pats; do
    case $1 in $p) return 0 ;; esac
  done
  return 1
}

block() { # $1 = the branch or ref that must not be updated
  cat >&2 <<EOF
[claudeguard] 保護ブランチの更新を止めました ($hook): $1
理由: AI エージェントが保護ブランチを直接更新するのを防ぐため (CLAUDECODE=1 のときだけ有効)。
対処: 作業ブランチを作成し (例: git switch -c <prefix>/<summary>_YYYYMMDD)、そこで作業して PR 経由で取り込んでください。
      マージや cherry-pick の途中なら、先に取り消します (例: git merge --abort、git cherry-pick --abort)。
EOF
  exit 1
}

check_branch() {
  # full ref, not --short: with a tag of the same name, --short prints "heads/main" and the match would be missed
  ref=$(git symbolic-ref --quiet HEAD 2>/dev/null) || { [ $? -eq 1 ] && return; warn symbolic-ref; exit 0; } # detached: allow
  br=${ref#refs/heads/}
  git rev-parse --verify --quiet HEAD >/dev/null 2>&1 || { [ $? -eq 1 ] && return; warn rev-parse; exit 0; } # unborn: allow
  load_patterns
  protected "$br" && block "$br"
}

# What this commit would add. git points GIT_INDEX_FILE at the right index, so `commit -a` and `commit <file>` are covered.
# No program named in the repository's config or attributes is started (external diff, textconv, fsmonitor, fetching).
staged() {
  GIT_NO_LAZY_FETCH=1 git --literal-pathspecs -c core.fsmonitor=false -c core.quotepath=off diff --cached \
    --no-ext-diff --no-textconv --no-color --no-renames --ignore-submodules --diff-filter=d "$@" 2>/dev/null
}

has_value() { # stdin = a diff. The leading + goes first, so that a value can start its line.
  lines=$(LC_ALL=C sed -n 's/^+//p')
  printf '%s\n' "$lines" | LC_ALL=C grep -aqE "$SECRET_VALUES" && return 0
  printf '%s\n' "$lines" | LC_ALL=C grep -aoE "$ASSIGNMENT" | LC_ALL=C grep -avE "[\"'](/|https?://)" | LC_ALL=C grep -q '[0-9]'
}

findings() { # $1 = what to compare the index with (empty = HEAD); prints one line per finding
  names=$(staged --name-only $1) || { warn diff; return; }
  [ -n "$names" ] || return
  printf '%s\n' "$names" | LC_ALL=C grep -aiE "$SECRET_NAMES" | LC_ALL=C grep -aivE "$SAMPLE_NAMES" | sed 's/$/ (ファイル名)/'
  added=$(staged -U0 $1) || warn diff # no return: a name found above still blocks
  printf '%s\n' "$added" | has_value || return 0
  # Which files? Never print the value itself. -G narrows the candidates (one git call per file is slow).
  in_files=$(staged --name-only -G"$SECRET_VALUES|$ASSIGNMENT" $1 | while IFS= read -r f; do
    staged -U0 $1 -- "$f" | has_value && printf '%s (中の値)\n' "$f"
  done)
  printf '%s\n' "${in_files:-名前を特定できないファイル (中の値)}"
}

check_secrets() {
  found=$(findings '')
  if [ -n "$found" ] && git rev-parse --verify --quiet MERGE_HEAD >/dev/null 2>&1; then
    # Finishing a merge: what the other branch already has is not new. Keep what is new against both parents.
    other=$(findings MERGE_HEAD)
    found=$(printf '%s\n' "$found" | LC_ALL=C grep -aFx -e "$other")
  fi
  [ -n "$found" ] || return
  cat >&2 <<EOF
[claudeguard] 秘密の情報に見えるものがあるので、コミットを止めました:
$(printf '%s\n' "$found" | sed '/^$/d; s/^/  - /')
対処: ステージから外し (git restore --staged <ファイル>)、値は環境変数やキーチェーンから読む形にしてください。
間違って止まった場合: 人が自分の端末でコミットしてください (人の端末では、この検査は動きません)。AI は回避せず、人に伝えてください。
EOF
  exit 1
}

replaying() { # cherry-pick or rebase: the commit exists already, so what it contains is not new
  [ -f "$(git rev-parse --git-path CHERRY_PICK_HEAD 2>/dev/null)" ] || [ -d "$(git rev-parse --git-path rebase-merge 2>/dev/null)" ]
}

case $hook in
  pre-commit) check_branch; check_secrets ;;
  pre-merge-commit) check_branch ;;
  prepare-commit-msg) # `git merge` itself passes MERGE_MSG: what it brings in is committed already
    check_branch; [ "${1##*/}" = MERGE_MSG ] || replaying || check_secrets ;;
  pre-push) # stdin: "<local ref> <local sha> <remote ref> <remote sha>" per line
    load_patterns
    while read -r _ _ rref _; do
      case $rref in refs/heads/*) protected "${rref#refs/heads/}" && block "$rref" ;; esac
    done
    ;;
esac
exit 0
