# Project Flow (V-model)

The plain V-model, with AI doing every step it does faster and more accurately. This page says who decides and what must exist, not how to do it.

## What the person decides

Only these: **1** approve the requirements, **2** approve the basic design, **3** accept the result (OK = merge), **4** whether to release, **5** what to do next. Do everything else without asking: investigation, detailed design, code, tests, review, restarting the local app, commits, pushing the work branch, opening the PR. Between these five decisions, go on to the next step without asking and stop only when something is wrong. At the end, say in one line what you did without asking.

When something that belongs in the requirements or the basic design (a screen, a specification, text users will read) is still undecided, show one concrete proposal and ask for approval; do not ask an open question.

Any other irreversible or outward-facing action (deleting data, sending messages) still needs the person's OK. The one exception is the Codex review, where the project's CLAUDE.md allows it.

## Steps

| When | Steps |
|---|---|
| Once, at the start | requirements, then the overall basic design |
| Each feature | basic design of the feature → detailed design → tests → implementation → review → acceptance |
| Bug | a test that reproduces the bug first → implementation → review → acceptance |
| Release | only when the person types `/release` |

If the purpose or scope changes, go back to the requirements. When a feature is done, list the next candidates and let the person choose.

## Documents (kept, and updated in the same change as the code)

| Document | Where | Decides |
|---|---|---|
| 要件定義書 | `docs/requirements.md` | why, for whom, how far; performance and security conditions; acceptance criteria |
| 基本設計書 | `docs/basic-design/` | what users see (mockups and screen images), data, external connections, integration test criteria |
| 詳細設計書 | `docs/detailed-design/` | how it is built inside, unit test criteria |
| 決定の記録 (ADR) | `docs/adr/` | choices made and why |

- Anything hard to change later goes in the basic design, where the person sees it: DB schema, API contracts, technology choices, boundaries with other systems.
- Requirements and basic design carry one line at the top: `承認: YYYY-MM-DD`, or `承認: 未` until the person approves. Write the date only after they approve. If an approved document changes, set it back to `承認: 未` and get approval again.

## Tests

- Decide the criteria on the left side first: acceptance ↔ requirements, integration ↔ basic design, unit ↔ detailed design.
- In the requirements, number stories `S1`, `S2` …, their acceptance criteria `S1-AC1`, `S1-AC2` …, non-functional conditions `N1`, `N2` …. Never renumber; name the number in the test.
- Write the tests before the implementation and see them fail. Break the code once to check any test written afterwards.
- `bash scripts/check.sh` runs every check, locally and in CI. Missing? Create both from `.claude/templates/check/`. Never merge while it is red. If there is no CI, say so in the PR.

## Who does what

- **Main session (`opus`, medium)**: requirements, design, tests, small fixes, wide refactors, unknown causes, verifying review findings, release. Only the person raises it to xhigh, when medium was not enough; never raise it yourself.
- **`executor` (`sonnet`, high)**: implementation once the design and tests exist and the work is a feature or component; long test runs; operating the app for acceptance. Afterwards check `git status` and the diff: no test file may have changed.
- **`Explore` (`haiku`)**: finding where things are. Open the files yourself before relying on them.
- **Limit**: if `executor` fails twice, the main session takes over. If that fails too, stop and ask, with what you found.

## Review, acceptance, merge

- Always work on a work branch. The PR base is the repository's default branch on GitHub, so leave `--base` out of `gh pr create` unless the person names another one.
- Review the finished change with `/code-review` (`opus`, medium), in a context that did not write it. Also run `codex review --base <the branch the PR goes into>` **only if the project's CLAUDE.md says code may be sent to Codex**. Not written means do not send. Confirm each finding is real before fixing it.
- The PR says: result per criterion number, how to try it, and first of all whether the requirements or basic design changed (`check.sh` prints this).
- The person tries the running product. Then run `gh pr merge <number> --merge` (or the project's own merge method), on its own: the permission prompt is their OK, so do not ask about the merge separately in chat. Never merge through another command, the API or MCP.
- If merging to the default branch, or the production branch named in `.claude/deploy.md`, deploys to production, limit the automatic deploy to a preview. If that is impossible, tell the person that this OK is also the release decision.
