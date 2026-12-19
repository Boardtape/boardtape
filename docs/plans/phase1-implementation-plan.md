<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Phase 1 implementation plan (v0.1)

- **Status:** draft (2026-12-15). Owner and approver: the engineering lead ([planning process](../process.md#4-delivery)).
- **Baseline:** `main` at `ad64e44`. Re-planned after M0 (2026-12-16) and after M1 (2026-12-18, against `main` at `6ac2c8c`). M4 re-planned after M3 (2026-12-18, against `main` at `917dfae`).
- **Implements:** [PRD-0001](../prd/0001-phase1-v0.1.md), revision 12. Requirement IDs such as `ING-6` refer to it.
- **Constrained by:** the accepted ADRs in [`docs/adr/`](../adr/), including ADR-0007 to ADR-0023, accepted on 2026-12-16, and ADR-0024, accepted on 2026-12-18.

This plan orders the Phase 1 work into nine milestones. Each milestone lists its work packages, the files they touch, the requirements they satisfy and how to verify them. A work package is sized to be one pull request, or a short stack of them.

This first draft was written alongside the PRD, to show that the requirements can be ordered and built. It belongs to engineering from here. File, module and table names for code that does not exist yet are suggestions, and so is the technical approach in each work package: engineering may change any of them, and records the significant choices as ADRs. What binds is the requirement IDs each milestone must satisfy and the fact that each has a check.

## How the work is organised

**Rules for every pull request**

1. `main` stays releasable: every merge passes the CI lint, test, migrations, web, clients, package and docker jobs.
2. No test contacts YouTube or 1001tracklists. Pipeline tests use the fake source plugin from M3.
3. A pull request that adds a route adds its `authorize()` call, its API test and its OpenAPI entry in the same change.
4. A pull request that changes user-visible behaviour adds a line under *Unreleased* in `CHANGELOG.md`.
5. A requirement is done when its automated test exists and passes, not when the code is written.
6. Server code and its tests import only the SDK's public surface: `boardtape_sdk` and `boardtape_sdk.testing` ([ADR-0013](../adr/0013-sdk-public-surface.md)). `packages/server/tests/test_sdk_surface.py` fails on any other SDK import.
7. Every route and every screen builds its URLs from the path prefix: `api.ui.url_prefix(scope)` on the server, `url()` from `web/src/lib/prefix.ts` in the UI ([ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 8). Tests fail on a root-absolute URL.
8. A file the server must keep private, such as a key or a backup, is created with `boardtape.private_files` (SEC-9).
9. A work package that implements a built-in plugin still written as a `Phase1Plugin` stub stops subclassing it, adds its entry point back in `packages/server/pyproject.toml`, updates `EXPECTED` and the stub set in `packages/server/tests/test_plugins.py`, and adds a test class that runs its kind's contract suite from `boardtape_sdk.testing.contracts` (PRD section 11.1).
10. Each startup step is a named function called from `create_app`'s lifespan, in this order: the engine, plugin discovery, then the worker and the scheduler (M3). `serve` migrates the database before the server starts, so before all of them.

**Tracks.** From M2 onward, three tracks can run in parallel with little overlap in files:

| Track | Owns |
|---|---|
| **Core** | `packages/sdk`, `packages/server/src/boardtape/{db,jobs,pipeline,auth,secrets}` |
| **Plugins** | `packages/server/src/boardtape/builtin/*`, `renditions`, `storage`, `chapters` |
| **Web** | `web/`, `clients/bookmarklet`, the browser end-to-end tests |

API routes belong to the track whose feature they expose; the Web track consumes them through the generated client only.

**Order and dependencies**

```mermaid
flowchart LR
    M0["M0 Decisions<br/>and hygiene"] --> M1["M1 Foundations"]
    M1 --> M2["M2 Accounts<br/>and shell"]
    M1 --> M3["M3 Jobs"]
    M2 --> M4["M4 First<br/>vertical slice"]
    M3 --> M4
    M4 --> M5["M5 Tracklists<br/>and chapters"]
    M4 --> M6["M6 Delivery<br/>and upkeep"]
    M5 --> M7["M7 Settings and<br/>diagnostics"]
    M6 --> M7
    M7 --> M8["M8 Hardening<br/>and release"]
```

M2 and M3 run in parallel. So do M5 and M6. M4 is the first point at which the product does something for a user, and the first alpha worth publishing after `0.1.0a1`.

**Pre-releases**

| Tag | After | Contents |
|---|---|---|
| `0.1.0a2` | M4 | A pasted URL becomes a published file. |
| `0.1.0a3` | M6 | Tracklists, players, subscriptions, import. |
| `0.1.0b1` | M7 | Feature complete, and the first build of the Home Assistant app offered to testers. Schema 0001 is frozen from here. |
| `0.1.0rc1` | M8 checks pass | Release candidate. |
| `0.1.0` | exit criteria met | First stable release; `:latest` starts to exist. |

## M0. Decisions and hygiene

**Goal.** Nothing below is built on an undecided interface, and the repository's own documents agree with each other.

| # | Work package | Files | Verify |
|---|---|---|---|
| 0.1 | Decide ADR-0007 to ADR-0022. Each carries a recommendation, which is the default outcome; PRD section 6.1 lists the requirements to revisit if one is decided otherwise. The ADRs with an SDK or schema deadline come first: 0007 to 0009, 0011 to 0013, 0015, 0017 to 0019. | `docs/adr/0007-*.md` to `docs/adr/0022-*.md` | Each has a dated *Decision* and a status of accepted or rejected. |
| 0.2 | Approve PRD-0001 revision 2, including decisions PD-1 to PD-14, and answer its open questions. | `docs/prd/0001-phase1-v0.1.md` | Status reads accepted; section 14 is empty or each question has an answer. |
| 0.3 | Run the Music Assistant spike and record its outcome. Launch depends on it (PRD PD-1), so it runs before any other spike. Besides the scoped rescan, record what Music Assistant shows for a published set: its tags, its artwork, and whether its chapters are visible or seekable, and whether that depends on the kind of content the library folder is set to. | `docs/adr/0001-architecture.md`, `docs/README.md` | The spike table shows an outcome. Resolves PLY-5; if chapters are invisible in Music Assistant, the product owner decides whether that matters for launch. |
| 0.4 | Fix `_database_failure` for a driver error with an empty message. | `packages/server/src/boardtape/cli/__init__.py` (line 141), `packages/server/tests/test_cli.py` | A new test with an empty-message driver error gets a one-line error and exit code 1. |
| 0.5 | Turn an out-of-range `start_ms` into a `PlanError`, and bound `EntryTime.start_ms`. | `packages/server/src/boardtape/chapters/planner.py` (line 77), `packages/sdk/src/boardtape_sdk/models.py`, `packages/server/tests/test_chapters_robustness.py` | A new test with `start_ms = 10**400` gets `PlanError`, not `OverflowError`. |
| 0.6 | Bring the remaining documents into agreement with the code: say in the README that plugin quarantine arrives with the registry's wiring; document `web.dist`, `server.forwarded_allow_ips`, `BOARDTAPE_FFMPEG` and `BOARDTAPE_FFPROBE`; correct ADR-0004's "2 MB" to 2 MiB; add `ffmpeg-source` to ADR-0001's release table; fix the stale idna comment. | `README.md`, `docs/adr/0001-architecture.md`, `docs/adr/0004-bookmarklet-handoff.md`, `packages/server/src/boardtape/config/settings.py` | `uv run reuse lint` passes; every relative link resolves. |
| 0.7 | Give both packages a `.dev` version between releases, as `docs/releasing.md` describes, or correct that document. | `packages/*/pyproject.toml`, `uv.lock`, `docs/releasing.md` | `python3 scripts/check_pins.py` passes. |
| 0.8 | Spike: serving inside Home Assistant. On a real Home Assistant OS install, run a test app that serves a page and a live event stream under the Ingress path; record what the app receives (path, headers, user identity), how framing and cookies behave, and whether a top-level link from another site, such as the bookmarklet's, can reach a page inside Home Assistant with its fragment intact. | `docs/spikes/2026-12-home-assistant-ingress.md` (new) | A report with the question, method, pass criteria and outcome, per the [planning process](../process.md#3-technical-decisions). Resolves the approach for HA-7, HA-8 and HA-11. |
| 0.9 | ADR: serving Boardtape inside Home Assistant. Decides the path prefix, which origin may frame the UI and how a standalone install stays unframeable, how Home Assistant's sign-in is trusted and from where, and how the bookmarklet reaches Ingest. Supersedes the conflicting parts of ADR-0004 and the framing rule in `SECURITY.md`. Needs the product owner's approval as well ([escalation rule](../process.md#escalation)). | `docs/adr/0023-*.md` (new) | Accepted before M1's work package 1.8 starts. |

**Exit.** The PRD is accepted, the Music Assistant and Home Assistant spikes have outcomes, ADR-0023 is accepted, and the ADRs with an SDK or schema deadline are decided. Work packages 0.4 to 0.7 do not wait for the rest and can merge at once.

**Done (2026-12-16).** Every work package in M0 is merged and its milestone is closed. The re-plan after it changed work packages 1.4, 1.8 and 2.10 to follow [ADR-0023](../adr/0023-serving-inside-home-assistant.md).

## M1. Foundations

**Goal.** The SDK surface and the database schema that everything else is written against.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 1.1 | Apply the SDK decisions: open strings for stored values (ADR-0007); milliseconds and `None` for absent values; the `StorageDriver` additions (`trash`, `restore`, reserved range read) and its stated semantics; the job-context changes (sync `progress`, `emit_warning` with a message, one home for secrets, per-instance rate limit); the `SourcePlugin` changes; curated top-level exports; error subclasses with fixed codes; the capability vocabulary. | `packages/sdk/src/boardtape_sdk/**`, `packages/sdk/tests/**` | ADR-0007 to ADR-0009, ADR-0011 to ADR-0013 | `uv run pytest packages/sdk`; `uv run pyright`. |
| 1.2 | Contract suites for sources, setlist providers and players, beside the existing storage one, and a fake of each kind. The fake source yields items, metadata and a small generated `.m4a` with no network. | `packages/sdk/src/boardtape_sdk/testing/**` | PRD 11.1 | Each fake passes its own contract suite. |
| 1.3 | One core exception base with `code` and `retryable`; a UTC column type; the simplified migration target (ADR-0017, ADR-0006 *Simplifications*). | `packages/server/src/boardtape/errors.py` (new), `db/types.py` (new), `db/migrate.py` | ADR-0006, *Before schema 0001* | `uv run pytest packages/server/tests/test_engine.py packages/server/tests/test_migrations.py`. |
| 1.4 | Schema 0001 as one migration. Tables from ADR-0003 (`users`, `libraries`, `library_members`, `invitations`, `api_keys`, `audit_log`) and ADR-0002 (`jobs`, `schedules`), plus `sessions`, `plugin_instances`, `secrets`, `subscriptions`, `performances`, `recordings`, `tracklists`, `publications`, `publication_files`, `job_logs` and `deliveries`. Every library-scoped row carries `library_id`; every user-created row carries `created_by`. `users` has a nullable, unique Home Assistant user id, for the users that Home Assistant's sign-in creates ([ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 15). | `packages/server/src/boardtape/db/models.py`, `db/alembic/versions/0001_*.py`, `docs/database.md` | ADR-0003, ADR-0023; LIB-1, SET-1, PIPE-1, REC-7, HA-8 | CI's migration round trip on SQLite and PostgreSQL; `boardtape migrate --check` finds no drift. |
| 1.5 | Move tool paths and the working directory into settings; rename the Compose-only variables to a prefix the server never reads; create database files and backups with a private mode. | `config/settings.py`, `media/probe.py`, `deploy/compose/*`, `scripts/check_pins.py`, `README.md` | SEC-9, PERF-5 | `uv run pytest packages/server/tests/test_settings.py`; the docker smoke test. |
| 1.6 | Put `/data/plugins` on `sys.path` at startup (ADR-0015), call plugin discovery from the application factory, hold the result on application state, and stop registering plugins that do nothing. | `api/app.py`, `plugins/registry.py`, `builtin/_skeleton.py`, `packages/server/pyproject.toml` | CFG-4 | A test installs a plugin whose import raises: the application still starts and lists it as failed to load. |
| 1.7 | Startup migration on SQLite with a kept backup; refusal on PostgreSQL when behind; `migrate --down` refuses a full reset. | `cli/__init__.py`, `db/migrate.py`, `packages/server/tests/test_cli.py`, `.github/workflows/ci.yml` | CLI-2, CLI-3 | New CLI tests; the CI migrations job uses a test-only reset in place of `--down base`. |
| 1.8 | Serve the API and the UI correctly under a path prefix, and apply the framing rule, as [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decides in decisions 1 to 8 and 10 to 12: the `home_assistant.enabled` setting; which requests are Ingress requests, and the identity and Ingress headers removed from every other; the startup refusal when `server.forwarded_allow_ips` is set in app mode; the prefix from `X-Ingress-Path`; a UI built with relative URLs that the server makes absolute in `index.html`, with `cut-opener.js` loaded by a relative URL; and `frame-ancestors 'self'` only on responses to Ingress requests. Doing this before any screen exists means every screen is built prefix-aware. | `config/settings.py`, `api/app.py`, `api/ui.py`, `api/guards.py`, `api/security.py`, `web/vite.config.ts`, `web/index.html`, `web/src/**` | SEC-1, HA-7, HA-9 | Tests serve the placeholder UI and the API under a prefix and at the root, and fail on a root-absolute URL in either; a forged Ingress request, from any address but `172.30.32.2` or with malformed headers, gets the standalone treatment, headers removed; a standalone install, and every response but one to an Ingress request, still refuses framing. |
| 1.9 | Move `packages/sdk` to Apache-2.0 (ADR-0014): its licence files and package metadata, `REUSE.toml`, the CI check that compares the SDK's licence copies with the root `LICENSE`, and `THIRD_PARTY_LICENSES.md` where it names the SDK. The server and everything else stay AGPL-3.0-or-later. | `packages/sdk/LICENSE`, `packages/sdk/NOTICE`, `packages/sdk/pyproject.toml`, `REUSE.toml`, `.github/workflows/ci.yml` | ADR-0014 | `uv run reuse lint`; the built SDK wheel declares Apache-2.0 and carries its text. |

**Schema policy.** Until `0.1.0b1`, later milestones may add migration revisions. Before `0.1.0b1` they are squashed into 0001, so that the first migration a real user runs is the one they keep. Alphas say in their release notes that their databases are not upgradable.

**Exit.** `boardtape-sdk` builds with the new surface, every table exists, the server starts with plugins discovered, and nothing user-visible has changed yet.

**Done (2026-12-18).** Every work package in M1 is merged, in pull requests [#77](https://github.com/Boardtape/boardtape/pull/77) to [#85](https://github.com/Boardtape/boardtape/pull/85), and its milestone is closed. What was built differs from the table above in these ways, and the work packages that follow are re-planned to match:

- **The SDK (1.1, 1.2).** `StorageDriver` has `purge(trash_id)` beside `trash` and `restore`. `trash(key)` returns an opaque trash id, and `restore(trash_id, key)` takes it with the key to restore to. The CUE timecode module moved into the server, as `boardtape.chapters.timecode`. Fakes and contract suites exist for every plugin kind; no built-in plugin runs one yet.
- **Schema 0001 (1.4)** has one table the plan did not list, `player_targets`, because a player instance can serve more than one library (LIB-1). It stores no IP address, user agent or email, which the product owner confirmed [on #81](https://github.com/Boardtape/boardtape/pull/81#issuecomment-7845988711), with integer ids and the columns below. It leaves five columns to the work packages that design them, as revisions before `0.1.0b1`: whether `jobs.dedupe_key` is unique among active jobs (3.1), the secrets key's id or version (4.2), the working copy that REC-6 needs (4.5), where an uploaded artwork lives (5.8), and the subscription title filter of SUB-7 (6.4). `publication_files.trash_key` holds the trash id from the storage driver.
- **Settings and files (1.5).** Tool paths are `tools.ffmpeg` and `tools.ffprobe`, job scratch space is `work_dir` (by default `<data_dir>/work`), and the Compose variables are `BT_*`. `boardtape.private_files` creates the database, its directory and its backups.
- **Plugins (1.6).** The install directory is `plugins` under `data_dir`, which is `/data/plugins` in the image. It is appended to `sys.path`, and `.pth` files in it are not run; the product owner confirmed both on [#83](https://github.com/Boardtape/boardtape/pull/83). Discovery runs in `create_app`'s lifespan, and its result is `app.state.plugins`. Only `1001tracklists` is registered: the six built-in stubs lost their entry points until the work packages that implement them.
- **Migration (1.7)** runs in `serve` before the server starts, not in `create_app`, so it comes before discovery.
- **The prefix (1.8).** Decision 9 and the `window.top` module of decision 25 of [ADR-0023](../adr/0023-serving-inside-home-assistant.md) are left to 2.7, and the host check of decision 18 to 2.10.

The risk of three tracks colliding in `cli/__init__.py`, `api/app.py` and `db/models.py` did not become an M1 work package. It is now work package 2.11, for the CLI only; see [Risks to the plan](#risks-to-the-plan). The re-plan after M1 also adds rules 6 to 10 to [How the work is organised](#how-the-work-is-organised), and updates the work packages from M2 to M8 that build on what M1 built.

## M2. Accounts and the application shell

**Goal.** A person can set up an instance, sign in and see four empty screens. Runs in parallel with M3.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 2.1 | Password hashing, server-side sessions in the `sessions` table, the session cookie, sign-in throttling. A session row holds the token's hash, its expiry and its last use; schema 0001 stores no IP address or user agent, and a change that needs one goes to the product owner first ([escalation](../process.md#escalation)). | `auth/passwords.py`, `auth/sessions.py`, `auth/throttle.py` (new) | AUTH-1 to AUTH-5 | Unit tests for each rule, including cookie flags over HTTP and HTTPS. |
| 2.2 | `authorize(actor, action, resource)`, the actor dependency, and the test that enumerates routes. The actor comes from a session or an API key, and from 2.10 on from Home Assistant's identity on an Ingress request. | `auth/authorize.py`, `api/deps.py` (new), `packages/server/tests/test_authz_coverage.py` (new) | AUTH-6, SEC-3 | The enumeration test fails when a route is added without a check. |
| 2.3 | The setup token, the setup routes and their host rule; the redirect or `503` before setup; the closed state. `serve` prints the token. In app mode no token is created or printed and the setup routes answer `404` ([ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 17). | `auth/setup.py`, `api/v1/setup.py` (new), `cli/serve.py` | SETUP-1 to SETUP-5, HA-8 | API tests: wrong, missing and reused token; five failures; non-loopback host; setup routes answer `404` afterwards and in app mode. |
| 2.4 | Sign-in, sign-out, change password, end other sessions; API keys; the audit log writer and its read route, over the `audit_log` table. | `api/v1/auth.py`, `auth/keys.py`, `auth/audit.py` (new) | AUTH-5, AUTH-7 to AUTH-9 | API tests; the secrets-in-output test of SEC-7 starts here and grows with each milestone. |
| 2.5 | `create-admin` and `reset-password`, each in its own module of the CLI. | `cli/create_admin.py`, `cli/reset_password.py` (new), `packages/server/tests/test_cli.py` | CLI-1, CLI-4, CLI-5, CLI-8 | CLI tests with a prompt and with `--password-stdin`. |
| 2.6 | The generated API client and its freshness check; the OpenAPI diff job. Generate from the schema that `app.openapi()` builds, not from the served route, which adds a `servers` entry for the request's prefix. | `web/src/api/**`, `web/package.json`, `.github/workflows/ci.yml` | API-1, API-2 | CI fails on a schema change without a regenerated client. |
| 2.7 | The shell: routing with one URL per screen, navigation, the theme choice, the sign-in and setup pages, the not-found page, an error boundary, and the shared components (table that stacks, form field with error, confirm dialog, status badge). Every URL through `url()` from `web/src/lib/prefix.ts`. From [ADR-0023](../adr/0023-serving-inside-home-assistant.md): decision 9, the two messages that keep Home Assistant's address in step with the screen; and decision 25, the one module that names `window.top` or `window.parent`, with its test, including `window.top.opener` in `cut-opener.js` and following Home Assistant's dark mode for the theme choice. Inside Home Assistant the shell shows *Signed in through Home Assistant* in place of *Sign out* (decision 17). | `web/src/**`, `web/public/cut-opener.js` | UI-1 to UI-8, PD-2, SEC-1, SEC-2, SEC-6, HA-7 | `pnpm --dir web test`, with a test that fails on any other reference to `window.top` or `window.parent`; an automated accessibility scan of each page. |
| 2.8 | The browser end-to-end harness, with the first test: fresh instance to signed-in empty Archive. The test reads the setup token from `serve`'s log. | `e2e/**` (new), `.github/workflows/ci.yml` | S1 | The job runs in CI against the built UI and a temporary data directory. |
| 2.9 | Error shapes with stable codes, built on `boardtape.errors.BoardtapeError` and its `ErrorFields` (`code`, `message`, `hint`, `retryable`), for routes and for the guards' and the 500 handler's answers, which `api.guards.json_error` gives today with a bare `detail`; cursor paging helpers. | `api/errors.py`, `api/paging.py` (new), `api/guards.py`, `api/app.py` | API-3, API-4 | API tests, including a guard's refusal and an unhandled error. |
| 2.10 | Accept Home Assistant's sign-in for requests that really come through Home Assistant, as [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decides in decisions 13 to 18: administrators only, one Boardtape user per Home Assistant user (the unique `users.home_assistant_user_id` of schema 0001), no Boardtape session or setup inside Home Assistant, and the host check for Ingress requests. Work package 1.8 has already told an Ingress request from a forged one, which gets no sign-in; `api.ingress.ingress_of(scope)` says which a request is. | `auth/home_assistant.py` (new), `api/deps.py`, `api/guards.py` | HA-8, HA-9, PD-11, PD-12, SEC-1 | Tests with requests from the trusted address and from elsewhere, with and without the identity headers. A DNS-rebinding test on the [development VM](../development/home-assistant-dev-vm.md): a page on a name that resolves to Home Assistant, but is not Home Assistant's own, gets no answer from Boardtape through Home Assistant ([#63](https://github.com/Boardtape/boardtape/issues/63)). |
| 2.11 | Split the CLI into one module per command (`serve`, `migrate`, `version`), with the shared helpers in one module beside them and `cli/__init__.py` holding only the Typer application. No change in behaviour. It goes first, because 2.3, 2.5 and 3.6 change the CLI in parallel, and 6.7 and 7.2 add commands later. | `cli/**` | none | `test_cli.py` passes unchanged; `boardtape --help` lists the same commands with the same options. |

**Order.** 2.11 and 2.9 come first: neither needs anything else, and most of the others build on them. Then 2.1 and 2.2. Then 2.3, 2.4, 2.5 and 2.6 in parallel. 2.7 can start once 2.6 has generated the client, building against a mock server until 2.3 and 2.4 merge. 2.10 needs 2.2 and 2.3. 2.8 comes last, once 2.3, 2.4 and 2.7 have merged.

**Exit.** S1 passes in CI.

## M3. Jobs

**Goal.** Durable background work that the UI can watch. Runs in parallel with M2.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 3.1 | The `JobBackend` protocol and its database implementation: enqueue with a dedupe key and dependencies, lease, heartbeat, progress, complete, fail, cancel. Every write is fenced as ADR-0002 specifies. A failure is stored in `jobs.error` as `ErrorFields`, through `boardtape.errors.error_fields`. Decide whether `jobs.dedupe_key` is unique among active jobs, which schema 0001 left as a plain index, and add the revision if it is. | `jobs/backend.py`, `jobs/db_backend.py` (new), `db/models.py`, `db/alembic/versions/**` | REL-1, PIPE-3 | The fence cases from `scripts/spikes/sqlite_leasing.py`, ported to tests, on SQLite and PostgreSQL. |
| 3.2 | The worker: concurrency limits, the job context, coalesced progress, retry with backoff, permanent against transient failure, shutdown with a grace period. The context is the one ADR-0011 decides and the SDK's `FakeJobContext` models: a sync `progress`, `emit_warning(code, message, hint=...)`, the read-only `cancelled` flag, and no secrets. Each job's scratch space is under `work_dir` (ADR-0016), created with `make_private_dir`. | `jobs/worker.py`, `jobs/context.py` (new) | REL-2, REL-3, PERF-2 | Tests with a fake clock; a killed-worker test reclaims the job once. |
| 3.3 | In-process events and the SSE route. A stream holds no database connection. Every stream ends from the server at most 4 minutes after it opened, with a final event that tells the client to reconnect ([ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 20). | `jobs/events.py`, `api/v1/events.py` (new) | ACT-4, PERF-1, HA-8 | A test opens more streams than the pool has connections and still reads the API; a test with a fake clock sees a stream end with the reconnect event. |
| 3.4 | The scheduler tick over `schedules`, with one catch-up run after downtime. | `jobs/scheduler.py` (new) | SUB-1, SUB-6 | Tests with a fake clock across a simulated outage. |
| 3.5 | Job routes: list, detail, log, retry, cancel. Redaction on write to the job log. Retention. | `api/v1/jobs.py`, `jobs/redact.py` (new) | ACT-1 to ACT-3, ACT-6, ACT-7, SEC-7 | API tests; the secrets-in-output test covers job logs. |
| 3.6 | Run the worker and the scheduler inside `serve`; report both in health. Each starts from `create_app`'s lifespan, as its own named function after plugin discovery, and stops before the engine is disposed. | `cli/serve.py`, `api/app.py`, `api/v1/system.py` | OPS-3 | The docker smoke test checks the richer health body. |
| 3.7 | The Activity screen: list, filters, detail, live updates, the stale-stream state, retry and cancel. The UI reconnects on its own, not through `EventSource`'s retries, as [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 21 decides. | `web/src/routes/activity/**` | ACT-1 to ACT-8, HA-8 | Component tests for reconnect and snapshot refresh; an end-to-end test with a fake job. |

**Exit.** A fake job can be queued, watched live in Activity, cancelled, failed and retried, and survives a restart.

## M4. First vertical slice: URL to published file

**Goal.** Success criterion S2 up to the published file: a pasted URL becomes a published `.m4a` with tags and artwork, with no further input after confirmation. The rest of S2, notifying the configured player, needs the notify job and a player, and comes in M6. Needs M2 and M3.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 4.1 | The local storage driver over the atomic helpers, with the library marker, case-folded conflict detection, and the SDK's `trash`, `restore(trash_id, key)` and `purge(trash_id)`. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/storage_local/__init__.py`, `storage/atomic.py`, `packages/server/pyproject.toml` | PUB-2, PUB-8, PUB-9, LIB-3 | The SDK storage contract suite passes for the driver. |
| 4.2 | Secrets at rest and plugin instances: create, configure, validate, health. The key file is created with `create_private_file`, and the secrets key's id or version, which schema 0001 left out, comes with a revision. The registry checks that a source declaring the `resolve` capability has an async `resolve`, as it already does for setlist import and search. | `secrets/` (new), `plugins/instances.py` (new), `plugins/registry.py`, `api/v1/plugins.py` (new), `db/alembic/versions/**` | CFG-3, CFG-5, CFG-6 | API tests; a secret value never appears in any response. |
| 4.3 | Libraries: model, routes, layout templates with a path preview, the genre setting. | `api/v1/libraries.py` (new), `pipeline/layout.py` (new) | LIB-1, LIB-2, LIB-4, LIB-5, PUB-6, PUB-7 | Tests for the template fields, sanitising and collisions. |
| 4.4 | The yt-dlp runner: process group, minimal environment, marker parsing, the four rules of ADR-0005, scrubbing, redaction, the stereo format chain, the disk-space check on `work_dir`. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/source_youtube/runner.py` (new), `builtin/source_youtube/__init__.py`, `argv.py`, `packages/server/pyproject.toml` | SRC-1 to SRC-4, SRC-6, SRC-7, PUB-11, PERF-6 | Tests drive the runner with a stand-in executable that replays the recorded fixtures, and cancel it mid-run; the source contract suite runs against the same stand-in. |
| 4.5 | The pipeline jobs: ingest, download, probe, plan, render, publish. Baseline tags move into the core. Tools come from `tools.ffmpeg` and `tools.ffprobe`. The column for the working copy that REC-6 needs comes with a revision. | `pipeline/**` (new), `renditions/**`, `db/alembic/versions/**` | PIPE-1 to PIPE-5, PUB-1 to PUB-5, SEC-8 | End to end with the fake source into a temporary library; the fault tests of S4 kill the server at each step. |
| 4.6 | The staging sweep at startup and on a timer. | `storage/atomic.py`, `pipeline/sweep.py` (new) | PUB-10 | A test leaves staging files for a dead job and for a live one; only the first set goes. |
| 4.7 | Ingest routes and the URL half of the Ingest screen. The screen's choice of library reuses `useLibraries` (`web/src/lib/libraries.ts`) and `LibraryPicker` (`web/src/lib/LibraryPicker.tsx`), which 4.8 added for this: as a required choice, the picker chooses the only library without asking (LIB-4) and says which it chose. | `api/v1/ingest.py` (new), `web/src/routes/ingest/**` | ING-1 to ING-5, ING-12, ING-13, API-5 | The S2 end-to-end test, up to the published file. |
| 4.8 | The Archive list and a read-only performance page. | `api/v1/performances.py` (new), `web/src/routes/archive/**` | ARC-1 to ARC-3, ARC-5, ARC-6 | A list test with 5,000 seeded performances. |
| 4.9 | The first library in the setup wizard. | `api/v1/setup.py`, `web/src/routes/setup/**` | SETUP-5 | The S1 test extends to create a library. |
| 4.10 | Check who can write the plugin install directory, as [ADR-0024](../adr/0024-plugin-directory-writers.md) decides in decisions 1 to 8: at startup, before the directory is added to `sys.path`, check `data_dir`, the install directory and each entry at its top level, following symbolic links; a path fails when its owner is neither the server's effective user nor root, or when others can write it. Plugins load as before, and one warning per start names the first path that failed, its owner and mode, how many others failed, and the fix. No setting, no new plugin state, and no check on a native Windows install. | `plugins/install.py`, `packages/server/tests/test_plugin_install.py` | CFG-4, OPS-2 | A test makes the install directory, `data_dir` and a top-level entry each writable by others, and each owned by another user, one at a time, and checks the warning and that every plugin still loads; a directory that passes logs nothing. |
| 4.11 | A default YouTube source instance on a fresh install (SRC-9). A named startup step (rule 10) creates an instance of the built-in YouTube source, named *YouTube*, with default settings, when no instance of it has ever been created, through the plugin-instance service of 4.2. It records that it did so, so a deleted default is not created again (CFG-12). It runs the same in Home Assistant app mode. It makes no request and runs no health check. Change request [#174](https://github.com/Boardtape/boardtape/issues/174). | `plugins/defaults.py` (new), `api/app.py` | SRC-9 | Tests on SQLite and PostgreSQL: a fresh server has exactly one *YouTube* instance with default settings, in both modes; a restart creates no second one; a deleted default stays deleted; no outbound request is made at startup. The S2 end-to-end test uses the default instead of creating one. |

**Order.** 4.1, 4.2, 4.4 and 4.10 come first, in parallel: none needs another M4 work package. 4.3 follows 4.1 and 4.2, because a library is held by a storage plugin instance and named by the driver's marker. Then 4.5, which needs 4.1 to 4.3; its tests use the fake source, so it does not wait for 4.4. 4.8 needs only 4.3, because it builds on seeded performances, and 4.9 needs 4.1 and 4.3; both can run beside 4.5. 4.6 needs 4.5, to tell a dead job's staging files from a live one's. 4.7 comes last, once 4.3, 4.4 and 4.5 have merged, because its S2 test drives the whole slice. 4.11, added after M4 started ([#174](https://github.com/Boardtape/boardtape/issues/174)), follows 4.7, whose S2 test it changes to use the default instance.

**Exit.** S2 up to the published file passes in CI, and so does S4 for every pipeline step up to publish. Tag `0.1.0a2`. One manual real-YouTube download on each architecture confirms the runner outside CI.

**Decided.** [ADR-0024](../adr/0024-plugin-directory-writers.md) answers [#86](https://github.com/Boardtape/boardtape/issues/86): the server warns, but still loads plugins, when others can write the plugin install directory. Work package 4.10 builds it, so that `0.1.0a2`, the first published release that loads plugins from the install directory, has the check. Its documentation goes into 8.4.

## M5. Tracklists and chapters

**Goal.** Success criterion S3. Needs M4; runs in parallel with M6.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 5.1 | A source-neutral tracklist schema beside `superset.tracklist/1`, in the parser and the bookmarklet extractor. | `builtin/setlist_1001tl/parser.py`, `clients/bookmarklet/src/extract.js`, the shared fixture | ING-9 | The shared-fixture tests on both sides. |
| 5.2 | Tracklist storage, the active-tracklist rule, and the import job that can wait on a download. | `pipeline/tracklists.py` (new), `api/v1/tracklists.py` (new) | SET-1, SET-2, SET-7, PD-5, PD-6 | Tests for each ordering of tracklist and recording arrival. |
| 5.3 | The YouTube chapters and description-timestamp provider, fed from stored metadata. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/setlist_youtube/__init__.py`, `packages/server/pyproject.toml` | SET-3 | The setlist contract suite; no network call in the test. |
| 5.4 | The manual provider: JSON and CUE, reading CUE times with `boardtape.chapters.timecode`. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/setlist_manual/__init__.py`, `packages/server/pyproject.toml` | ING-14 | The setlist contract suite; a round trip through the CUE renderer. |
| 5.5 | The tracklist half of Ingest: the fragment hand-off, the fallback reasons, file drop and paste, the preview, picking a recording, refusal messages, a draft that survives sign-in. | `web/src/routes/ingest/**`, `web/src/lib/handoff.ts` (new) | ING-6 to ING-11, ING-13 | Unit tests for bounded inflation and fragment clearing; end-to-end tests for the primary route and each `#paste=` reason. |
| 5.6 | The tracklist submission route with its own body limit. | `api/v1/ingest.py`, `api/app.py` | ING-11, SEC-4 | A 2 MiB document is accepted; a larger one gets `413`; the global limit still applies elsewhere. |
| 5.7 | The chapter editor and the plan preview. | `api/v1/performances.py`, `web/src/routes/archive/editor/**` | SET-4 to SET-8 | Component tests for each validation rule; the S3 end-to-end test. |
| 5.8 | Metadata editing and artwork replacement. Where an uploaded artwork lives, which schema 0001 left open, is decided here, with its revision. | `api/v1/performances.py`, `web/src/routes/archive/**`, `db/alembic/versions/**` | PUB-3, PUB-5, ARC-4 | A republish after an edit rewrites only the changed files. |
| 5.9 | Once a publish succeeds, remove the files its render made, keeping only the working copy; a republish renders again from it. Added by the decision on [#171](https://github.com/Boardtape/boardtape/issues/171). | `pipeline/publish.py`, `pipeline/render.py` | REC-6 | After a successful publish the recording's folder holds only the working copy and the source's thumbnail; a republish after an edit renders and publishes again; a failed publish keeps its render for the retry. |

**Exit.** S3 passes in CI.

## M6. Delivery and upkeep

**Goal.** Players are told, subscriptions run, existing files come in, and the library can be checked and repaired. Needs M4; runs in parallel with M5.

**The performance page's next steps.** Work package 4.8 names each ARC-5 problem on the performance page with a next step, and some of those steps are actions that M6 builds. The product owner decided [on #160](https://github.com/Boardtape/boardtape/pull/160#issuecomment-7858477303) that each work package here that adds such an action puts it beside the problem it repairs, and reviews that problem's text in `web/src/routes/archive/performances.ts` (`problemText`) in the same pull request.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 6.1 | The notify job: batching, debounce, retry, a status of its own. A library's players are its rows in `player_targets`; a retry follows `NotifyResult.retryable` and `retry_after_ms`. | `pipeline/notify.py` (new) | PLY-1, PLY-2, PIPE-2 | A burst of publications causes one notification; a failing player leaves publications published. |
| 6.2 | The webhook player: signed JSON, then templated requests. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/player_webhook/__init__.py`, `packages/server/pyproject.toml`, `README.md` | PLY-3, PLY-4, PLY-7, SEC-5 | The player contract suite; signature and replay tests against a test receiver. |
| 6.3 | The Music Assistant player, per the outcome of work package 0.3, including finding a Music Assistant that runs as a Home Assistant app. It replaces the `Phase1Plugin` stub (rule 9). | `builtin/player_music_assistant/__init__.py`, `packages/server/pyproject.toml`, the Home Assistant documentation page | PLY-5, PLY-6, PLY-8 | The player contract suite against a recorded exchange; a manual check against a real Music Assistant. |
| 6.4 | Subscriptions: model, routes, the discovery job with a stored cursor, the backfill choice, the screen section, and the title filter of SUB-7, whose column comes with a revision. | `pipeline/subscriptions.py` (new), `api/v1/subscriptions.py` (new), `web/src/routes/settings/sources/**`, `db/alembic/versions/**` | SUB-1 to SUB-7, ING-4 | Tests with the fake source across several runs. |
| 6.5 | Reconciliation: the check job, the report, republish as repair, confirmation before overwriting an outside change. It also decides where the performance page's "storage unreachable" comes from. Since 4.8 it is the storage instance's last failed health check, which runs only on request (CFG-5) and can be stale; the product owner accepted that for now [on #160](https://github.com/Boardtape/boardtape/pull/160#issuecomment-7858477303), and asked that this work package decide the final source and that the page show when it was observed. | `pipeline/reconcile.py` (new), `api/v1/performances.py`, `web/src/routes/archive/**` | REC-1 to REC-6, REC-9 | Tests that remove, alter and add files in a temporary library. |
| 6.6 | Delete to trash, restore, purge after retention, through the storage driver's `trash`, `restore(trash_id, key)` and `purge(trash_id)`. `publication_files.trash_key` holds the id that `trash` returned: an opaque value, stored and passed back as it is, never parsed or used as a path. Schema 0001 keeps a trashed file's path unique until the purge. The product owner accepted that only for now, and prefers ([on #81](https://github.com/Boardtape/boardtape/pull/81#issuecomment-7845988711)) that a deleted performance never blocks a new one at its path, and that a restore that would collide is refused with a message that says why. This work package decides it, and changes the unique index on `publication_files` with a revision before `0.1.0b1` if it follows that preference. The purge also removes the recording's folder in the work directory, its working copy included ([#171](https://github.com/Boardtape/boardtape/issues/171)). | `pipeline/trash.py` (new), `api/v1/performances.py`, `db/models.py`, `db/alembic/versions/**` | REC-6, REC-7, REC-8, PUB-7 | Tests; players receive the removal. If it follows the preference: a new performance publishes to a deleted one's path, and restoring the deleted one then is refused with a message that names the other. |
| 6.7 | Local import: the job, the `import-dir` command, the scan in Ingest. It also adds the sentence that an empty Archive uses to explain `import-dir`, the half of ARC-2 that 4.8 left out because the command did not exist yet; the product owner moved it here [on #160](https://github.com/Boardtape/boardtape/pull/160#issuecomment-7858477303). | `pipeline/import_dir.py` (new), `cli/import_dir.py` (new), `builtin/storage_local/detect.py`, `web/src/routes/archive/**` | IMP-1 to IMP-5, CLI-6, ING-15, ARC-2 | CLI tests in a native directory; the same files through a mount in the Compose smoke test. A web test that the empty Archive explains `import-dir`. |
| 6.8 | Moving files after a layout change. | `pipeline/relayout.py` (new) | PUB-12 | Players receive the old and the new paths. |
| 6.9 | A cancelled pipeline step makes its performance *needs attention*, naming the step as cancelled and linking its job, wherever a cancel ends a job: an operator's cancel of a running or a queued step, and a cancelling job whose lease runs out. Not for a deleted performance, or a clean shutdown's release (REL-3). The performance's `attention` in the API comes from its latest failed or cancelled job, with a field that says which; `schema.d.ts` is regenerated. A succeeding step queues the steps after it only when it was itself retried, which closes the window accepted on [#182](https://github.com/Boardtape/boardtape/pull/182) without undoing a cancel of a later waiting step; the job has to record that it was retried. If this needs a second hook in the job backend beside `on_lease_expired`, an ADR is proposed first ([#169](https://github.com/Boardtape/boardtape/pull/169#issuecomment-7867323187)). Added by the decision on [#177](https://github.com/Boardtape/boardtape/issues/177); it changes the same pipeline code as 6.6, so the two do not run at once. | `pipeline/core.py`, `jobs/**`, `api/v1/performances.py`, `web/src/routes/archive/**`, `web/src/api/schema.d.ts` | PIPE-1 | The cancel tests in `test_pipeline.py` and `test_pipeline_faults.py` expect *needs attention*; a retried cancelled step ends *published*; a cancelled waiting step stays cancelled after the step before it succeeds; a clean shutdown leaves the state as it was; an API test for the new field; component tests for the wording. |

**Exit.** S2 passes in full: its end-to-end test goes on to a received, correctly signed webhook, and S4's fault tests cover the notify step. The Compose smoke test runs fake source to published files to a received, correctly signed webhook. Tag `0.1.0a3`.

## M7. Settings and diagnostics

**Goal.** Feature complete. Needs M5 and M6.

| # | Work package | Files | Requirements | Verify |
|---|---|---|---|---|
| 7.1 | The Settings screen's sections, with forms generated from plugin configuration models and write-only secret fields. The plugin list reads what discovery left on `app.state.plugins`, loaded and quarantined: it extends `GET /api/v1/plugins`, which 4.2 added, with quarantined plugins and their load errors, and with *not configured* for a plugin that has no instance, rather than adding a second list in `settings.py` (the product owner, [on #151](https://github.com/Boardtape/boardtape/pull/151#issuecomment-7856770424)). | `web/src/routes/settings/**`, `api/v1/settings.py` (new), `api/v1/plugins.py` | CFG-1 to CFG-6, CFG-11 | Component tests; a secret never reaches the page. |
| 7.2 | The diagnostics report, in the API, the screen and `doctor`. | `diagnostics/` (new), `api/v1/system.py`, `cli/doctor.py` (new) | CFG-10, CLI-7 | The same report from all three; the redaction test covers it. |
| 7.3 | The YouTube section: effective versions, sidecar reachability and version match, cookies with the notice, proxy, `extra_args` errors. | `builtin/source_youtube/**`, `web/src/routes/settings/sources/**` | CFG-8, CFG-9, SRC-3, SRC-5 | Tests against a stand-in sidecar with matching, minor-mismatched and major-mismatched versions. |
| 7.4 | *Update yt-dlp now*. | `builtin/source_youtube/override.py` (new) | SRC-8 | Tests with a local package index: self-test failure, not newer, superseded by a newer image. Once the override lands, S2 (`e2e/tests/s2-url-to-published-file.spec.ts`) runs the default YouTube instance of SRC-9 end to end, against a stand-in yt-dlp that writes real audio. This check comes from the product owner's answer [on #186](https://github.com/Boardtape/boardtape/pull/186#issuecomment-7868657038). |
| 7.5 | The bookmarklet generator, sharing the build script's validation. | `api/v1/bookmarklet.py` (new), `clients/bookmarklet/build.mjs`, `web/src/routes/settings/bookmarklet/**` | CFG-7 | The generated link equals the build script's output for the same origin. |
| 7.6 | The security section: password, sessions, API keys, the audit log. | `web/src/routes/settings/security/**` | AUTH-5, AUTH-7, AUTH-9 | End-to-end tests. |
| 7.7 | Structured logs and the JSON option. | `logging.py` (new), `config/settings.py` | OPS-2 | A test parses every line of a full pipeline run. |
| 7.8 | Squash the migrations into 0001. | `db/alembic/versions/**` | M1 schema policy | The migration round trip; `migrate --check`. |
| 7.9 | Create the Home Assistant app repository (PD-14) with its own branch ruleset, as `docs/process.md` requires for a new repository, and an `AGENTS.md` that points back to this repository's. Package the app there: its configuration pointing at the published image, the shared media folder, data in Home Assistant backups, updates, the PO-token sidecar, and the documentation page. The server side of HA-10's separate port, [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 26, is a pull request in this repository. | a new repository in the Boardtape organisation; the name is engineering's choice (for example `home-assistant-app`); for the port, `api/app.py`, `api/ingress.py`, `cli/serve.py` | HA-1 to HA-6, HA-10, OPS-1, DOC-1 | An install from that repository on Home Assistant OS passes S6 with a stand-in source. |
| 7.10 | The bookmarklet route through Home Assistant, or its explained fallback, per ADR-0023. | `clients/bookmarklet/**`, `web/src/routes/ingest/**`, `web/src/routes/settings/bookmarklet/**` | HA-11, HA-12, CFG-7 | Browser checks for the route chosen; the generator refuses a per-session address. |
| 7.11 | Recruit `0.1.0b1` beta testers with a Raspberry Pi 5 or other arm64 Home Assistant hardware, and supply a script that measures PERF-3 and PERF-4 and prints figures testers can report. | `scripts/measure_performance.py` (new), the Home Assistant documentation page | PERF-3, PERF-4, HA-1 | The script runs against the stand-in source on amd64 and prints both figures; at least one tester has agreed to report before `0.1.0b1` ships. |
| 7.12 | Delete a plugin instance, through `DELETE /api/v1/plugins/instances/{id}` and a *Delete* action on the Settings screen. It is refused while a library, subscription or player uses the instance, and the refusal names them; schema 0001 cascades a player's targets, so they are checked before deleting. Deleting closes the live plugin object, removes the instance's secrets and records an audit entry. A player's deliveries outlive it: a revision makes `deliveries.player_instance_id` nullable with `ON DELETE SET NULL` and keeps enough to say which player a delivery went to; it lands before 7.8 squashes the migrations. Change request [#154](https://github.com/Boardtape/boardtape/issues/154). | `api/v1/plugins.py`, `plugins/instances.py`, `db/models.py`, `db/alembic/versions/**`, `web/src/routes/settings/**` | CFG-12 | API tests: a deletion is refused for an instance a library, a subscription and a player target each use, naming them, and nothing changes; an unused instance is deleted with its secrets, its audit entry is written, and a deleted player's delivery records remain. |

**Exit.** Every **Must** in the PRD has its test. Tag `0.1.0b1`. The schema is frozen.

## M8. Hardening and release

**Goal.** The exit criteria of PRD section 11.3.

| # | Work package | Verify |
|---|---|---|
| 8.1 | Finish the end-to-end tests: the main failure paths of each screen, at 360 pixels wide and at desktop width, in the three browser engines. | The CI job passes on all three. |
| 8.2 | The eight manual release checks of PRD section 11.2: the Home Assistant install in full on amd64 with a real Music Assistant, and the arm64 install and download confirmed by a beta tester or on a rented arm64 virtual machine. Results recorded in the release notes or the document each belongs to. | Each check has a dated result. |
| 8.3 | Collect PERF-3 from a beta tester's Raspberry Pi 5 with the script from 7.11, measure PERF-4 on amd64 and arm64, and confirm or revise them in the PRD. If no tester has reported PERF-3 by the release candidate, the product owner decides whether it ships unverified (PRD section 11.2, check 4). | The figures, or the product owner's decision, are recorded. |
| 8.4 | Documentation: the README's install, first-run, bookmarklet, subscription, player, backup and upgrade sections; its status block, feature list and diagram; `SECURITY.md`, including the trust statement of [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 27 and the plugin trust model of [ADR-0024](../adr/0024-plugin-directory-writers.md) decision 9; the troubleshooting page; the changelog. The README says that the work directory holds one copy of each performance's source audio, kept until the performance is purged (REC-6). | DOC-1 to DOC-4, SEC-10, OPS-1, OPS-4 to OPS-6. A person outside the project completes an install from the README alone. |
| 8.5 | Make the OpenAPI diff blocking. Add a coverage report to CI and set its floor at the figure measured at `0.1.0b1`. | API-2. CI fails on a breaking change and on a coverage drop. |
| 8.6 | Remove any dependency still declared and unused, and bring `THIRD_PARTY_LICENSES.md` into line. | `uv lock --check`; `uv run reuse lint`. |
| 8.7 | Release candidates, then `0.1.0`, following `docs/releasing.md`. | The release workflow is green; `:latest` points at `0.1.0`. |

## Requirement coverage

Each requirement group and the milestone that completes it:

| Group | Milestone | Group | Milestone |
|---|---|---|---|
| SETUP, AUTH | M2 (the settings pages in M7) | REC | M6 (REC-6's removal of a publish's files in M5) |
| LIB | M4 | PLY | M6 |
| ING, URL half | M4 | ACT | M3 |
| ING, tracklist half | M5 | ARC | M4 (actions in M5 and M6; ARC-2's `import-dir` sentence in 6.7; ARC-1's sort by date performed in [#162](https://github.com/Boardtape/boardtape/issues/162)) |
| SUB | M3 (schedules) and M6 | CFG | M4 (instances) and M7 |
| SRC | M4 (override and proxy in M7) | IMP | M6 |
| SET | M5 | CLI | M1, M2, M6, M7 |
| PUB | M4 (PUB-12 in M6) | API | M2 |
| PIPE | M4 | SEC, UI, PERF, REL, OPS, DOC | each with the feature it guards; confirmed in M8 |
| HA | M0 (spike and ADR), M1 (prefix), M2 (sign-in), M3 (streams end, for HA-8), M7 (app) | | |

## Risks to the plan

| Risk | Response |
|---|---|
| M0 stalls on decisions. | Work packages 0.4 to 0.7 merge at once. M1's work packages 1.3, 1.5 and 1.6 depend on no SDK decision and can start early. |
| Schema 0001 is wrong in ways only later milestones reveal. | The schema policy allows revisions until `0.1.0b1`, then squashes them. |
| The yt-dlp runner behaves differently from the recorded fixtures. | The manual download at the end of M4 is the earliest possible check, well before the beta. |
| The Web track waits on routes. | The generated client and a mock server built from the OpenAPI schema let a screen start as soon as its routes are specified, before they are implemented. |
| Three tracks collide in `cli/__init__.py`, `api/app.py` and `db/models.py`. | M1 did not split them. The CLI is split by work package 2.11, first in M2, because 2.3, 2.5 and 3.6 change it in parallel and 6.7 and 7.2 add commands. `api/app.py` stays one module: routes are added in `api/v1/` routers, and startup steps are named functions (rule 10). `db/models.py` stays one module until 7.8: M2 and M3 add no tables, the later revisions are small, and a split, if one is still wanted, goes with the squash. |

## Out of this plan

Everything PRD-0001 lists as out of scope, including the Home Assistant OS add-on, and every ADR-0001 Phase 2 and Phase 3 item.
