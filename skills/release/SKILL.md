---
name: release
description: Releases to production, applies pending DB migrations, or rolls a release back. Runs only when the person types /release.
argument-hint: "[deploy | migrate | rollback] [target]"
disable-model-invocation: true
---

# Release

Request: $ARGUMENTS (empty = deploy, including any pending migration)

The main session does this itself. No hook stops a deploy, migration or rollback command: the confirmations below are the only protection. `/release` starts the work; it does not answer them.

## 1. Read the contract

`.claude/deploy.md` is the source of truth for the platform, commands, smoke checks and rollback method. It wins over anything guessed from other files.

- Missing: work it out from the project's deploy settings, write it, and show it to the person. For a static site on Cloudflare Workers, start from `.claude/templates/deploy/cloudflare-workers-static.deploy.md` (and `cloudflare-workers-static.wrangler.jsonc` if there is no wrangler config).
- If `.claude/deploy.md` or the wrangler config had to be created, get it merged through a PR first, then start the release again: step 2 needs a clean tree.
- Cannot tell the deploy command, how to verify, or how to roll back: stop and ask.
- Platform `cloudflare-workers-static`: follow [cloudflare-workers.md](cloudflare-workers.md) for steps 3 to 5.

## 2. Check before deploying

- The commit is the accepted one and is on the default branch, or the production branch named in `.claude/deploy.md`. Never deploy another branch to production unless the person approved exactly that.
- Check out that commit, confirm `git status` is clean, and build from it.
- Checks and CI are green, the build succeeds, and the environment variables exist.
- The target environment is unambiguous. If more than one matches, stop and ask.
- Record the version running now. It is the rollback target.

Tell the person: target environment, commit, what changes, pending migrations, and how to go back. **Get their OK before touching production.** Any warning above must be in that message. The environment check and this OK also apply when `migrate` or `rollback` runs on its own.

## 3. Migrate first, if the DB changes

1. Show the tool's status: applied, pending, failed.
2. Show the SQL (dry run or the migration files) before running it.
3. `DROP`, `RENAME`, type changes or anything that can lose data: stop, and get an OK for that SQL by itself.
4. Production: confirm that a recent backup exists and can be restored. No confirmed backup, no migration.
5. Say so if there is no way back (no `down`).
6. Apply once. **If it fails, stop.** Do not retry. Report the state and the recovery options.
7. Check the status again and that the app still connects.

## 4. Deploy and verify

- Run the contract's command. Keep the output, version and URL.
- Verify with real requests: health and every smoke check in the contract. An exit code alone proves nothing. Never skip this.
- If it fails, roll back to the recorded version, verify once more, and stop. Never loop: at most verify → roll back → verify.
- If this release ran a migration, roll back automatically only when the old version is known to work with the new schema; otherwise stop, report and ask.
- No earlier version (first deploy): report the failure and leave it as it is.

## 5. Roll back (`/release rollback`, or a problem found later)

- Default target: the last good release before the current one. Check that it exists and is not known to be broken.
- Check the migrations in between. Code can go back; the DB may not match it.
- Production: get the person's OK, except for the automatic rollback that step 4 allows (after a migration, only when the old version is known to work with the new schema).
- Verify the restored version once with real requests, and check that the active version matches the target. If it is not healthy, stop and report. Do not go further back on your own.
- Write down the reason.

**Cannot be undone**: data already sent outside, and tables or columns already dropped. Rolling back the code does not bring them back. Say this before such a step, not after.

## Secrets

- Keep credentials in the OS keychain or the platform's secret store, never in a file, including `.env` and temporary files.
- Load a secret inside the one command that uses it: `TOKEN_NAME="$(security find-generic-password -a "$USER" -s "$SERVICE" -w)" <command>`.
- Never run `security … -w` by itself, print a token, `export` it, or pass it as an argument. Do not run anything that could show it (`env`, `set -x`, debug flags).
- Missing credential: stop and name what is missing. Never ask for a token in the chat.
- Do not commit account IDs, keychain service names or version IDs to a public repository.

## 6. Record

Report the result, environment, version, URL, each check, and any rollback with its reason. After a successful production release, offer a git tag and a GitHub release with the version, date and changes; create them only with the person's OK.
