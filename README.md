# claude-engineering

V字モデルで開発するための土台を、1つの**プロジェクト**の `.claude/` に入れるリポジトリです。

人が決めるのは、要件の承認、基本設計の承認、受け入れ（OK ならマージ）、リリースするかどうか、次に何をするか、の5つです。それ以外は AI が進めます。

開発に必要な決まりは、この土台だけでそろいます。Claude Code のフックは配りません。何が何を守るかは、下の「守り」を見てください。

## 中身

| 場所 | 内容 |
|---|---|
| `rules/project-flow.md` | 進め方の1枚。毎回読まれます |
| `rules/working-together.md` | 話し方と、いつ止まって聞くか。毎回読まれます |
| `agents/` | `Explore`（ファイルや記録の場所を探す）と `executor`（設計とテストがそろった実装をする） |
| `skills/release/` | 公開、DB の変更、戻し。人が `/release` と打ったときだけ動きます |
| `skills/git-workflow/` | コミット、ブランチ名、PR の書き方 |
| `skills/review-html/` | 要件定義書と基本設計書の承認、相談に使う確認画面 |
| `templates/check/` | 検査の入口 `check.sh` と、PR でそれを回す `check.yml` の型 |
| `templates/deploy/` | Cloudflare Workers（DB なしの静的サイト）向けの公開の設定の型 |
| `git-hooks/` | 保護ブランチへの commit と push、秘密の情報の commit を git 自身に止めさせるガード |

## 入れ方

入れる先は1つのプロジェクトだけです。`~/.claude` には入れられません。

`~/.zshrc` に次の関数を足しておくと便利です。

```bash
claude-eng()  { python3 "$HOME/dotfiles/claude-engineering/install.py" "$@"; }
```

```bash
cd /path/to/your-project
claude-eng install
```

`--project` を省くと、今いるフォルダの `.claude/` が対象です。このリポジトリの中で実行すると拒否します。

## コマンド

| 操作 | コマンド | 内容 |
|---|---|---|
| 導入 | `claude-eng install` | 管理外のファイルとぶつかると中断します（`--force` で退避して上書き） |
| 確認だけ | `claude-eng install --dry-run` | 何も書かず、予定を表示します |
| 更新 | `claude-eng update` | 差分を反映し、無くなったファイルは消します。手を加えたファイルがあると中断することがあります |
| 照合 | `claude-eng verify` | 導入したファイルが変わっていないか調べます |
| 削除 | `claude-eng uninstall` | この土台が入れたものだけを消します |

`.claude/settings.json` が壊れている、書き込めない、`.claude` の外を指している場合、`install` `update` `uninstall` は `ABORT:` を出し、何も書かずに終了コード 3 で終わります。

`update` は、前の版が入れたフックを、ファイルと `.claude/settings.json` の登録の両方で取り除きます（settings.json は先に控えを取ります）。利用者が足したフックは残ります。手を加えたフックのファイルは残りますが、登録は外れるので動きません。`uninstall` も権限とプラグインの設定は残します。`.claude/settings.local.json` に登録した古いフックや、手で書き換えた形の登録は取り除きません（`settings.json` の書き換えた形には `update` が警告を出します）。

動詞は必須です。エイリアスがないときは `python3 /path/to/claude-engineering/install.py <動詞>` を使います。`--project /abs/path` で対象を指定できます。

`installer.py` は claude-core にも同じ名前のものがありますが、今は中身が違います。

## 別の領域の土台がある場合

`claude-work-agent` が入っているプロジェクトには、入れられません（1プロジェクトに1領域）。

## 含まれないもの

- 認証情報やトークンは含みません。
- MCP サーバーの設定は含みません。
- 有効にするプラグインは `commit-commands` `security-guidance` `frontend-design` の3つです。

## 入れた後に、プロジェクトごとにすること

1. `.claude/templates/check/` から `scripts/check.sh` と `.github/workflows/check.yml` を作ります。中の命令はプロジェクトに合わせて書きます。
2. そのプロジェクトの CLAUDE.md に、コードを Codex に送ってよいかを書きます。書いていなければ送りません。

## 権限の方針

許可（`permissions.allow`）に当たった命令は、auto モードの確認を通りません。そのため、狭くしています。

- 許可するもの
  - git の調べる操作（`status` `diff` `log` `show` `rev-parse` `ls-files`）
  - `git add` `git commit` `git fetch` `git pull`、引数なしの `git push`
  - `gh pr create`、`gh` の調べる操作（PR、Issue、CI の表示）
- 前の版から外したもの（7つ）: `git push origin *` `git push -u origin *` `git checkout *` `git switch *` `git restore *` `git branch *` `git worktree *`。壊す形（force push、ブランチの削除、変更の破棄など）も確認なしで通るためです。
- curl は許可も拒否もしません。通常の確認を通ります。

`update` は、取り下げた許可と、取り下げたプラグイン（`github` `pr-review-toolkit`）を `.claude/settings.json` から取り除きます。取り下げた許可には、前の版の `Bash(git *)` `Bash(gh *)` `Bash(claude *)` `Bash(curl *)` と古い curl の3つの形も含みます。同じ文字列を利用者が自分で足していても取り除きます。そのような例外が必要なら、インストーラが触らない `.claude/settings.local.json` に書いてください。利用者が足したそれ以外の設定は残ります。

- 前の版が足した `extraKnownMarketplaces` の項目は、`update` のあとも残ります。
- `~/.claude/settings.json` などに同じ広い許可があると、ここで狭くしても効きません。

## 守り

| 守るもの | 受け持ち |
|---|---|
| 保護ブランチへの commit と push、秘密の情報の commit | git のガード（[`git-hooks/README.md`](./git-hooks/README.md)） |
| `-n` / `--no-verify` を付けた commit | git のガードが、書き方によらず同じ検査をする。`git … --no-verify`（縮めた形も）と `git commit -n…` は `permissions.deny` も拒否する |
| `--no-verify` を付けた push（縮めた形も） | `permissions.deny` だけ |
| 許可した `git diff` `log` `show` でのファイルの書き出し（`--output`）、`git fetch` `pull` での別プログラムの起動（`--upload-pack`、縮めた形も） | `permissions.deny` |
| `gh pr merge` | `permissions.ask`（必ず人に聞く） |
| それ以外（force push、`reset --hard`、`clean`、削除など） | Claude Code の auto モードの判断 |
| 公開、DB の変更、戻し | `/release` の手順の中の確認 |

git のガードは、`install` と `update` が導入先の git に入れます（`--no-git-hooks` で飛ばせます）。

守りの本体は、git のガード、`permissions.deny`、`gh pr merge` の前の許可の画面です。GitHub 側のブランチの保護が使えるリポジトリなら、足すとよいです。

弱いところ:

- auto モードの判断は AI がするので、いつも止まるとは限りません。
- 権限の確認を飛ばすモードでは、auto モードの判断と確認は働きません。
- `permissions.deny` は命令の文字を見ます。別の書き方は通ります。`git commit -an` などは git のガードが受け止めますが、`core.hooksPath` の変更、`CLAUDECODE` を外すこと、文字を崩した `git push --no-verify`（変数に入れるなど）には、ガードも効きません。`--output` と `--upload-pack` も、文字を崩すと禁止には当たりません。許可した `git fetch origin …` は、指定のしかたで手元のブランチを確認なしで消せます。反対に、`--no-verify` という文字を含むコミットメッセージは止まります。
- `permissions.ask` は、`gh api`、別の書き方、MCP からのマージには効きません。そのため `github` プラグインは入れません。
- 秘密の検査は、決まった名前と形だけを知っています。cherry-pick、rebase、競合の無いマージで作るコミットは見ません。`core.hooksPath` を使うリポジトリ（husky など）では動きません。`-diff` 属性のファイルとバイナリの中の値は見えません。
- パスワードの代入は、数字を含まない値を通します。
- 秘密の検査は commit の時にします。ファイルに書いた時点では何も言いません。

## PR の宛先

GitHub の既定ブランチです。ほかの宛先は、人が指定したときだけ使います。

前の版の `.claude/pr-bases.json` はもう使いません。残っていれば手で消してかまいません。
