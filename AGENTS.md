# Working on chatbot2k: rules for coding agents

These rules apply to every coding agent working in this repository, and to the sub-agents they start. The README
describes the project itself; this file describes how changes get made.

## Pull requests

- **Never merge a pull request.** The maintainer reviews and merges every PR.
- **Open every PR as a draft** (`gh pr create --draft`). Keep it a draft while you, or anyone working on its stack,
  are still changing it. Mark it ready (`gh pr ready <n>`) only when all of these hold:
  - the work is finished, including the other PRs of its stack;
  - it is rebased on the latest `main` (a stacked PR on the PR below it);
  - CI is green on its latest commit.

  A PR that isn't a draft means "ready to merge".

  **Exception for dark stacks:** in a long stack whose lower PRs build something that nothing in the running bot uses
  yet (e.g. the new scripting engine of #491 before its switch-over PR), a PR may be marked ready as soon as it is
  finished, every PR below it is merged, it is rebased on the latest `main`, and CI is green. The PRs are then merged
  bottom-up one by one, instead of waiting for the whole stack.
- **Stacks:** split large work into stacked PRs (each based on the branch of the one below; the lowest on `main`) and
  say so in each description, with the merge order. After a lower PR changes, restack the upper ones
  (`git rebase --onto`).
- **Parallel work goes into one stack:** when several agents work at the same time and their PRs touch the same
  files (especially the built `static/css/app.css` and `static/js/*.bundle.js`, `README.md`, or Alembic migrations),
  don't open them as independent PRs on `main`. Each merge would leave the others conflicting (or, for migrations,
  with two heads that GitHub doesn't flag). Fix the order up front (the first PR on `main`, the next on its branch,
  and so on), or restack them before marking them ready, and give one merge order. PRs that touch entirely different
  files can stay independent.
- Reference the issue: "Closes #n" when the PR finishes it, otherwise "Part of #n".
- If `gh pr edit` fails, edit the description with `gh api -X PATCH repos/mgerhold/chatbot2k/pulls/<n> -f body=...`.

## Every change passes CI

CI (`.github/workflows/lint.yml`) runs these jobs; run the same checks before marking a PR ready:

- **lint:** `uv run ruff format --check`, `uv run ruff check`, `uv run pyright`, and the unit tests
  `uv run pytest` (`src/test`).
- **e2e:** `uv run pytest src/e2e` (Playwright, Chromium). Run it separately from the unit tests; running both at the
  same time makes timing-sensitive e2e tests flaky.
- **frontend:** `npm ci && npm run build` must leave `static/` unchanged. After changing anything under `frontend/`
  (or Tailwind classes in `templates/`), run `npm run build` and commit the rebuilt `static/css/app.css` and
  `static/js/*.bundle.js`.
- **docker:** the image builds and `chatbot2k.main` imports. The image doesn't build the frontend; it uses the
  committed files in `static/`, so keep them up to date (see **frontend**).

Practical notes:

- Unset `VIRTUAL_ENV` before running `uv` if your shell has one set from elsewhere.
- Node and npm come from the Nix flake: `nix develop --command npm run build`.
- In a `git worktree`, symlink `node_modules` from the main checkout (or run `npm ci` in the worktree).
- Database changes need an Alembic migration in `migrations/versions/`. Keep a **single head** (`uv run alembic heads`);
  if another migration landed on `main` meanwhile, rebase and fix `down_revision`.

## Decisions

- **Ask the maintainer about design questions that aren't decided yet**; don't decide them alone. Small
  implementation details are fine to decide, but list them in the PR description so they can be reviewed.
- Decisions are recorded in the GitHub issues (issue bodies and comments). Read the issue, its parent tracking issue
  and their comments before starting. When a decision is made in a conversation, record it in the issue.

## Language

- **American English in the UI, docs and code** (#682): "center", "color", "behavior", "analyze", "initialize", and
  so on, in user-visible texts, the README, comments, docstrings and new names. Names that other code gives (e.g.
  Blockly's `colour` options, the Web Audio `AnalyserNode`) stay as they are. `src/test/test_american_english.py` fails
  on a few common British spellings.

## Local-only files

- **`docs/` is local-only** (excluded via `.git/info/exclude`). Never commit anything under it, and never `git add -f`
  it. Design documents that live there (e.g. the scripting language spec) are referenced from issues, not committed.
- Never commit `database.sqlite`, `data/`, `storage/`, `.direnv/`, `.claude/`, or other local state.

## Security and privacy

- The overlay URL carries a secret key in its query string: never log it, print it, or put it in error messages.
- The OBS WebSocket password is never entered on, sent to, or stored by the server.
- Other OBS browser source URLs and tokens are private: don't print them.
- Keep personal details of the maintainer and of viewers out of code, commits, issues and logs.

## Testing

- Test with unit tests and e2e tests using fakes. **Never test against the live Twitch or Discord channel**, and never
  create or use test accounts that interact with the real channel. For event scripts, use the fake events in the
  script editor (preview mode).
- Production server access is read-only unless the maintainer approves each change.
