# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/) as interpreted by [PEP 440](https://peps.python.org/pep-0440/). For now it is updated by hand with each release; generating entries from Conventional Commits with release-please is deferred to Phase 1 (see [Releasing](docs/releasing.md)). Each version's section becomes the notes of its GitHub Release.

## [Unreleased]

### Added

- **Plugin authors:** contract suites for sources, setlist importers, setlist searchers and players, beside the storage suite in `boardtape_sdk.testing.contracts`, and a fake plugin of each kind in `boardtape_sdk.testing` that passes its own suite. The fake source, `FakeSource`, yields synthetic items and metadata and downloads a small silent `.m4a`, built in Python by `synthetic_m4a()`, with no network and no ffmpeg.
- **Plugins:** the server discovers plugins when it starts and keeps the result, loaded or quarantined, for the plugin list to come (CFG-4). **Operators:** install a third-party plugin in `plugins` under the data directory, `/data/plugins` in the container, for example with `pip install --target /data/plugins`, and restart (ADR-0015). The directory is added to the end of `sys.path`, so it never shadows the standard library or Boardtape's own packages, and its `.pth` files are not run. A plugin whose import raises, or a distribution whose metadata cannot be read, is quarantined and the server still starts.
- Database revision `0001`: every table of Phase 1, for accounts and sessions, libraries, plugin instances and their secrets, jobs and schedules, subscriptions, performances and their recordings, tracklists and publications, player notifications and the audit log. `docs/database.md` describes them. Nothing uses them yet. `boardtape migrate` now upgrades to `0001`; until `0.1.0b1` this revision may still change, so a database migrated by a build from `main` may need to be recreated.
- The job backend (ADR-0002, REL-1, PIPE-3): `boardtape.jobs.JobBackend` and its implementation over the `jobs` table, `DatabaseJobBackend`, on SQLite and PostgreSQL. It queues jobs with a dedupe key and a dependency, leases them, and records heartbeats, progress, success, failure (as `ErrorFields`), release and cancellation. Every write for a running job is fenced on a token that is new with each lease, so a worker that outlived its lease writes nothing. Nothing runs jobs yet: the worker and the scheduler come next. Database revision `0002` makes `jobs.dedupe_key` unique among jobs that have not finished, so the same work is never queued twice at once; `boardtape migrate` now upgrades to `0002`. Like `0001`, it may still change until `0.1.0b1`.
- **API clients:** `GET /api/v1/events`, the live stream of job changes as server-sent events, for the Activity screen (PRD-0001 ACT-4, PERF-1, HA-8). It needs a signed-in administrator. It sends `ready` once subscribed, then a `job` event with a job's state after each change (no payload, result or lease token), and the server ends it within 4 minutes with a `reconnect` event (ADR-0023 decision 20), sooner if its user is no longer signed in or it falls too far behind: open a new stream then and fetch the job list again. Events have no ids and are not replayed. An open stream holds no database connection, however many are open. Nothing in `serve` publishes job changes to it yet; that comes with the worker. **Plugin authors and packagers:** `DatabaseJobBackend` takes an `on_change` hook, called with each job's new state once its write has committed, and the server now needs FastAPI 0.140.8 or later.
- **API clients:** the job routes, for the Activity screen (PRD-0001 ACT-1 to ACT-3, ACT-6). `GET /api/v1/jobs` lists jobs newest first, paged, filtered by `status` and `library_id`, each described as the event stream describes it. `GET /api/v1/jobs/{job_id}` adds the job it waits on, how many warnings it logged, and whether *Retry* and *Cancel* are available, with the reason when one is not. `GET /api/v1/jobs/{job_id}/log` pages through its log, oldest first, filtered by `attempt`, `level` and `after_id`. `POST /api/v1/jobs/{job_id}/retry` queues a failed or cancelled job again (`409 job.not_retryable` for one that succeeded), and `POST /api/v1/jobs/{job_id}/cancel` cancels a queued job or asks a running one to stop (`409 job.not_cancellable` for one that succeeded or failed). Both are idempotent, both need a signed-in administrator, and both answer with the job's detail. **Security (SEC-7):** a job's log lines, warnings and failure messages are redacted before they are stored, and before a job's logging reaches the server log: credential headers, values named like a password, token, key, session or cookie (`pot=` included), URL user information, webhook URLs, JSON Web Tokens, and any secret the server holds, such as the setup token. **Operators (ACT-7):** finished jobs and their logs are removed 90 days after they finished, except a job that a queued job still waits on and a performance's latest job of each kind. Nothing runs this yet: `serve` starts it with the worker in work package 3.6.
- The scheduler (ADR-0002, SUB-1, SUB-6): `boardtape.jobs.Scheduler` ticks every 30 seconds over the `schedules` table and queues one job for each enabled schedule that is due, then plans its next run from its cron expression in its time zone. After downtime, a schedule that missed many run times gets one catch-up run, not one per missed time, and a schedule never has two runs queued or running at once. A schedule whose cron expression or time zone cannot be read is logged and skipped. Nothing starts the scheduler yet: `serve` runs it in work package 3.6.
- `boardtape.builtin.source_youtube.progress`: a parser for a yt-dlp download job's stdout (progress, finished file, stage), tested against recorded yt-dlp output, and `LineReader`, which splits the raw stream into bounded lines on `\n`, `\r\n` or a lone `\r`.
- `docs/development/home-assistant-dev-vm.md`: how to set up a disposable Home Assistant OS VM on KVM and libvirt, kept apart from any home instance, with snapshots, the Terminal & SSH and Music Assistant apps, and generated test media.
- **Serving inside Home Assistant, first part (ADR-0023):** the setting `home_assistant.enabled` (`BOARDTAPE__HOME_ASSISTANT__ENABLED`), off by default, turns on app mode, for the Home Assistant app's packaging. In app mode a request from the Supervisor's address, `172.30.32.2`, with a well-formed `X-Ingress-Path` and `X-Remote-User-Id`, is served under its Ingress path and may be framed by Home Assistant's page (`frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN`). Home Assistant's sign-in is not accepted yet: that is work package 2.10. With `home_assistant.enabled` on, setting `server.forwarded_allow_ips` is a startup error.
- The setting `work_dir` (`BOARDTAPE__WORK_DIR`): the jobs' work directory, where downloads will be written, on disk rather than in memory (ADR-0016, PERF-5). It defaults to `work` in `data_dir`, `/data/work` in the container, and `serve` creates it with mode `0700` and stops with a one-line error if it cannot write there. Nothing runs a job yet.
- `boardtape.private_files` creates the files that hold password hashes and secrets readable by the Boardtape user only, whatever the umask: `0600` files in `0700` directories (ADR-0017, SEC-9). A new SQLite database is created this way, as before, and so is each backup that `serve` takes before a startup migration.
- **API clients and contributors:** CI checks the API's OpenAPI schema on every pull request (PRD-0001 API-1, API-2). The `openapi-diff` job lists what the pull request changes in `/api/v1` against its base branch and warns about a change that can break an existing client, which must then be listed in this changelog. The `api-client` job fails when the web UI's generated API client, `web/src/api/schema.d.ts`, no longer matches the server's schema: after changing a route, run `pnpm --dir web generate:api` and commit the result. `scripts/openapi_schema.py` prints the schema itself, as `app.openapi()` builds it.
- **The web UI's shell** (PRD-0001 UI-1 to UI-8, PD-2, HA-7) replaces the Phase 0 placeholder page: the four screens Ingest, Activity, Archive and Settings, each at its own address and empty for now; a not-found page; the sign-in and setup pages; and a light or dark theme that follows the system unless you pick one. The screens work from 360 pixels wide, and every page passes an automated accessibility scan. Inside Home Assistant the shell is a compact screen switcher that says *Signed in through Home Assistant*, follows Home Assistant's light or dark theme, and keeps the screen in Home Assistant's address, so a reload or a link returns to it (ADR-0023 decisions 9, 17 and 25). The opener cut in `cut-opener.js` now also covers Home Assistant's page when the UI is framed in it. The setup page creates the administrator through the setup routes, and signs them in. **Not working yet:** the server has no sign-in routes until work package 2.4 lands, so a built UI cannot sign in, and after setup it says Boardtape is not available; `VITE_BOARDTAPE_MOCK=1 pnpm --dir web dev` answers those routes from an in-memory stand-in for trying the shell.
- **First-run setup (SETUP-1 to SETUP-5, ADR-0018).** Until an administrator exists, every page redirects to `/setup` and every API route but health and setup answers `503` with the code `setup.required`. At startup with no administrator, `serve` prints a one-time setup token to its log, on a line that starts with `Boardtape setup token:`, and the address of the wizard. The token is kept only in memory: it is never printed again, a restart makes a new one, and five wrong tokens end it. `GET /api/v1/setup` and `POST /api/v1/setup` take the token, a username and a password, create the administrator and sign them in. They answer only at a loopback address or at `server.base_url`'s host (`403 setup.host_not_allowed` elsewhere), refuse a missing, wrong or used token alike (`403 setup.token_refused`), and answer `404` once an administrator exists. **Operators:** on a fresh install, open the address `serve` prints on the computer Boardtape runs on, or set `server.base_url` first. In app mode (`home_assistant.enabled`) there is no setup: no token is printed and the setup routes answer `404` (ADR-0023 decision 17). The web UI's setup page comes with the application shell.
- **Operators:** `boardtape create-admin USERNAME` creates the first administrator from the command line, which closes setup, and `boardtape reset-password USERNAME` sets a new password for an existing user and signs them out everywhere (PRD-0001 CLI-4, CLI-5, PD-8). Both ask for the password twice at a hidden prompt, or read it from the first line of standard input with `--password-stdin`, for `docker compose exec -T boardtape boardtape create-admin USERNAME --password-stdin` and scripts. They never take the password as an argument and never print it. `create-admin` exits 1 when an administrator already exists, `reset-password` exits 1 when the user does not exist, and both exit 1 for a password that breaks the rule. Neither migrates: run `boardtape migrate`, or start `serve` once, first. Neither needs `serve` to be running, and an administrator made while it runs closes setup there at once. `reset-password` does not write an audit entry yet; that comes with the audit log.
- `scripts/spikes/`: the harnesses for the Phase 0 spikes (SQLite leasing with SSE readers, yt-dlp output capture, the 2-hour rendition benchmark, and the bookmarklet's three-browser hand-off), and a disposable Home Assistant test app with a cross-site launcher, for the spike on serving inside Home Assistant (`docs/spikes/2026-12-home-assistant-ingress.md`).

### Changed

- **API clients: a new error body (PRD-0001 API-3). It replaces `{"detail": "..."}`, so a client that reads `detail` must change.** Every error the API answers with, from a route, a request guard, request validation or an unhandled exception, is now `{"code", "message", "hint", "retryable", "fields"}`: `code` is stable and machine-readable (`http.not_found`, `request.host_not_allowed`, `request.cross_site`, `request.body_too_large`, `request.invalid`, `server.internal_error`), `hint` says what to do where there is something to do, and `fields` names each field a validation error is about, with no echo of the value refused. The OpenAPI schema lists it as `ErrorResponse`, the `default` response of every operation, and no longer lists FastAPI's `HTTPValidationError`. A `500` still says nothing about its cause.
- **Renamed environment variables (ADR-0019). Operators who set the old names must rename them.**
  - Docker Compose's variables in `.env` now start with `BT_`, a prefix the server never reads: `BOARDTAPE_VERSION` is `BT_VERSION`, and likewise `BT_BIND`, `BT_PORT`, `BT_BASE_URL`, `BT_ALLOWED_HOSTS`, `BT_DATA` and `BT_LIBRARY`. Compose ignores the old names, so a `.env` copied from 0.1.0a1 falls back to the defaults, `./data` and `./library` included, until you rename them. Copying the new `.env.example` and filling it in again is the simplest way.
  - The FFmpeg tools are settings: `tools.ffmpeg` and `tools.ffprobe` (`BOARDTAPE__TOOLS__FFMPEG` and `BOARDTAPE__TOOLS__FFPROBE`) replace `BOARDTAPE_FFMPEG` and `BOARDTAPE_FFPROBE`. They can now also be set in `config.yaml` or as Docker secrets. An old name in the environment stops startup with an error that gives the new one, and so does an old Compose name passed into the container.
- **Plugins:** only first-party plugins that work are registered as entry points, so a plugin that does nothing is never listed (CFG-4). Today that is the 1001tracklists importer; the YouTube source and setlists, the manual setlists, local storage and the Music Assistant and webhook players are registered by the work packages that implement them.
- `serve` now migrates a SQLite database at startup (PRD-0001 CLI-2, ADR-0017). When the database is behind, it is first copied to `boardtape.db.backup-<UTC time>` beside it, and the three newest such backups are kept. On PostgreSQL, `serve` refuses to start while the database is behind and says to run `boardtape migrate`; it used to start with a warning on either. **Upgrading:** on PostgreSQL, run `boardtape migrate` before starting the new version.
- `boardtape migrate --down` refuses, with exit code 2, a target that would drop every table: `base`, `0000`, or a relative step that reaches either (PRD-0001 CLI-3). CI resets its test databases with a test-only script instead.
- The web UI is built with relative URLs, and the server makes its references absolute when it serves `index.html`, under the request's path prefix, which it also gives the UI in `<meta name="boardtape-prefix">`. The UI builds every URL from that prefix. The server's redirects now carry a path (`/api/v1/system/health`) in `Location`, not an absolute URL, and the OpenAPI schema names the prefix in `servers` when there is one.
- The SDK applies the accepted interface decisions (ADR-0007 to ADR-0009, ADR-0011 to ADR-0013). **Plugin authors:** every plugin needs changes.
  - Import from `boardtape_sdk` itself: it re-exports the public surface, and every other module except `boardtape_sdk.testing` is private.
  - Stored values are open strings with known constants (`SourceKind`, `LiveStatus`, `EntryKind`, `TimingSource`, `Rendition`, `TagSchema`, `PublishedEvent`, `HealthStatus`): a value an older release doesn't know loads as it is, so adding one no longer blocks a rollback.
  - Durations and offsets are int milliseconds: `SourceChapter.start_ms` and `end_ms`, `SourceMetadata.duration_ms`, `RateLimitPolicy.min_interval_ms`, `NotifyResult.retry_after_ms`. `SourceMetadata.upload_date` is a `datetime.date`. Optional text is `None` when absent, never `""`.
  - `StorageDriver` has `trash`, `restore` and `purge`, and its docstring states what `put`, `get` and `move` guarantee. `put` checks a given `content_hash`. Refusing a key that is also a folder of other keys is optional, except on a filesystem. The name `open_range` and the `range_read` capability are reserved for Phase 2.
  - `JobContext.progress` is sync and takes `done` and `total`. `emit_warning` takes a message. Cancellation is only task cancellation plus the read-only `cancelled` flag, and secrets are only in `PluginContext.secrets`.
  - `SetlistSearcher.search` takes only the query. A source's `rate_limit` belongs to each instance. `discover` takes `since` and `cursor` and yields the newest items first. The optional `SourceResolver.resolve` follows short links.
  - `DownloadedMedia` carries the item's `metadata`, `ImportPayload` can carry it too, and source models have `provider_data`. `PublishedChange` names a storage instance and storage keys, and `NotifyResult` says whether a retry may help.
  - Errors with fixed codes, such as `ObjectNotFoundError` and `RateLimitedError`, subclass `PluginError`. Capabilities have constants: `SourceCapability`, `SetlistCapability`, `StorageCapability` and `PlayerCapability`.
- The plugin SDK, `boardtape-sdk`, is now licensed under Apache-2.0 instead of AGPL-3.0-or-later (ADR-0014): its wheel and sdist declare `Apache-2.0` and carry the Apache licence text and the SDK's own `NOTICE`. The server, the web UI and the bookmarklet stay AGPL-3.0-or-later, and because plugins run inside the server's process, a plugin must still use an AGPL-compatible licence.
- ADR-0023, accepted: how Boardtape is served inside Home Assistant through Ingress. It covers the path prefix, framing by Home Assistant only, trusting Home Assistant's sign-in from the Supervisor's address alone, live update streams that end within 4 minutes and reconnect, and a bookmarklet that opens Home Assistant's panel address. It supersedes parts of ADR-0004 and the framing rule in `SECURITY.md`. PRD-0001's SEC-1 now says that a request through Home Assistant is answered under any name by which the browser reached Home Assistant. Nothing is built yet.
- Planning is documented in `docs/process.md`, with templates for a brief, a PRD and an ADR, and `AGENTS.md` tells automated agents which documents they may write. The roadmap moved from ADR-0001 to `docs/roadmap.md`, unchanged. ADR-0006 is split into ADR-0007 to ADR-0022, each still proposed, and is now their index; no item was decided. PRD-0001 is rewritten as revision 2 (a draft): it covers all of Phase 1, including a Home Assistant app and Music Assistant support for launch, and the roadmap adds both to Phase 1. Pull requests now name the requirements and ADRs they serve, and a new issue form proposes a change to a requirement.
- `docs/process.md` describes how the backlog and the dated roadmap are kept in the Boardtape Planning project on GitHub, and how its issue types and fields link to PRDs, ADRs and the plan. Issue forms set an issue type, and ideas and questions are sent to GitHub Discussions.
- The Compose PO-token sidecar now uses the Deno flavour of the bgutil image, `2.0.2-deno` (ADR-0005). **Upgrading:** a `.env` copied from 0.1.0a1's `.env.example` still sets `BGUTIL_IMAGE_TAG` to the old Node image; copy the new value from `.env.example`, or delete the line to use the Compose default.
- Five of the six Phase 0 spikes are done. Their outcomes are recorded in ADR-0001, ADR-0002, ADR-0004 and ADR-0005, and the Phase 1 work they found is in ADR-0004 and ADR-0006.
- The bookmarklet's `MAX_URL_CHARS` is 200 000 (it was a provisional 32 000): the largest hand-off the three-browser spike verified end to end in Chrome 158, Safari 27.2 and Firefox 161 (ADR-0004). Exports between the two limits now open directly instead of falling back to a download.
- CI runs zizmor, a security linter for the GitHub Actions workflows, and fails on medium or high findings. The release workflow no longer lets `setup-node` restore a package cache. `.claude/` holds shared Claude Code settings that deny merging, tagging, releasing and pushing to `main`, and skills for recording a decision, taking an issue and seeding a milestone.
- `scripts/check_pins.py` requires the sidecar pin to be an exact `-deno` release.
- `download_argv` and `prepare_download` refuse a relative workdir.
- The yt-dlp argument builder passes `--encoding utf-8`, so the progress parser reads UTF-8 whatever the host's locale.
- `EntryTime.start_ms` in the SDK is at most `boardtape_sdk.MAX_START_MS`, 1000 hours in milliseconds: the same bound the timestamp parser already applies. A plugin that returns a later start now fails validation instead of reaching the chapter planner.
- `main` carries the development version `0.1.0a2.dev0` between releases, as `docs/releasing.md` describes, so `boardtape version` on a build from `main` no longer reports the released `0.1.0a1`. `docs/releasing.md` now lists that bump as a step after each release.
- Every CI and release job has a `timeout-minutes` limit, several times its longest run, instead of GitHub's default of six hours. The steps that install FFmpeg with apt give up on a stalled mirror connection after 30 s and retry, and stop after 5 minutes, so a stall fails quickly and can be re-run.
- The README documents `server.forwarded_allow_ips`, `web.dist`, `BOARDTAPE_FFMPEG` and `BOARDTAPE_FFPROBE`, and says that plugin quarantine takes effect once the server calls the plugin registry, in Phase 1. ADR-0001's release table lists the `ffmpeg-source` job.

### Removed

- From the SDK: `Cancelled`, `JobContext.raise_if_cancelled`, `JobContext.secrets` and `DownloadedMedia.info_path`. The CUE timecode module, `boardtape_sdk.timecode`, moved to the server as `boardtape.chapters.timecode` (ADR-0013).
- `PROGRESS_PREFIX`, `PROGRESS_TEMPLATE` and `AFTER_MOVE_PREFIX` in `boardtape.builtin.source_youtube.argv`: the marker prefixes now come from each job's `StdoutMarkers`.

### Fixed

- `boardtape migrate` and `boardtape serve` print a one-line error and exit with status 1 when a database driver error has an empty or blank message. They used to crash with an `IndexError` traceback.
- The chapter planner raises `PlanError` for a `start_ms` outside 0 to `MAX_START_MS` that reaches it without validation. A huge value used to crash it with an `OverflowError`.
- The bookmarklet's fallback downloads the export before it tries the clipboard, and waits at most 3 s for the copy. A clipboard permission prompt left unanswered could hold back the download, the alert and the tab, and lose the export.
- If the download fails, the fallback still copies the export, and the alert says only what was actually saved. It no longer reports a download that didn't happen.
- A pre-opened tab that refuses to load the Ingest screen is closed instead of being left blank. (A navigation the browser drops without an error still leaves it blank.)
- When the browser suppresses the bookmarklet's video prompt (Firefox does, after several dialogs on a page), the bookmarklet tries to say why in an alert, instead of acting as if the user cancelled. Firefox likely suppresses that alert too.
- The bookmarklet's fallback alert gives the Ingest screen's address, and no longer tells the user to paste when nothing was copied.

### Security

- **Home Assistant headers:** `X-Ingress-Path`, `X-Forwarded-Prefix`, `X-Hass-Source` and every `X-Remote-User-*` header are removed from every request before routing, unless it is an Ingress request in app mode, so no code can read a forged copy (ADR-0023). Every response but one to an Ingress request keeps `frame-ancestors 'none'` and `X-Frame-Options: DENY`, whatever policy its route sets.
- The UI cuts the bookmarklet's handle on its tab (`window.opener = null`) from a classic script in `<head>`, `web/public/cut-opener.js`, before the app bundle runs. It used to run only after the whole bundle had loaded and run, and over plain HTTP the 1001tracklists page could redirect the Ingest tab until then. The server serves top-level scripts with `Cache-Control: no-cache` and answers a missing `.js` with a 404 instead of the SPA page; the wheel check and the image smoke test require `cut-opener.js`.
- The yt-dlp argument builder takes a per-job `StdoutMarkers`: the `[boardtape:progress]` and `[boardtape:file]` lines now carry a random token. yt-dlp prints a skipped live stream's raw title on stdout, so a title with a line break could otherwise have posed as the finished-file line. `download_argv` and `prepare_download` now require `markers=`. The token is left out of the object's `repr`, so it doesn't end up in logs.
- `extra_args` can no longer turn off the filter that skips live streams and premieres. `--no-match-filters` and `--encoding` are refused, and each `--match-filters` is combined with the builder's own filter instead of being added beside it, where yt-dlp would have downloaded a live stream that passed the user's filter. `--match-filters -` (an interactive prompt) and an empty `--match-filters` are refused. New helpers: `split_match_filters` and `match_filter_args`.
- `extra_args` refuses `--verbose` (its debug log holds media URLs with the PO token), `--download-sections` and `--hls-prefer-ffmpeg` (ffmpeg's log names the media URL), abbreviated long options (another yt-dlp version may resolve them to another option), a `--match-filters` or `--break-match-filters` that is empty, yt-dlp's prompt (`-`) or not valid syntax, and `--extractor-args youtube:getpot_bgutil_baseurl` (the bgutil plugin's deprecated sidecar URL). `pot_base_url` must be a plain http(s) URL with a host and no query or fragment, since it is pasted into an `--extractor-args` value.

### Internal

- `CHANGELOG.md` is the source of the public changelog at `boardtape.org/changelog/`. `CLAUDE.md` describes the convention: each release section opens with a short summary and a `### Highlights` list, which the site shows, and internal work goes under `### Internal`, which it leaves out. A new workflow, `notify-changelog.yml`, sends a `repository_dispatch` to `Boardtape/boardtape.org` when `CHANGELOG.md` changes on `main` or a release is published, using the `BOARDTAPE_ORG_DISPATCH_TOKEN` secret; without the secret it does nothing.
- The CLI is one module per command, `cli/serve.py`, `cli/migrate.py` and `cli/version.py`, with what they share in `cli/common.py`; `cli/__init__.py` holds the Typer application. The commands and their options are unchanged.

## [0.1.0a1] - 2026-12-05

The first pre-release: a Phase 0 bootstrap that claims the package names on PyPI and the image name on GHCR. It is not usable yet.

It contains the uv workspace, the plugin SDK's 0.x scaffolding, a server shell with a health endpoint and a placeholder UI, the empty migration baseline, the core modules ported from the prototype, the image and the Compose setup, and the CI and release automation.

### Known limitations

- Nothing works end to end: nothing is downloaded, imported or published, and the first-party plugins are stubs.
- There are no users, logins or API keys. Keep an instance on a network you trust.
- The SDK is 0.x and unstable, with several interface decisions still open ([ADR-0006](docs/adr/0006-open-interface-decisions.md)). Don't build plugins against it yet.
- Any later 0.x release may break the SDK, the configuration, the API and the database.
- There is no `:latest` image until the first stable release, and pre-releases get no weekly yt-dlp rebuilds.

### Added

- **Repository bootstrap:**
  - the uv workspace with the `boardtape` and `boardtape-sdk` packages;
  - the AGPL-3.0-or-later licence and REUSE compliance;
  - CI workflows, including `uv lock --check` in lint and a `package` job that runs `uv build` and `check-dist.py`;
  - ADRs 0001–0005, with ADR-0006 proposed;
  - `scripts/check_pins.py`, which checks every copy of each tool pin, BuildKit and the runner labels included;
  - Renovate as the only update bot, with grouped PRs for BuildKit and Node.js majors, and Dashboard approval for Node.js and PostgreSQL majors.
- **Core ported from the private *superset* prototype:**
  - timecode and CUE frame maths;
  - text cleaning;
  - `w/` grouping and the chapter planner;
  - the CUE renderer;
  - MP4 chapter remux;
  - tagging;
  - atomic file helpers;
  - ffprobe;
  - the 1001tracklists parser;
  - the import-dir file detector (`storage_local/detect.py`);
  - the YouTube metadata baseline (`source_youtube/metadata.py`);
  - the yt-dlp argument builder (`source_youtube/argv.py`);
  - the bookmarklet extractor.
- **Plugin SDK (`boardtape-sdk`, unstable 0.x):**
  - the plugin protocols and their lifecycle;
  - the data models, with `load_stored()` for reading stored records back. `SourceRef` compares and hashes by `.key` (`source`, `kind`, `id`), and `PerformanceQuery.date` is a `datetime.date`;
  - the `StorageDriver` protocol, which lists objects with `iter_objects()`;
  - storage key helpers: `check_key()`, and `sanitize_segment()` to turn free text into a valid key segment (`PLACEHOLDER_SEGMENT` if nothing is left);
  - `clean_text()`, which keeps ZWNJ, ZWJ and the tag characters of well-formed emoji flags (`KEPT_FORMAT_CHARACTERS`) and drops every other format character;
  - contract test suites (`boardtape_sdk.testing.contracts`) with an async `make_driver` hook, and fakes (`boardtape_sdk.testing`).
- **Plugins:**
  - a registry that loads the four entry-point groups, checks each plugin (ids must match `[a-z0-9][a-z0-9_-]{0,63}`) and quarantines any that fail, without taking the app down;
  - entry points for the seven first-party plugins. Most are stubs until Phase 1;
  - `claims()` on the YouTube source, which recognises YouTube URLs and returns a canonical `SourceRef`. Channel handles are NFC-normalised and lower-cased, and a handle that wouldn't round-trip (such as `@İstanbul`) is refused.
- **Server shell:**
  - `/api/v1/system/health`;
  - a placeholder UI;
  - layered boot configuration: defaults, `config.yaml`, Docker secrets, then `BOARDTAPE__*` environment variables;
  - the SQLite connection policy;
  - an Alembic baseline;
  - the `boardtape serve|migrate|version` commands.
- **Deployment:**
  - a multi-arch Docker image (read-only root filesystem, non-root `PUID:PGID`, setuid and setgid bits stripped, a healthcheck run with `python -I`, OCI labels). Its only volume is `/data`, so the library must be mounted. `bundled-versions.json` records the Boardtape and SDK versions, the source revision, Python and the bundled tools;
  - the web UI's third-party licence notices, served at `/licenses.md` and shipped in the wheel;
  - the notices of the code linked into the bundled `deno` binary (V8, ICU, libc++, Rust crates), generated for its version by `scripts/deno_notices.py` and shipped in `/opt/boardtape/licenses/deno/`;
  - a Docker Compose setup that pins `BOARDTAPE_VERSION=0.1.0a1`, publishes the port on `127.0.0.1` by default (`BOARDTAPE_BIND`), passes `BOARDTAPE_ALLOWED_HOSTS`, never builds in place of a failed pull, and has an optional PO-token sidecar profile. `compose.build.yaml` builds the image locally as `boardtape:dev`.
- **Releases:** `release.yml` publishes both packages to PyPI, the image to GHCR, and a GitHub Release with the wheels, the sdists and the source of the image's FFmpeg build attached, and notes from this file. It refuses a tag whose changelog section is missing or still says "Unreleased". Release image pushes run in the reviewed `ghcr` environment, and the wheels are built in a clean job. Only `latest.yml` moves `:latest`, and only to the highest released stable tag. The weekly rebuild refreshes yt-dlp and the Debian packages in the latest stable image, runs the YouTube tests and the yt-dlp option audit first, and pushes from its own `ghcr-weekly` environment.
- **CI:** a `web-ui-tests` job runs the server's tests against the built UI, and the "Dependency range" workflow tests the newest and the lowest direct dependency versions the packages allow. `scripts/check_pins.py` also checks that the package versions, `web/package.json` and `.env.example` agree. Renovate waits three days before proposing a new PyPI or npm release.

### Security

- **SDK storage keys** reject the Windows/SMB-reserved characters (`\ : ? * " < > |`), a trailing dot or space, device names such as `CON`, `COM1` or `CONIN$`, and the reserved `.boardtape-` names, in any case. They allow ZWNJ, ZWJ, and tag characters only inside a well-formed emoji flag sequence.
- **SDK models:** `Thumbnail.url` must be an absolute `http(s)` URL, and a timestamp over 1,000 hours is unparseable.
- **Library writes** take the library `root=` and never follow a symlinked directory below it (the root itself may be a symlink). `move_into` never replaces an existing name. Write errors name the path relative to the library.
- **Imports:** the import detector skips symlinks, FIFOs and devices, and refuses a symlinked tracklist file. `open_import_file()` and `stage_copy_fd()` open and stage an import file without following symlinks.
- **Media:** tagging and the chapter remux write a hidden temp copy beside the file and rename it over the original, so a crash never leaves a half-written file. A timed-out ffmpeg or ffprobe is killed with its whole process group. Artwork over 16 megapixels is refused before it is decoded.
- **Plugins:** the registry recognises the built-in plugins by where their code lives, not by a distribution name another package could claim.
- **yt-dlp:**
  - `extra_args` refuses every option in `DENIED_OPTIONS`: options that run programs, write outside the workdir, print to stdout, log traffic, use a proxy, call SponsorBlock or other extractors, rewrite internal fields, embed `info.json`, or set `--compat-options`;
  - `--extractor-args` is allowed only for the `youtube` and `youtubetab` keys, never `youtube:innertube_host`, `youtube:pot_trace` or `youtube:jsc_trace`;
  - a test fails when a yt-dlp upgrade adds an option nobody has reviewed;
  - the argument builder disables bgutil's script providers and passes `--no-embed-info-json`;
  - `scrub_info_json()` removes the cookie values and credential headers yt-dlp writes into `info.json`, and deletes the file if scrubbing fails (`youtube.info_json_scrub_failed`); a cookie file that can't be installed fails with `youtube.cookies_install_failed`;
  - `subprocess_env()` builds the minimal environment yt-dlp will run with: no `BOARDTAPE*` or proxy variables, and `HOME` and `XDG_*` inside the job workdir.
- **Server:**
  - a request whose `Host` is not a loopback name, an IP address, the host of `server.base_url` or a name in the new `server.allowed_hosts` setting gets a 400, which stops DNS rebinding. So does a request with several `Host` headers;
  - unsafe requests from another site (by `Origin` or `Sec-Fetch-Site`) get a 403, and unsafe requests with a `text/plain` or form-encoded body, which a page can send without a CORS preflight, get a 415;
  - request bodies are limited to 1 MiB (413), and `HEAD` works on every `GET` route;
  - uvicorn runs with the h11 parser, WebSockets off, and limits on header size, header-read time, concurrent connections and shutdown time ([Request limits](README.md#request-limits)). Error bodies are JSON, and a 500 never includes a traceback;
  - startup stops with a one-line error when the data directory isn't writable (naming the `uid:gid` to `chown` it to), when `config.yaml` isn't a regular UTF-8 file of at most 1 MiB, when an explicit `BOARDTAPE_SECRETS_DIR` is missing, or when a secret named after a setting is empty, unreadable or over 64 KiB. Other files in the secrets directory are never read;
  - the data directory is created with mode `0700`, and a new SQLite database with `0600`;
  - `serve` refuses a database written by a newer Boardtape and warns when the database is behind; `migrate` refuses the newer database too;
  - an unknown single-underscore `BOARDTAPE_*` variable is a startup error;
  - `boardtape migrate` names the database it works on and hides any password in the URL, the query string included. A second run on PostgreSQL waits for the first and says so;
  - PostgreSQL connections use a 10-second connect timeout and TCP keepalives, unless the URL sets its own;
  - tracklist imports are limited to 1,000 rows (`MAX_TRACKS`), 1,000 characters per text field (`MAX_TEXT_CHARS`) and 32 `w/` rows per group (`MAX_WITH_ROWS`);
  - responses carry `X-Frame-Options: DENY` and a CSP with `frame-ancestors 'none'`;
  - `/api/docs` is off by default (`server.api_docs`). When on, it loads a pinned Swagger UI with Subresource Integrity.
- **Images:**
  - the PO-token sidecar runs read-only, with every capability dropped and `no-new-privileges`;
  - the weekly rebuild waits out a three-day cooldown before it ships a new yt-dlp or yt-dlp-ejs, and uses no cache;
  - a release tag with a local version (`+…`) or an epoch (`N!`) is refused;
  - the BuildKit frontend, the BuildKit image and the SBOM scanner are pinned by digest;
  - the image uses Debian's `libpq5` through psycopg's pure-Python implementation instead of `psycopg-binary`, whose wheel vendors native libraries without their licence texts.
