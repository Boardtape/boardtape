# Browser end-to-end tests

These tests drive the real UI in headless Chromium, Firefox and WebKit against a real `boardtape serve`, with [Playwright](https://playwright.dev/). They are PRD-0001's browser checks: S1, from a fresh install, through the setup wizard and its first library, to a signed-in, empty Archive; and S2, from a pasted URL to a published `.m4a` with tags and artwork and a notified player. CI runs them in the `e2e-engine` jobs of `.github/workflows/ci.yml`, one engine a job, and its required `e2e` check passes when all three pass.

Every test runs in six projects: each engine at a desktop width (`chromium`, `firefox`, `webkit`), and at 360 pixels wide, the narrowest window every screen must work in (`chromium-360`, `firefox-360`, `webkit-360`; PRD-0001 UI-2 and UI-4). The 360 pixel projects are narrow windows, not emulated phones, since Firefox has no mobile emulation.

Each test starts its own server on a free port of `127.0.0.1`, with its own temporary data directory and SQLite database. The server serves the UI built in `web/dist`. Nothing in your environment configures it: the harness drops every `BOARDTAPE_` variable and starts it in its data directory, so your `config.yaml` and your database are never read. The browser can reach only that server; any other request is aborted, and fails the test (PRD-0001 SEC-2), as does anything a page's Content Security Policy refuses. A test that serves another origin itself, such as the stand-in tracklist page of the bookmarklet's tests, does so with a route of its own, which Playwright tries first.

## Running them

From the repository root:

```bash
uv sync
pnpm --dir web install && pnpm --dir web build
pnpm --dir e2e install
pnpm --dir e2e install-browser
pnpm --dir e2e test
```

`install-browser` downloads the Chromium headless shell, Firefox and WebKit that the locked `@playwright/test` version names, once, into Playwright's cache. On Linux, Firefox and WebKit also need system libraries: `pnpm --dir e2e exec playwright install-deps firefox webkit`, which asks for `sudo`. Build the UI again after changing it: the tests run the build, not the source. `pnpm test` builds the bookmarklet into the server's package by itself.

- `pnpm --dir e2e test --project=firefox` runs one project, and `--project='webkit*'` one engine at both widths, as CI does.
- `pnpm --dir e2e test --headed` (or `--ui`) shows the browser; in Chromium that needs the full browser, `pnpm --dir e2e exec playwright install chromium`.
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
| `elsewhere` | nothing more: what the browser tried to reach beyond the instance so far, `requests` and `violations`. Every test fails unless both are empty at its end; `tests/sec2-no-other-origin.spec.ts` reads and empties them to show that they are filled. |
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
- It must pass in every engine and at both widths. Where the UI differs by width on purpose, ask the harness, as `expectSignedIn` (`harness/shell.ts`) does for the masthead, which drops the signed-in name below 40rem. `browserName` says which engine runs; use it only for what Playwright itself can do in one engine and not another, such as reading the clipboard.

### Starting the server with other settings

`instanceOptions` adds environment variables to the server a test starts, after the harness's own:

```ts
test.use({ instanceOptions: { env: { BOARDTAPE__SOME__SETTING: "value" } } });
```

### The pipeline, with the stand-in source

A test that adds a recording uses the stand-in source, the SDK's fake source, which serves synthetic recordings at `https://fake.invalid/...` and downloads generated audio, so nothing reaches the network. `harness/stand-in-source.ts` installs it in the server's plugin install directory (`<data_dir>/plugins`) before the server starts, as the `fake` source plugin, the way a third-party plugin is installed. A file turns it on for its own tests with the instance's `prepare` option, which is called with the data directory before the server first starts:

```ts
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });
```

The test then creates a source instance of it, through `POST /api/v1/plugins/instances` with `kind: "source"` and `plugin: STAND_IN.plugin`: a third-party plugin never gets an instance by itself. The server's own YouTube source instance, which every fresh install has (PRD-0001 SRC-9), is there too; the tests check it and its offline recognition of a YouTube address, but never ask it to fetch, since that would reach YouTube. The pipeline probes and renders with `ffmpeg` and `ffprobe`, which must be on `PATH`. `tests/s2-url-to-published-file.spec.ts` is S2.

### The webhook player, with a test receiver

The `webhookReceiver` fixture is a receiver for the webhook player's signed JSON on a free port of `127.0.0.1` (`harness/webhook-receiver.ts`). It checks each delivery as the README's *Players* section tells a receiver to: the signature over the raw body, the timestamp, a replayed id, and that the body matches the headers. A test creates a `webhook` player instance with `config: { url: webhookReceiver.url }` and `secrets: { secret: WEBHOOK_SECRET }`, names it in its library's `player_instance_ids`, and reads `webhookReceiver.accepted` (and `rejected`, the reasons). The notify job waits 15 seconds after the first published change before it sends, so wait for a delivery with `expect.poll`, not a fixed sleep. A test that uses it attaches what its receiver got, `webhook-deliveries.json`.

### Jobs, and restarting the server

A test of the job machinery alone uses the development fake job (`packages/server/src/boardtape/jobs/fake.py`). It is off unless the server runs with `development.fake_jobs`, which a file turns on for its own tests:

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

### Inside a stand-in for Home Assistant, and measuring

`openInHomeAssistant(page, path, theme)` (`harness/home-assistant.ts`) opens a screen in a frame of a stand-in page that carries a Home Assistant theme's variables, and returns the frame. `LIGHT` and `DARK` have the default theme's colours; the other two are synthetic themes with a secondary text colour below WCAG AA. `harness/measure.ts` measures what the browser drew: `smallTargets` lists the pointer targets under 44 by 44 pixels, by where a click lands, and `lowContrast` the texts below AA. `fillArchive` (`harness/archive.ts`) puts something on every screen first. `zoomedFields` lists the fields an iPhone would zoom into, whose text is under 16 pixels. `screens` (`harness/screens.ts`) lists every screen of a filled archive; add a new screen there. `tests/ui3-ha7-targets-and-theme.spec.ts` uses most of these.

### Adding a fixture

Add it to `harness/fixtures.ts`, in the `Fixtures` interface and in `base.extend`, built on the fixtures above. For example, `fakeJobs` takes `signedIn` and `page`, calls the API with `page.request` (which carries the browser's cookie), and `use()`s what it made. Keep anything that starts or configures the server in `harness/instance.ts`.

## What is not here

Home Assistant's app mode. The stand-in above shows only how the UI looks in a Home Assistant theme. App mode's requests must come from the Supervisor's address with the Supervisor's headers, which a browser cannot send. The server tests (`packages/server/tests/test_home_assistant_sign_in.py`) and the owner's check on the Home Assistant development VM cover it.
