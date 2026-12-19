# Browser end-to-end tests

These tests drive the real UI in headless Chromium against a real `boardtape serve`, with [Playwright](https://playwright.dev/). They are PRD-0001's browser checks; the first is S1, from a fresh install, through the setup wizard and its first library, to a signed-in, empty Archive. CI runs them in the `e2e` job of `.github/workflows/ci.yml`.

Each test starts its own server on a free port of `127.0.0.1`, with its own temporary data directory and SQLite database. The server serves the UI built in `web/dist`. Nothing in your environment configures it: the harness drops every `BOARDTAPE_` variable and starts it in its data directory, so your `config.yaml` and your database are never read. The browser can reach only that server; any other request is aborted.

## Running them

From the repository root:

```bash
uv sync
pnpm --dir web install && pnpm --dir web build
pnpm --dir e2e install
pnpm --dir e2e install-browser
pnpm --dir e2e test
```

`install-browser` downloads the Chromium headless shell that the locked `@playwright/test` version names, once, into Playwright's cache. Build the UI again after changing it: the tests run the build, not the source.

- `pnpm --dir e2e test --headed` (or `--ui`) shows the browser; that needs the full Chromium, `pnpm --dir e2e exec playwright install chromium`.
- `pnpm --dir e2e exec playwright show-report` opens the last report, with a trace and a screenshot of each failure. Every test also attaches its server's log, `serve.log`.
- `BOARDTAPE_E2E_SERVER` names another `boardtape` executable than `.venv/bin/boardtape`, and `BOARDTAPE_E2E_WEB_DIST` another UI build than `web/dist`.
- `pnpm --dir e2e typecheck` checks the tests' types; CI runs it too.

## Writing a test

Put it in `tests/`, in a file named `*.spec.ts`, and import `test` and `expect` from `../harness/fixtures`, not from `@playwright/test`. Ask for the fixture that matches the state the test starts from:

| Fixture | The test starts with |
|---|---|
| `instance` | a fresh server, not set up. `instance.setupToken` is the token from its log, `instance.log()` the log so far. |
| `administrator` | the server set up through the API, with a synthetic administrator (`username`, `password`); the browser is not signed in. |
| `signedIn` | as `administrator`, with the page's browser signed in. |
| `fakeJobs` | as `signedIn`, with `fakeJobs.queue({...})` to queue the development fake job through the API and `fakeJobs.get(id)` to read a job. The file must turn the fake job on, below. |

`page.goto("/archive")` opens a screen of that test's server: `baseURL` is its address.

```ts
import { expect, test } from "../harness/fixtures";

test("the Activity screen is empty", async ({ page, signedIn }) => {
  await page.goto("/activity");
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
});
```

- Find elements by role and accessible name, or by label (`getByRole`, `getByLabel`), as a person using a screen reader would. No CSS classes or test ids.
- Synthetic data only: no real artist names, set titles, video IDs or media.
- A test must not depend on another. Each has its own server, so they run in parallel.

### Starting the server with other settings

`instanceOptions` adds environment variables to the server a test starts, after the harness's own:

```ts
test.use({ instanceOptions: { env: { BOARDTAPE__SOME__SETTING: "value" } } });
```

### Jobs, and restarting the server

The server registers no job kind of its own yet, so a test of the job machinery uses the development fake job (`packages/server/src/boardtape/jobs/fake.py`). It is off unless the server runs with `development.fake_jobs`, which a file turns on for its own tests:

```ts
import { FAKE_JOBS_ENV, test } from "../harness/fixtures";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV } });

test("a job runs", async ({ page, fakeJobs }) => {
  const job = await fakeJobs.queue({ steps: 3, step_seconds: 0.2, fail_runs: 0, warn: false });
  await page.goto(`/activity/${job.id}`);
});
```

`steps` and `step_seconds` set how long it runs (long enough to cancel it), `fail_runs` how many of its runs fail before one succeeds, and `warn` whether it logs a warning. `depends_on` makes it wait for another job.

`instance.restart()` stops the server cleanly, as an operator would, and starts it again on the same address and data directory with the same settings, so the browser's page and session carry on. `tests/m3-activity-fake-job.spec.ts` uses it for milestone M3's exit.

### Adding a fixture

Add it to `harness/fixtures.ts`, in the `Fixtures` interface and in `base.extend`, built on the fixtures above. For example, `fakeJobs` takes `signedIn` and `page`, calls the API with `page.request` (which carries the browser's cookie), and `use()`s what it made. Keep anything that starts or configures the server in `harness/instance.ts`.

## What is not here

Home Assistant's app mode. Its requests must come from the Supervisor's address with the Supervisor's headers, which a browser cannot send. The server tests (`packages/server/tests/test_home_assistant_sign_in.py`) and the owner's check on the Home Assistant development VM cover it.
