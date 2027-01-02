# Boardtape documentation

These docs are plain Markdown, read directly on GitHub: the plans, the decisions and the notes behind Boardtape. How to install, use and develop it is on the documentation site, <https://docs.boardtape.org>, which has [a repository of its own](https://github.com/Boardtape/docs.boardtape.org).

## Contents

- **[Database](database.md):** upgrades, backups (SQLite and PostgreSQL), going back to an older version, and the rules for migration revisions.
- **[A Home Assistant development VM](development/home-assistant-dev-vm.md):** a disposable Home Assistant OS VM on KVM and libvirt for testing the Home Assistant app and Music Assistant support: a private network, snapshots and how to restore them, and synthetic test media.
- **[Measuring performance](measuring-performance.md):** for testers, how to measure PERF-3 and PERF-4 with `scripts/measure_performance.py`, and what to report.
- **[Design system](../DESIGN.md):** the web UI's colours, type, components and Home Assistant mode, with the [product context](../PRODUCT.md) they serve.
- **[Releasing](releasing.md):** tags, PyPI trusted publishing, images and `:latest`, the GitHub Release, one-time repository setup, recovering from a partial release.
- **[Roadmap](roadmap.md):** what each phase is for, where it stands and which PRD defines it.
- **[How Boardtape plans work](process.md):** the stages from an idea to shipped work, who writes and approves each document, and what belongs in a PRD or an ADR. Templates for a [brief](templates/brief.md), a [PRD](templates/prd.md) and an [ADR](templates/adr.md).
- **[PRD-0001](prd/0001-phase1-v0.1.md):** the product requirements for Phase 1 (v0.1). Accepted (2026-12-16), revision 19.
- **[Phase 1 implementation plan](plans/phase1-implementation-plan.md):** engineering's milestones for delivering PRD-0001, with the checks for each. Draft.
- **[The webhook player](webhook-player.md):** its settings, its signature and a receiver in Python, for people who build on it. The server tests run the examples.
- **[Troubleshooting](troubleshooting.md):** every error code a job can end with, its cause and its fix, and the problems met at startup.
- **Design notes** (`design/`): [Downloading a missing working copy again by itself](design/download-again-by-itself.md), after a restore that leaves out the work directory ([#399](https://github.com/Boardtape/boardtape/issues/399)). Proposed.
- **Spike reports** (`spikes/`): [What a macOS and Windows app would take](spikes/2026-12-desktop-app.md): what the documents say about a desktop app, how other open-source projects ship theirs, what it costs, and a staged strategy. Research only; it decides nothing. [The UX and UI in both modes, and a proposed redesign](spikes/2026-12-ux-redesign.md): an audit of every journey inside Home Assistant and standalone, a redesign with step-by-step flows, the requirement changes it would need, and a cut for `0.1.0`. Research and proposals only; it decides nothing. [Adding the folder in Music Assistant, and asking whether a recording is listed](spikes/2027-01-music-assistant-setup.md): what Boardtape can do through Music Assistant's API once it has a token, from which version, and two draft change requests. Research and proposals only; it decides nothing. [How a recording's audio can reach the browser](spikes/2027-01-browser-audio.md), to mark when each track starts while listening: which file, which route, how exactly seeking lands, Home Assistant, cost and security, with a draft change request. Research and proposals only; it decides nothing.
- **[Requirements and their checks](requirement-checks.md):** every requirement of PRD-0001 with the test, CI job or manual release check that proves it, or the work package that brings one. CI fails when it falls out of step.
- **Installing, first run, subscriptions, the bookmarklet, players, backups and upgrades** are covered on the [documentation site](https://docs.boardtape.org/users/), and inside Home Assistant on the [app's own page](https://github.com/Boardtape/home-assistant-app/blob/main/boardtape/DOCS.md). So are [versions and platforms](https://docs.boardtape.org/users/reference/versions-and-platforms/).
- **[Architecture decision records](adr/):**

  | ADR | Decision |
  |---|---|
  | [0001](adr/0001-architecture.md) | Architecture, scope and roadmap |
  | [0002](adr/0002-job-backend-and-sqlite.md) | Job backend and the SQLite connection policy |
  | [0003](adr/0003-users-libraries-authz.md) | Users, libraries and authorization |
  | [0004](adr/0004-bookmarklet-handoff.md) | Bookmarklet hand-off to the UI |
  | [0005](adr/0005-ytdlp-lifecycle.md) | yt-dlp lifecycle and the PO-token sidecar |
  | [0006](adr/0006-open-interface-decisions.md) | Open interface decisions for Phase 1 (superseded by 0007 to 0022; now their index) |
  | [0007](adr/0007-stored-values.md) | Stored values are open strings |
  | [0008](adr/0008-units-and-absent-values.md) | Units and absent values in SDK models |
  | [0009](adr/0009-storage-driver-contract.md) | The StorageDriver contract |
  | [0010](adr/0010-source-neutral-tracklists-and-tags.md) | Source-neutral tracklists and tags |
  | [0011](adr/0011-job-context.md) | The job context |
  | [0012](adr/0012-source-plugin-interface.md) | The SourcePlugin interface and its neighbours |
  | [0013](adr/0013-sdk-public-surface.md) | The SDK public surface |
  | [0014](adr/0014-sdk-licence.md) | The SDK licence |
  | [0015](adr/0015-plugin-install-directory.md) | Where third-party plugins are installed |
  | [0016](adr/0016-download-job-environment.md) | The download job: proxy, audio format, caches, workdir and retries |
  | [0017](adr/0017-database-lifecycle.md) | Database lifecycle: migration at startup, resets, file modes, time zones and errors |
  | [0018](adr/0018-first-run-setup-and-write-routes.md) | First-run setup and write routes |
  | [0019](adr/0019-environment-variable-namespaces.md) | Environment variable namespaces |
  | [0020](adr/0020-library-safety.md) | Library safety |
  | [0021](adr/0021-performance.md) | Performance of renditions, sweeps, streams and connections |
  | [0022](adr/0022-weekly-rebuild-review.md) | Review of the weekly yt-dlp rebuild |
  | [0023](adr/0023-serving-inside-home-assistant.md) | Serving Boardtape inside Home Assistant |
  | [0024](adr/0024-plugin-directory-writers.md) | Checking who can write the plugin install directory |
  | [0025](adr/0025-design-system.md) | The web UI's design system comes from boardtape.org |
  | [0026](adr/0026-following-home-assistant-design.md) | Inside Home Assistant, the UI takes Home Assistant's design |
  | [0027](adr/0027-library-marker-and-crash-safe-trash.md) | The library marker and a crash-safe trash in the storage contract |
  | [0028](adr/0028-plugin-outbound-hosts.md) | How a plugin declares its outbound hosts |
  | [0029](adr/0029-ingress-prefix-header.md) | The Ingress prefix comes from `X-Forwarded-Prefix` |
  | [0030](adr/0030-home-assistant-app-runtime.md) | How the Home Assistant app runs: a root start that prepares the folders, and the sidecar inside |
  | [0031](adr/0031-subscription-seen-items.md) | A subscription remembers the items it has seen |
  | [0032](adr/0032-own-port-password-reset.md) | Resetting the own port's password through Home Assistant |
  | [0033](adr/0033-american-english.md) | Boardtape's text is in American English |
  | [0034](adr/0034-audio-in-the-browser.md) | How a recording's audio reaches the browser, to mark times while listening (proposed) |

## Phase 0 spikes

Each spike's outcome is recorded in the ADR it informs. New spikes are written up as reports in [`spikes/`](spikes/), which the ADR links to.

| # | Spike | ADR | Status |
|---|---|---|---|
| 1 | SQLite job leasing with concurrent SSE readers | [0002](adr/0002-job-backend-and-sqlite.md#phase-0-spike-sqlite-leasing-and-sse) | done (2026-12-05) |
| 2 | yt-dlp subprocess progress parsing | [0005](adr/0005-ytdlp-lifecycle.md#phase-0-spike-progress-parsing) | done (2026-12-05); the cancellation criterion failed and is replaced by rules for the job |
| 3 | Music Assistant `music/sync` and provider ID discovery | [0001](adr/0001-architecture.md#phase-0-spike-music-assistant-musicsync) | done (2026-12-16) on Music Assistant 2.10.16: scoped sync passes; chapters are visible only in an *Audiobooks* folder ([report](spikes/2026-12-music-assistant-sync.md)) |
| 4 | Bookmarklet hand-off in Chrome, Safari and Firefox | [0004](adr/0004-bookmarklet-handoff.md#phase-0-spike-three-browsers) | done (2026-12-06); the later changes rerun in Chrome only (2026-12-15); a denied clipboard and Safari without a tab not run |
| 5 | Renditions on arm64 | [0001](adr/0001-architecture.md#phase-0-spike-arm64-renditions) | done on Apple silicon (2026-12-05); Raspberry Pi 5 not measured |
| 6 | bgutil sidecar image flavour (bare/Node or `-deno`) | [0005](adr/0005-ytdlp-lifecycle.md#phase-0-spike-bgutil-image-flavour) | done (2026-12-05): `-deno`; runtime measured on arm64 only |
| 7 | Serving inside Home Assistant: Ingress path, identity, framing, event stream, bookmarklet link | [0023](adr/0023-serving-inside-home-assistant.md) | done (2026-12-16) on Home Assistant 2026.12.2, Chrome only: identity, framing and the event stream pass; the bookmarklet's fragment survives only when signed in; signing out does not end an Ingress session at once ([report](spikes/2026-12-home-assistant-ingress.md)) |
