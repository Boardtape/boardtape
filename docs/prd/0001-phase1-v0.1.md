<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Phase 1 Web UI and CLI for v0.1

Status: Draft for Founder review.

## Product outcome

A homelab administrator can onboard an instance, add a recording and its
tracklist, follow processing, and keep a local media library in sync with
Boardtape. Playback takes place in the operator's media player. A published
recording is a single continuous audio rendition with embedded chapters,
CUE, tags and artwork as applicable. Local storage and player refresh through
Music Assistant or a webhook are in scope. [ADR-0001](../adr/0001-architecture.md)

## Verified current baseline on `main`

Source inspection at `4f53f3e23896b17aa6b7a8a63b0e91d4e111b216` confirms:

- FastAPI serves `GET /api/v1/system/health` and `/api/v1/openapi.json`, with
  optional API docs at `/api/docs`. Cross-site write guards and the default
  1 MiB unsafe-method body limit are already wired as middleware.
  [API assembly](../../packages/server/src/boardtape/api/app.py)
- The built SPA serves the Phase 0 shell through a generic fallback for
  non-API paths. When the build is unavailable, the server explicitly
  registers placeholder handlers for `/` and `/ingest`.
  The shell previews four screens and has a synthetic chapter ruler.
  Its existing theme tokens cover light and dark palettes and tape markers.
  [UI routing](../../packages/server/src/boardtape/api/ui.py)
  [Web shell](../../web/src/App.tsx)
  [Theme](../../web/src/theme/tokens.css)
- The auth module is a placeholder. Session login, route-level
  `authorize()` checks and first-run bootstrap are Phase 1 work.
  [Auth module](../../packages/server/src/boardtape/auth/__init__.py)
- The CLI registers `serve`, `migrate` and `version`. Current `migrate --down base`
  can reset the schema. `create-admin`, `import-dir` and `doctor` are proposed
  commands and are absent from this revision of `main`.
  [CLI source](../../packages/server/src/boardtape/cli/__init__.py)

## Planned Phase 1 behavior

The workflows and acceptance criteria below describe the v0.1 target.
The API paths for new operations are implementation decisions. ADR-0003 is
accepted and defines the single-admin and authorization model. ADR-0006
is proposed. Its setup, migration and secret-handling recommendations
are proposed requirements in this draft, pending review.

### First run and shared behavior

- Provide the proposed first-run setup wizard and local
  `boardtape create-admin` command so an operator can create the first
  administrator, sign in and curate the library.
  When `server.base_url` is unset, serve the wizard only to loopback hosts.
  Require a one-time setup token printed to the server log for wizard
  bootstrap, including when a base URL is configured. Reject missing, invalid
  and reused tokens. Creating the first admin through either path closes setup.
  Treat token output as sensitive and exclude it from UI diagnostics.
- Exercise one administrator while retaining schema 0001's users, libraries,
  memberships, invitations, keys and audit log. Apply
  `authorize(actor, action, resource)` to application routes and authenticate
  protected reads, streams and writes. Health and pre-authenticated bootstrap
  use their own explicit access rules. Preserve cross-site write protection
  and the 1 MiB default unsafe-method limit. Any write that accepts a full
  2 MiB tracklist needs its own bounded body allowance with encoding overhead.
  Scope records to their library and record who created them. Keep
  instance settings under instance-admin authority and audit admin changes.
- Docker and zero-Docker have the same commands, workflows, validation,
  permissions, diagnostics and library outputs. Paths refer to the runtime
  filesystem, so container errors identify missing or unwritable mounts and
  native errors identify inaccessible local directories. Neither setup path
  depends on Docker-specific services to create an admin.
- Use the Swiss-minimal typography and high-contrast ink, paper, muted and
  rule tokens in light and dark modes. Use the existing sans font for
  controls and mono for timecodes and logs. Use tape yellow for markers,
  active navigation and focus, pair it with `--bt-on-tape` for text and keep
  `--bt-tape-edge` for marker contrast. Supply visible keyboard focus,
  textual statuses and keyboard access to the confirmation and recovery
  actions. [Theme](../../web/src/theme/tokens.css)

[ADR-0003](../adr/0003-users-libraries-authz.md)
[ADR-0006](../adr/0006-open-interface-decisions.md#deployment-contract)

## Home Assistant OS add-on and Ingress

Phase 1 requires a Home Assistant OS add-on alongside standalone Docker
and native installs. The Ingress layout, theme integration, routing, session
behavior, setup and bookmarklet handling below are planned requirements.
Current `main` provides generic root-path handling and light/dark tokens.
Phase 1 must add Supervisor-derived page context, Ingress session and setup
behavior, and the theme selector. As a Home Assistant administrator, I
can open Boardtape from the Home Assistant sidebar and use all four screens
inside its Ingress iframe. The CLI remains a local operator interface.

### Layout and appearance

Standalone mode keeps the full Boardtape Swiss-minimal header, wordmark
and navigation. Inside Ingress, omit the standalone masthead and keep a
compact, keyboard-accessible screen switcher within the iframe. Retain a
heading for each screen and use flat cards with 1px borders, 12px corner
radii and touch targets at least 56px high on mobile.

| Screen | Ingress layout |
| --- | --- |
| Ingest | Stack inputs, preview and confirmation in reading order. Keep paste and file selection available on narrow screens. |
| Activity / Jobs | Stack job summaries and put progress, errors and actions on the same card. Contain scrolling for long logs within the job detail. |
| Library / Publications | Stack performance and publication details, with reconciliation state and actions visible on each item. Keep lengthy paths and timecodes readable. |
| Settings / Plugins / Diagnostics | Group settings, plugins and diagnostics in flat cards. Keep field errors and secret controls next to their fields. |

Settings must offer **Auto / Ingress** (default), **Boardtape Standalone**,
**Home Assistant Light**, and **Home Assistant Dark**. Auto must detect
Ingress using page context that Boardtape must derive from the trusted
Supervisor proxy. Use the Home Assistant color scheme when available. Fall back to the
iframe's preferred color scheme. Outside Ingress, Auto uses the standalone
Boardtape theme. The three explicit choices change appearance independently
of embedding, so selecting Boardtape Standalone inside Ingress retains the
compact layout. The Home Assistant palettes use
`--primary-color`, `--primary-background-color`, `--card-background-color`,
`--primary-text-color` and `--divider-color` for accent, page, card, text and
border. Provide light and dark fallback values in the iframe, which cannot
assume access to the parent theme. Preserve focus, text and marker contrast
in every palette.

### Routing, sessions and setup

- Accept `X-Ingress-Path` only from the configured Supervisor proxy. Validate
  the expected path shape `/api/hassio_ingress/<token>/` and expose the
  normalized prefix in the page bootstrap. Resolve assets, navigation,
  form submissions, API calls and the SSE stream relative to that prefix.
  At a direct origin the same URLs resolve relative to the application root.
  Redirects and reloads keep the prefix. Ignore a spoofed ingress header on a
  direct request and omit the tokenized prefix from logs and diagnostics.
- Supervisor access permits reaching Boardtape. Boardtape still requires
  its own single-admin login and runs `authorize()` for protected routes.
  Use a Boardtape session cookie scoped to the ingress prefix, with
  `HttpOnly`, same-site protections and `Secure` over HTTPS. Validate unsafe
  request origins against the trusted external origin and preserve the body
  size limits. The same session authenticates SSE. If it expires or the
  prefix changes, stop reconnecting to the stale stream and guide the
  operator back through the sidebar and sign-in as needed.
- A Supervisor request does not qualify as loopback. With no configured
  `server.base_url`, keep the wizard loopback-only and use local
  `boardtape create-admin` for an Ingress-only install. With an explicitly
  configured base URL and trusted Supervisor routing, the wizard still
  requires the one-time token from the Boardtape log. The ingress token
  cannot substitute for it. Either bootstrap path closes setup once the
  administrator exists. [ADR-0003](../adr/0003-users-libraries-authz.md)
  [ADR-0006](../adr/0006-open-interface-decisions.md#deployment-contract)

### Bookmarklet origin

Settings never generates a bookmarklet from the current Ingress URL.
Offer a stable, browser-reachable Boardtape HTTP(S) origin validated under
ADR-0004, such as the configured direct origin. Preview the destination
before generation. If the add-on exposes only Ingress, explain why the
generator is unavailable and offer manual JSON paste or file import in
Ingest. A bookmarklet built with a valid direct origin opens that origin's
Ingest screen and follows the same preview and confirmation requirements.
[ADR-0004](../adr/0004-bookmarklet-handoff.md)

### Acceptance

Exercise all four screens both directly and in the add-on iframe, including
on a narrow viewport. Verify theme defaults and overrides, keyboard access
and 56px mobile controls. Through Supervisor, reload each screen and test
write requests, session expiry, SSE reconnection and an expired ingress URL.
Verify a spoofed header cannot activate Ingress routing or bypass setup.
Test both bootstrap paths and bookmarklet generation with and without a
stable direct origin. The add-on preserves the same confirmation, job and
publication outcomes as standalone installs.

## Ingest

As an administrator, I can add a supported recording URL or associate a
tracklist with a recording, inspect the result and confirm what gets queued.

- **Fields and actions.** Show source URL and recognized source, destination
  library, available recording title and performer, matched recording or
  source ID, and tracklist provenance. Preview rows with optional timecode,
  artist, title and validation warnings. Accept bookmarklet JSON by paste or
  file drop. Allow correction of the source or recording selection, discard,
  and explicit confirmation. Show the resulting job and link to Activity.
- **Empty and error states.** Start with URL entry and instructions for paste
  or file selection. Explain unsupported URLs, malformed or oversized exports,
  unresolved recording matches and failed submission. Preserve a valid draft
  across a recoverable submission error. Repeated confirmation of the same
  submission returns the existing job instead of queuing duplicate work.
- **Bookmarklet acceptance.** Consume `/ingest#tracklist=<payload>` as untrusted
  base64url-encoded gzip, clear it with `history.replaceState` once read even
  if invalid, and stop inflation at the parser's 2 MiB cap (2,097,152 bytes).
  Validate against the same `superset.tracklist/1` schema and parser limits on
  client and server. Render supplied strings as text. Set `window.opener` to
  null and retain the server's same-origin COOP header. Loading, previewing
  and cancelling create zero jobs. Only explicit confirmation in an
  authenticated session submits the validated draft. The server does not
  fetch 1001tracklists or receive direct bookmarklet API requests. Boardtape
  only accepts metadata that the operator pastes, uploads, or exports from
  a source they are authorized to use. Boardtape does not grant rights to
  reuse, republish, or redistribute third-party metadata beyond the
  operator's own permitted archival use.
- **Fallback acceptance.** Consume and clear `#paste=<reason>`. Explain that
  the browser blocked a tab (`popup-blocked`), the tab closed (`tab-closed`),
  compression was unavailable (`no-compression`), the link was too long
  (`too-long`), or the handoff failed (`error`). For unknown codes show a
  generic fallback. Offer paste and downloaded JSON selection in every case.
  Clipboard success is optional. When no tab opens, the bookmarklet explains
  how to open Ingest manually. The ADR's browser spike checked the main and
  fallback paths in Chrome, Safari and Firefox (later changes rerun in Chrome
  only); check them again in all three once the Ingest screen exists.

[ADR-0004](../adr/0004-bookmarklet-handoff.md)

## Activity / Jobs

As an administrator, I can follow queued and running work, understand
failures and retry recoverable jobs.

- **Fields and actions.** Show job ID, operation, library and target,
  status, stage and progress when known, attempt count, queued/started/updated
  times, next run when scheduled, and related jobs when work is blocked by a
  dependency. Show sanitized log text and error code, message, hint and
  retryability. Filter history by status and open a job's details. Retry
  eligible failures or request cancellation for eligible work. Indicate when
  cancellation is pending and show the final outcome.
- **Empty and error states.** An empty list links to Ingest. Distinguish a
  lost stream from a failed job and keep the last known snapshot visible
  with stale status. State why a retry or cancellation is unavailable.
- **Acceptance.** Read durable job state and receive updates over an
  authenticated native FastAPI SSE stream. On disconnect, reconnect and
  refresh the snapshot so missed events and duplicate notifications cannot
  leave stale progress or duplicate rows. Terminal status survives a reload
  or restart. An open stream holds no database connection between reads.
  Retry observes deduplication and reuses no incomplete download. A failure
  in player refresh is visible separately from successful file publication.

[ADR-0002](../adr/0002-job-backend-and-sqlite.md)
[ADR-0005](../adr/0005-ytdlp-lifecycle.md)
[ADR-0006](../adr/0006-open-interface-decisions.md#library-safety)

## Library / Publications

As an administrator, I can browse archived performances, correct chapters
and see whether the published files match the archive.

- **Fields and actions.** Show library, performance title, performer, date
  when known, source and source ID, duration, ordered chapter timecodes and
  labels, and tracklist provenance. For each publication show the relative
  target path, expected artifacts, publication and reconciliation status,
  last check time, and the latest job and player refresh result. Open a
  performance, review or edit chapter metadata, republish, and request a
  reconciliation check for the selected library.
- **Empty and error states.** An empty library offers Ingest and the local
  import workflow. Show missing or changed managed files, path conflicts,
  inaccessible storage and failed notification as distinct states. Chapter
  validation identifies the offending rows and preserves edits for correction.
- **Reconciliation acceptance.** Check expected managed paths and recorded
  content identity against disk. Report unchanged, missing, changed and
  conflicting items, with a summary and a link to the checking job. A check
  does not rewrite media. On explicit republish, restore missing managed
  artifacts from available source material and stage changed renditions in
  their destination before atomic replacement. Surface external changes for
  review before overwriting them. Leave unrelated files alone. Refuse writes
  to a missing or wrong library mount or unsafe path. Repeating a repair
  after success leaves unchanged files untouched. Trigger player refresh
  after successful changes, and show an actionable error if inputs are
  unavailable or the refresh fails.

[ADR-0001](../adr/0001-architecture.md#storage-invariant)
[ADR-0006](../adr/0006-open-interface-decisions.md#library-safety)

## Settings / Plugins / Diagnostics

As an administrator, I can configure the instance and identify why a
dependency, plugin or library cannot be used.

- **Fields and actions.** Show instance origin, library and import roots,
  publication layout, source subscriptions and scheduler status. List plugin
  name, type, version, instance status and validation errors. Edit supported
  instance settings and plugin configuration, configure schedules and player
  refresh targets, validate before saving, and generate a bookmarklet for a
  validated HTTP(S) origin. Only accept an origin without credentials,
  subpath, query or fragment, allowing a trailing slash.
- **YouTube.** Show effective yt-dlp version and source, Deno and PO-token
  provider readiness, and whether optional cookies are configured. Default
  to cookie-free operation, explain failure when configured cookies are
  unreadable, and show the reason if extra arguments are rejected. Draft
  notice for Legal Counsel review: “Archive recordings you have permission to
  save. Check the source platform's terms before downloading. Cookies grant
  access as your account and must not be used to bypass paywalls, geographic
  limits, account-tier restrictions, login gates, or other platform access
  controls. Use them only when necessary for recordings you are otherwise
  authorized to archive.”
- **Empty and error states.** Show unconfigured capabilities and the setting
  needed to enable them. Distinguish plugin load quarantine, invalid config,
  missing binary, inaccessible library, and unavailable player or sidecar.
  A stub cannot appear ready. Failed validation leaves saved values intact.
- **Acceptance.** Render fields declared as `SecretStr` as write-only inputs
  with configured/unconfigured status and explicit replacement or clearing.
  Never return secret values to the browser or include them in errors,
  diagnostics or job logs. Other configuration shows its effective value and
  origin where useful for troubleshooting. Diagnostics report app and dependency
  versions, migration status, filesystem access and configured integration
  readiness, with redacted detail and next steps.

[ADR-0004](../adr/0004-bookmarklet-handoff.md)
[ADR-0005](../adr/0005-ytdlp-lifecycle.md)
[ADR-0006](../adr/0006-open-interface-decisions.md#job-context)

## Lean CLI requirements

As a local operator, I can bootstrap, run, migrate and diagnose Boardtape and
queue a library import without browser access. `--help` works at the root and
on each command without loading instance settings. There are no completion
flags. Use exit 0 for successful completion or explicit help, 1 for a handled
operational failure and 2 for invalid invocation. `serve` delegates startup failure
status to Uvicorn's `STARTUP_FAILURE`. Command flags below are exhaustive for this proposal,
apart from the shared help flag.

| Command | Arguments and flags | Exit and side effects | Verified status on `main` |
| --- | --- | --- | --- |
| `serve` | `--host HOST`, `--port PORT` (0–65535, 0 selects a free port), both default to configuration. | 0 on graceful shutdown, 1 for configuration or preflight failures, 2 for invalid arguments, Uvicorn's `STARTUP_FAILURE` when the server fails to start. Checks data directory and database, may create missing directories, listens for API and Web UI. | Exists. Main warns if migration is behind. Startup migration policy is open in proposed ADR-0006. |
| `migrate` | Optional `REVISION` defaults to `head` for upgrades. `--down` requires an explicit supported revision, including relative `-1` when safe. `--check` is mutually exclusive with both. | 0 for success, 1 for drift, unknown revision or operational failure, 2 for invalid combinations or disallowed destructive targets. Applies schema changes, or checks model drift without changing the schema. Can create the SQLite parent directory during preflight. | Exists. Main permits `--down base`. Proposed ADR-0006 recommends removing that user path. The Phase 1 proposal also rejects equivalent targets that erase the entire schema before writes and keeps reset support internal to tests. |
| `version` | No arguments or command-specific flags. | 0 prints `boardtape`, `boardtape-sdk` and Python versions. 2 for invalid invocation. No instance changes. | Exists unchanged. |
| `create-admin` | Proposed `USERNAME`, secret password and confirmation via hidden prompt. | 0 creates the first admin and closes bootstrap. 1 for an existing admin, invalid credentials or operational failure. 2 for invalid invocation. No password in arguments, stdout or logs. | Planned in ADR-0003. Absent on main. |
| `import-dir` | Proposed `DIRECTORY --library LIBRARY [--dry-run]`. Directory is resolved within a configured import root in the operator's runtime. | 0 reports scan results and job IDs for accepted work, including a successful no-op. 1 for invalid/unavailable configured root or library, scan failure or failed enqueue. 2 for invalid invocation. Dry-run reports matches and skips without creating jobs or changing media. | Local detector and atomic staging helpers exist. Command absent on main. |
| `doctor` | Proposed with no arguments or command-specific flags. | 0 if required and enabled checks pass, 1 if any fails, 2 for invalid invocation. Prints a redacted readiness report. Does not change saved settings, migrate, enqueue or download. Disabled optional integrations are listed as such. | Referenced for the prototype in ADR-0005. Command absent on main. |

[CLI source](../../packages/server/src/boardtape/cli/__init__.py)
[CLI tests](../../packages/server/tests/test_cli.py)
[Configuration](../../packages/server/src/boardtape/config/settings.py)

### Local import acceptance

1. Select a configured import root and target library. Dry-run shows the
   eligible files, source identity matches, duplicates, ambiguous and
   unmatched files, and skip reasons. Match using the existing source-ID
   filename detector for regular, non-hidden `.m4a` files in the requested
   directory and one level below. Skip nested symlinks and special files.
2. The normal command queues durable import work and prints accepted job IDs
   and any skipped items. Exit 0 means enqueue succeeded. Activity reports
   processing and publication outcomes, including any file that disappears
   or changes after the scan. On partial enqueue failure, report accepted
   IDs before returning failure. Repeating the command does not duplicate
   already queued or imported content for that library.
3. Reopen through `open_import_file()` and stage with `stage_copy_fd()` from
   the open descriptor. Refuse an unsafe replacement between scan and open.
   Preserve the originals. Use the same enrichment, atomic publication and
   player refresh workflow as URL ingest. Verify with equivalent test files
   in Docker mounts and a native directory.

[Local detector](../../packages/server/src/boardtape/builtin/storage_local/detect.py)
[ADR-0006](../adr/0006-open-interface-decisions.md#library-safety)

## Release boundary and review

Phase 2 retains the MV3 extension, Setlist.fm and MusicBrainz integrations,
in-browser audio streaming and waveforms, S3 storage, OIDC, per-library
multi-user roles and invitation links, and HTTP remote workers. Phase 3
retains split per-track renditions.

The proposed command syntax and operator behavior are review decisions.
ADR-0006 remains proposed. This draft carries its setup token and loopback
controls, destructive migration restriction and secret redaction forward as
proposed v0.1 requirements pending approval. The Chief of Staff routes CLI, route and ADR verification
to the Developer Advocate and routes Ingest, bookmarklet and YouTube risk
copy to Legal Counsel. Founder review is required before adoption.
