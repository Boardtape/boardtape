# Contributing to Boardtape

Thanks for helping. This guide covers what you need before your first pull request.

## Developer Certificate of Origin

Boardtape uses the [Developer Certificate of Origin 1.1](https://developercertificate.org/) instead of a CLA. By signing off a commit, you certify that you wrote it or otherwise have the right to submit it under the licence of the files you change: Apache-2.0 for the plugin SDK in `packages/sdk`, AGPL-3.0-or-later for everything else.

To sign off, add a `Signed-off-by` trailer to **every** commit:

```bash
git commit -s -m "feat(api): add recording search"
```

That adds the trailer:

```text
Signed-off-by: Your Name <you@example.com>
```

CI rejects pull requests that contain any commit without the trailer. If you forgot, sign off your existing commits and force-push:

```bash
git rebase --signoff origin/main
```

The check runs on pull requests only. Sign-offs reach `main` because the repository's squash-merge setting keeps the commit messages: **Settings → General → Pull Requests → Allow squash merging → Default commit message** must be *Default to commit messages* or *Pull request title and commit details*, never *Pull request title and description*. Pull requests merge through a merge queue ([What is enforced](docs/process.md#what-is-enforced)), and the queue gives no chance to edit the message at merge time, so this setting is what keeps the sign-offs.

## Ground rules

- **Conventional Commits.** Use the `type(scope): summary` format, for example `feat(renditions): add ID3 chapters` or `fix(jobs): release lease on cancel`. Nothing generates the changelog yet: maintainers write `CHANGELOG.md` by hand, each GitHub Release copies its notes from it, and from Phase 1 release-please will build it from these messages.
- **SPDX headers.** Every new source file starts with an SPDX header. Files that can't hold comments go in `REUSE.toml`. Check with `uv run reuse lint`.

  ```python
  # SPDX-FileCopyrightText: 2026 The Boardtape contributors
  # SPDX-License-Identifier: AGPL-3.0-or-later
  ```

  Files in `packages/sdk`, the plugin SDK, use `Apache-2.0` as their licence identifier instead (ADR-0014); CI rejects an AGPL header there.

- **Synthetic test data only.** Don't commit real artist names, set titles, YouTube IDs or media. CI never contacts YouTube or 1001tracklists, and tests must not either.
- **Plugin compatibility.** Plugins are loaded into the Boardtape process, so third-party plugins must use an AGPL-compatible licence.
- **Planning.** New user-visible behaviour starts with a brief and a PRD; significant technical decisions get an ADR in `docs/adr/`. [How Boardtape plans work](docs/process.md) says which a change needs.

## Local checks

Run these before opening a pull request:

```bash
uv lock --check
uv sync --all-extras
uv run pytest
uv run ruff check && uv run ruff format --check
uv run pyright
uv run reuse lint
uv run zizmor --offline --min-severity medium .github
uv run python scripts/check_pins.py
pnpm --dir web install && pnpm --dir web typecheck && pnpm --dir web lint && pnpm --dir web test && pnpm --dir web build
node --test 'clients/bookmarklet/test/*.test.mjs'
pnpm --dir e2e install && pnpm --dir e2e install-browser && pnpm --dir e2e test
```

After editing any `pyproject.toml`, run `uv lock` (`uvx --from 'uv==0.13.12' uv lock` if your uv is another version) and commit the updated `uv.lock`: CI's lint job runs `uv lock --check` and fails if the lock is out of date.

pyright runs through a Node.js wrapper, so it needs `node` on your `PATH`.

After changing an API route or a model it uses, regenerate the UI's API client and commit `web/src/api/schema.d.ts` with the change:

```bash
pnpm --dir web generate:api
```

It runs `uv run python scripts/openapi_schema.py`, which prints the schema `app.openapi()` builds from default settings (not the served `/api/v1/openapi.json`, which adds a `servers` entry for the request's prefix), and generates the types from it with openapi-typescript. CI's `api-client` job runs the same command and fails if the committed file differs. Its `openapi-diff` job lists what a pull request changes in the API against the base branch, in the job summary, and fails on a change that can break an existing client. To make such a change on purpose, add a line for it to [`.github/api-breaking-changes.txt`](.github/api-breaking-changes.txt), as that file describes, and list it in `CHANGELOG.md`; the job fails if the changelog is unchanged. Only the lines a pull request adds count. The UI calls the API only through `web/src/api` (`api().GET("/api/v1/...")`), whose client puts every path under the page's prefix.


Quote the bookmarklet glob: Node 24 treats a bare directory as a module, not a test folder. From inside `clients/bookmarklet`, `pnpm test` or `npm test` does the same.

uv must be 0.13.12 (`required-version` in `pyproject.toml`, kept equal to the Dockerfile's uv image and to `constraints.uv` in `renovate.json`); if your installed uv is another version, run the pinned one with `uvx --from 'uv==0.13.12' uv …`. pnpm must be the `packageManager` version in `web/package.json`. corepack selects that version: Node 22–24 bundle it, so `corepack enable` is enough; Node ≥ 25 no longer ships it, so run `npm i -g corepack` first.

pre-commit can run ruff and `reuse lint` on every commit. pyright is slower, so it's a manual stage:

```bash
uv run pre-commit install
uv run pre-commit run --hook-stage manual pyright
```

### Running the tests as CI does

CI runs `uv sync --all-extras` and `uv run pytest -n auto --dist worksteal` with `UV_FROZEN=1`, so the lock is used exactly as committed. The tests don't depend on `GITHUB_ACTIONS` or on colour settings such as `FORCE_COLOR`: they pass the same locally and in CI.

- **In parallel.** `-n auto` (pytest-xdist) runs a worker per core; plain `uv run pytest` runs the same tests one at a time. Every worker must collect the same tests, so a random or time-based value must not end up in a test's id. Regenerate golden files without `-n`.
- **PostgreSQL.** The PostgreSQL tests are skipped unless `BOARDTAPE_TEST_DATABASE_URL` names a database they may change freely. With `-n`, each worker drops and makes its own beside it, named after it (`boardtape_gw0`, `boardtape_gw1`...), so the user in the URL must be allowed to create databases. CI runs them against Postgres 17:

  ```bash
  docker run -d --name boardtape-pg -p 127.0.0.1:5432:5432 \
    -e POSTGRES_USER=boardtape -e POSTGRES_PASSWORD=boardtape -e POSTGRES_DB=boardtape postgres:17
  BOARDTAPE_TEST_DATABASE_URL=postgresql+psycopg://boardtape:boardtape@127.0.0.1:5432/boardtape uv run pytest
  ```

- **Coverage.** The `test (py3.15, sqlite)` leg runs the suite under coverage and fails when the line coverage of `boardtape` and `boardtape_sdk` falls below the floor in `pyproject.toml` (`[tool.coverage.report] fail_under`); the job summary has the report. To see it locally:

  ```bash
  uv run coverage run -m pytest -n auto --dist worksteal
  uv run coverage combine
  uv run coverage report
  ```

  `[tool.coverage.run]`'s `patch = ["subprocess"]` measures the pytest-xdist workers, and any other Python process the tests start, so the data comes in one file per process until `coverage combine`.

- **The built web UI.** The tests that check the server against the real UI build (`test_api.py -k built_ui`) read `web/dist`, and skip when it isn't built. CI's `web-ui-tests` job sets `BOARDTAPE_REQUIRE_WEB_DIST=1`, so a missing build fails instead:

  ```bash
  pnpm --dir web build
  BOARDTAPE_REQUIRE_WEB_DIST=1 uv run pytest packages/server/tests/test_api.py -k built_ui
  ```

- **The bookmarklet.** `test_bookmarklet.py` compares the server's generator with `build.mjs` when `node` is installed, and skips that otherwise; CI's `web-ui-tests` job sets `BOARDTAPE_REQUIRE_NODE=1`. Both read the same list of accepted and refused addresses, `clients/bookmarklet/test/addresses.json`: add a case there, and both are tested with it.
- **The browser tests.** `e2e/` drives the built UI in headless Chromium, Firefox and WebKit, at a desktop width and at 360 pixels, against a real `boardtape serve`, one server and temporary data directory per test; build the UI first. [`e2e/README.md`](e2e/README.md) says how to run them and how to add one.
- **ffmpeg.** The media tests need `ffmpeg` and `ffprobe` and are skipped without them.
- **Dependency ranges.** Besides the lock, the "Dependency range" workflow (`deps.yml`) tests the newest versions the packages allow and the lowest versions of their direct dependencies. So a lower bound in a `pyproject.toml` must be a version the code really works with. It is informational and doesn't block a pull request, but look at it when it fails. Its runs re-lock in the runner's working tree only; if you repeat them locally, don't commit the changed `uv.lock`.

## Database migrations

Read the [rules for migration revisions](docs/database.md#rules-for-migration-revisions) first: released revisions are frozen, and you renumber yours if `main` gains one before your pull request merges.

Revision IDs are sequential four-digit numbers: the baseline is `0000` and the schema `0001`. The alphas' `0002` to `0012` were squashed into `0001` and are never used again, so `0013` follows `0001`, and the next revision is `0014`. Always pass `--rev-id`.

`--autogenerate` compares the models with a database at head, and every command below must use the same database. So point them all at a scratch database first. From the repository root:

```bash
export BOARDTAPE__DATABASE__URL=sqlite+aiosqlite:///scratch.db
uv run boardtape migrate     # bring the scratch database to the current head
uv run alembic -c packages/server/src/boardtape/db/alembic.ini revision -m "add widgets" --rev-id 0014 --autogenerate
# review the new file in packages/server/src/boardtape/db/alembic/versions/
uv run boardtape migrate     # apply it
uv run boardtape migrate --check
```

`--check` fails until the scratch database is at the new head, so apply the revision before checking. Afterwards, `unset BOARDTAPE__DATABASE__URL` and delete `scratch.db` (`*.db` is git-ignored).

Leave `--autogenerate` off for an empty revision, and add `import sqlalchemy as sa` / `from alembic import op` yourself when you write operations. `alembic.ini` runs `ruff check --fix` and `ruff format` on the new file, so it passes the repository's checks as generated. `test_migrations.py` fails if an ID is out of sequence or a file name doesn't start with its ID.

## Golden files

`packages/server/tests/golden/*.cue` are reference outputs. They match the prototype's byte for byte apart from the `REM COMMENT` generator line, which is fixed to `boardtape` so releases don't change them. Change one only when the output format changes on purpose:

1. Regenerate them:

   ```bash
   UPDATE_GOLDEN=1 uv run pytest packages/server/tests/test_render.py
   ```

2. Explain the change in the pull request.
