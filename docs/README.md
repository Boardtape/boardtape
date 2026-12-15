# Boardtape documentation

These docs are plain Markdown, read directly on GitHub. A docs site (Docusaurus or Starlight) will be built from this folder once the user guide grows (Phase 3).

## Contents

- **[Database](database.md):** upgrades, backups (SQLite and PostgreSQL), going back to an older version, and the rules for migration revisions.
- **[Releasing](releasing.md):** tags, PyPI trusted publishing, images and `:latest`, the GitHub Release, one-time repository setup, recovering from a partial release.
- **Versioning and stability** are covered in the [project README](../README.md#versioning-and-stability).
- **[Architecture decision records](adr/):**

  | ADR | Decision |
  |---|---|
  | [0001](adr/0001-architecture.md) | Architecture, scope and roadmap |
  | [0002](adr/0002-job-backend-and-sqlite.md) | Job backend and the SQLite connection policy |
  | [0003](adr/0003-users-libraries-authz.md) | Users, libraries and authorization |
  | [0004](adr/0004-bookmarklet-handoff.md) | Bookmarklet hand-off to the UI |
  | [0005](adr/0005-ytdlp-lifecycle.md) | yt-dlp lifecycle and the PO-token sidecar |
  | [0006](adr/0006-open-interface-decisions.md) | Open interface decisions for Phase 1 (proposed) |

## Phase 0 spikes

Each spike's outcome is recorded in the ADR it informs.

| # | Spike | ADR | Status |
|---|---|---|---|
| 1 | SQLite job leasing with concurrent SSE readers | [0002](adr/0002-job-backend-and-sqlite.md#phase-0-spike-sqlite-leasing-and-sse) | done (2026-12-05) |
| 2 | yt-dlp subprocess progress parsing | [0005](adr/0005-ytdlp-lifecycle.md#phase-0-spike-progress-parsing) | done (2026-12-05); the cancellation criterion failed and is replaced by rules for the job |
| 3 | Music Assistant `music/sync` and provider ID discovery | [0001](adr/0001-architecture.md#phase-0-spike-music-assistant-musicsync) | pending |
| 4 | Bookmarklet hand-off in Chrome, Safari and Firefox | [0004](adr/0004-bookmarklet-handoff.md#phase-0-spike-three-browsers) | done (2026-12-06); the later changes rerun in Chrome only (2026-12-15); a denied clipboard and Safari without a tab not run |
| 5 | Renditions on arm64 | [0001](adr/0001-architecture.md#phase-0-spike-arm64-renditions) | done on Apple silicon (2026-12-05); Raspberry Pi 5 not measured |
| 6 | bgutil sidecar image flavour (bare/Node or `-deno`) | [0005](adr/0005-ytdlp-lifecycle.md#phase-0-spike-bgutil-image-flavour) | done (2026-12-05): `-deno`; runtime measured on arm64 only |
