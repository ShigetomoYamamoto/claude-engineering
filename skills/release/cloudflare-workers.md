# Cloudflare Workers (static assets)

Used by the release skill for the contract platform `cloudflare-workers-static` (steps 3 to 5 of `SKILL.md`).
Contract template: `.claude/templates/deploy/cloudflare-workers-static.deploy.md`.

## Scope

DB-less static sites (mocks, landing pages) deployed as an assets-only Worker. A project that
uses a database, migrations, or Durable Object / D1 / KV / R2 bindings is **out of scope**.

Do not follow the steps below, and STOP and tell the person, when any of these holds:
- the contract lacks `no_db: true`;
- the project has DB/migration files, or non-assets bindings in the wrangler config;
- a gradual rollout is in progress;
- step 2 failed for any reason other than "Worker does not exist / has no deployments" (auth, network,
  unparseable output).

A **first deploy** (step 2 returned code 10007 / "has no deployments", i.e. the Worker does not exist yet) has no
version to roll back to; nobody uses the URL yet, and a failed first deploy is simply reported (step 5) and left as-is.

## Steps

Verified against wrangler 4.166.0 (`--help` output and the wrangler source). Wrangler 4 needs
**Node.js >= 22.12**; check `node -v` first, and if it is older, put a newer Node first on `PATH`
for these commands (do not install anything globally). Run wrangler as `npx --yes wrangler@4 ...`.
Every command below runs from the project root, non-interactively (stdin from `/dev/null`).

Credentials (see "Secrets" below): `CLOUDFLARE_API_TOKEN` comes from the Keychain and `CLOUDFLARE_ACCOUNT_ID`
from the contract's `target` (user-level file) or the environment. Both are set inline on each command.

1. **Pre-checks**: contract has `no_db: true`; the assets dir exists and contains `index.html`; run
   `build_command` if it is not `none`.
2. **Record the active version** (rollback target) before deploying:
   `npx --yes wrangler@4 deployments status --json --name <worker_name>`
   - Success: JSON with `versions: [{version_id, percentage}]`. Exactly one entry at 100% → remember
     that `version_id` as `PREV_VERSION`. More than one entry (a gradual rollout is in progress) → STOP
     and report; do not deploy over a split rollout.
   - Failure with `This Worker does not exist on your account [code: 10007]` or `has no deployments`
     → this is a **first deploy**: `PREV_VERSION` is empty.
   - Any other failure (auth, network) → STOP and report. Do not deploy without knowing the state.
3. **Deploy**:
   `WRANGLER_OUTPUT_FILE_PATH=<temp file path> npx --yes wrangler@4 deploy --message "<commit short hash and subject>"`
   - `WRANGLER_OUTPUT_FILE_PATH` makes wrangler append ND-JSON entries to that file. After a successful
     deploy, read the line with `"type":"deploy"`: `version_id` is the new version and `targets` holds the
     `*.workers.dev` URL(s). A `--dry-run` also writes a `deploy` entry but with `version_id: null`, so a
     null `version_id` means nothing was deployed. If no URL can be found there, parse the `*.workers.dev` URL from the command
     output; if neither yields one, treat it as a verification failure.
   - `--message` labels the version in the Cloudflare dashboard history. `wrangler deploy` has no `--yes`
     flag; non-interactive runs need no confirmation. Do not add flags that are not in
     `npx --yes wrangler@4 deploy --help`.
   - `--dry-run` (compile and check without uploading) is the safe way to validate the setup; never use
     any other command to "test" a deploy against a real account.
4. **Verify** inside one bounded *verify window* that ends **90 seconds after `wrangler deploy` returns** (T0),
   however many rounds ran. Right after a deploy, locations that have not yet received the new version can still
   answer for the old one (Cloudflare calls this deployment propagation; HTML and asset requests can be served by
   different versions meanwhile), so a single check at 10 s can hit a 404 on a healthy version. Observed on an
   assets-only Worker with about 32 files: one asset returned 404 at 10 s, a different one at 20 s, and all
   returned 200 a few seconds later.
   - **URL list**: build it once, from the contract and the local `assets_dir`, never from a fetched page (a
     lagging location may return the old version's page). Percent-encode paths that come from the filesystem
     (item 3) per path **segment**, keeping the `/` separators (observed in `wrangler dev`: an encoded `%2F` is
     redirected or answered 404). Use `src` / `href` values from HTML (item 2) as written, resolved against the
     page's path (`app.js` on `/docs/` → `/docs/app.js`); they are usually encoded already.
     1. **Smoke-check pages**: every smoke-check path in the contract. This is the **primary gate**: HTTP 200
        **and** the expected text in the body.
     2. **Referenced assets**: every same-origin file that the smoke-check pages link, read from the local build
        output (`/` → `index.html`; `/x/` → `x/index.html`; `/x` → `x.html`, else `x/index.html`): `src` of
        `script` / `img` / `source`, and `href` of `link` only when `rel` is `stylesheet`, `modulepreload`,
        `preload`, `icon`, `apple-touch-icon` or `manifest` (a canonical or alternate `link` points to a page).
        Skip `<a>` links and `.html` targets, and drop query strings and fragments.
     3. **All other assets**, unless the contract sets `asset_check: referenced`: every other non-HTML file under
        `assets_dir`, lazy chunks included. `index.html` links only the entry files, but a 404 on a lazily loaded
        chunk breaks a screen while `/` still passes. Leave out what wrangler does not upload: `.assetsignore`,
        `_redirects` and `_headers` in the root of `assets_dir` (wrangler 4.167.0 source), and `*.html` / `*.htm` files (the
        default `html_handling` answers `/x.html` with a 307 redirect, so HTML pages are covered by item 1). If
        `assets_dir/.assetsignore` has any pattern line, wrangler also drops the files it matches: do not
        re-implement that matching, use `referenced` for that project and say so in the report. Likewise use
        `referenced`, and say so, if more than 500 files remain after these exclusions.
   - **Round**: request every URL once, without following redirects, a few at a time (e.g. `xargs -P 8`).
     Smoke-check pages: GET, e.g. `curl -sS --max-time 10 -o /tmp/<body file> -w '%{http_code}' <url>`. Put the
     body file under `/tmp/`. If you need a unique name, run `mktemp /tmp/smoke-body.XXXXXX` as its own command
     first and write the printed path into the curl line literally. Assets: HEAD,
     e.g. `curl -sS --head --max-time 5 -o /dev/null -w '%{http_code} %{content_type}' <url>` (no body is
     transferred, so a large file cannot time out; if assets answer HEAD with 405, use GET with `-o /dev/null`
     instead and say so in the report). A round is **green** only if every smoke-check page is 200 with its
     expected text **and** every asset is 200 whose Content-Type media type (the part before any `;`) is not
     `text/html` (with `not_found_handling: single-page-application` a missing file is answered 200 with
     `index.html`). A transport error or timeout counts as red. Bound each round without `timeout` (macOS has
     none): before sending a request check `date +%s`; at T0 + 90 s or later do not send it and count it red,
     otherwise set `--max-time` to the smaller of the cap above and T0 + 90 − now.
   - **Schedule**: run the whole window as **one** Bash command (a short script that waits for each start time,
     runs the round and prints one line per round) with the command timeout set to at least 120 s. Do not split
     the rounds over separate tool calls and do not run rounds back to back to save time. Start times are
     measured from T0: take `date +%s` right after `wrangler deploy` returns, print it, and write it into the
     window script as a literal number (shell state does not persist between tool calls). Round 1 at T0 + 10 s,
     then, while a round is red, at T0 + 15, 25, 40, 60 and 80 s. If a start time has already passed (the previous
     round is still running, or the script started late), start that round at once; never start a round after
     T0 + 80 s. The first green round ends the window with success. Re-check the **whole** list every round and
     do not carry a pass over: during propagation the same URL can be answered by the old and the new version in
     turn.
   - **Failure** means the last round (the last one started at or before T0 + 80 s) is red. Report the URLs that
     were red in that round with their HTTP codes. Also report URLs that were red earlier but recovered, with the
     time (evidence of lag, not a failure).
   - **Limit**: a green window shows that the smoke-check text and the listed files are served. With non-hashed
     file names, a version that is still the old one everywhere looks the same, so the window cannot prove that
     the new version is live; with hashed names (typical build output) the new names 404 until it is.
   - **Attempt cap**: all rounds of one window are **one** verify attempt. The cap counts windows
     (verify window → rollback → post-rollback window), not rounds. Worst-case wait is 90 s + the rollback
     command + 90 s; after that STOP and report.
5. **On verification failure**:
   - `PREV_VERSION` known → `npx --yes wrangler@4 rollback <PREV_VERSION> --message "auto-rollback: <reason>" --yes`.
     If that command exits non-zero, STOP and report; run no further window. Otherwise confirm with
     `npx --yes wrangler@4 deployments status --json --name <worker_name>` (read-only, as in step 2) that
     `PREV_VERSION` is now at 100%; if it is not, STOP and report. Then run **one more verify window** (step 4: same
     schedule and 90 s deadline, T0 = when the rollback command returned) and **no second rollback** after it.
     The restored version is the previous build, so its asset file names differ from the local `assets_dir`:
     check the smoke-check pages only, not the asset list. If it is still red at the deadline, STOP and report.
     Report both the failed deploy and the rollback result.
   - First deploy (`PREV_VERSION` empty) → there is nothing to roll back to. Report the failure and leave
     the new Worker as it is (no users yet). **Do not delete it** (`wrangler delete` is never run).
6. Useful read-only commands: `npx --yes wrangler@4 deployments list --name <worker_name>`,
   `npx --yes wrangler@4 versions list --name <worker_name>` (add `--json` for machine output).
   `wrangler rollback` is limited to the 100 most recent versions and to versions still within retention;
   it does not roll back bound resources (another reason this scope excludes DBs).

## Rolling back later

- `npx --yes wrangler@4 deployments list --name <worker>` / `npx --yes wrangler@4 versions list --name <worker>` to find targets (add `--json` for machine output)
- `npx --yes wrangler@4 deployments status --json --name <worker>` shows the active version(s)
- `npx --yes wrangler@4 rollback <version-id> --name <worker> --message "<reason>" --yes` rolls back to that version at 100% of traffic (verified against wrangler 4.166.0 `--help`)
- Limits: only the 100 most recent versions within retention; blocked by Durable Object lifecycle changes or deleted bound resources; bound resources (D1/KV/R2/DO) are not rolled back
- Verify with a real request to the `*.workers.dev` URL plus the project's smoke checks; do not rely on the exit code alone

## Secrets

Deploy credentials (e.g. a Cloudflare API token) live in the **macOS Keychain**, never in files.

- **Load inline, in the same command**, so the value exists only in that process's environment:
  `CLOUDFLARE_API_TOKEN="$(security find-generic-password -a "$USER" -s "$SERVICE" -w)" CLOUDFLARE_ACCOUNT_ID="$ACCOUNT_ID" npx --yes wrangler@4 deploy ...`
- **Never** run `security ... -w` on its own (its stdout would land in the transcript), never `echo`/`print`/
  log the token, never write it to a file (including `.env`, `.dev.vars`, temp files, shell history helpers),
  never pass it as a CLI argument, never `export` it in a way that persists across commands.
- If a command's output could contain the token (verbose/debug flags, `env`, `set -x`), do not run it.
- **Where `$SERVICE` and `$ACCOUNT_ID` come from**: if the project contract names a `target` (e.g. `work`),
  read both from `~/.config/claude-deploy/cloudflare.json`:
  `{"targets": {"<target>": {"account_id": "...", "keychain_service": "..."}}}`. That file holds no
  secrets (the token stays in the Keychain). Otherwise use the contract's literal `keychain_service` and the
  existing `CLOUDFLARE_ACCOUNT_ID` environment variable. If the target, file, or Keychain item is missing,
  STOP and report which one; never ask the user to paste a token into the chat.
- Do not copy account IDs, Keychain service names, or version ids into files that are committed to a public
  repository (reports in the chat are fine).
