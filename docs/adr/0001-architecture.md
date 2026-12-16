# ADR-0001: Architecture, scope and roadmap

- **Status:** accepted (2026-12-04). The arm64 renditions spike is done (2026-12-05); the Music Assistant spike is done (2026-12-16).
- **Deciders:** the Boardtape maintainers.

## Context

Boardtape is the open-source successor to *superset*, a private single-host prototype. The prototype proved the whole pipeline on one machine:

- cookie-free yt-dlp, with bgutil PO tokens when YouTube asked for them;
- 1001tracklists exports turned into CUE sidecars and embedded MP4 chapters;
- tagging;
- Music Assistant over SMB.

But it was tied to that one host: a bash orchestrator, systemd units, `flock`, a filesystem-as-queue and hardcoded paths.

## Decision

### Shape

- **One Python application** in a uv workspace:
  - `boardtape-sdk`: protocols, models and pure helpers;
  - `boardtape`: the API, jobs, renditions, storage, CLI and first-party plugins.
- **API first.** FastAPI (≥ 0.135, with native SSE) and Pydantic v2. OpenAPI 3.1 is the contract every client is generated from.
- **Plugins** are selectable drivers loaded from four entry-point groups: `boardtape.sources`, `boardtape.setlists`, `boardtape.storage`, `boardtape.players`.
  - First-party plugins use the same groups third parties do.
  - A plugin that fails to load is quarantined and listed with its error. It never takes the app down.
  - **Lifecycle:** one instance per configured plugin instance, built as `cls(config, context)`, where `config` is a validated `config_model` and `context` is a `PluginContext` (logger, shared HTTP client, secrets). The core calls `aclose()` once when the instance is reconfigured, disabled or shut down. Job-scoped calls also get a `JobContext`, and every coroutine must tolerate task cancellation.
  - **Setlist plugins** implement `SetlistImporter` (`accepts`, `import_`), `SetlistSearcher` (`search`), or both, matching their `import`/`search` capabilities.
  - **Load-time checks.** The registry checks each group's methods, and that each is `async` or plain as the protocol says. It also checks the attributes the core needs to build and schedule an instance: `version`, `capabilities` (a frozenset of strings), `config_model` (a pydantic model) and, for sources, `rate_limit`. Plugin ids must match `[a-z0-9][a-z0-9_-]{0,63}`.
  - **SDK models** reject unknown fields, so a plugin's typo fails at construction. Every datetime is timezone-aware. Stored records (database rows, queued jobs, webhook bodies) are read back with `load_stored()`, which ignores *fields* written by a newer version, for example after a rollback. A new enum or literal *value* still fails to load, so a release that adds one must say that downgrading past it needs a database restore. [ADR-0006](0006-open-interface-decisions.md#stored-values) proposes open strings instead.
  - **Storage keys** are checked by `check_key()`: relative, NFC-normalised, no control, bidi or other format characters except ZWNJ, ZWJ and the tag characters of a well-formed emoji flag sequence, none of the Windows/SMB-reserved characters `\ : ? * " < > |`, no segment ending in a dot or space, no device names such as `CON` or `COM1`, segments of at most 255 bytes, at most 1024 bytes in all, and nothing in the `.boardtape-` namespace. Any key valid there can be stored on a local filesystem, an SMB share and S3. `sanitize_segment()` turns free text, such as a set title, into a valid segment (`PLACEHOLDER_SEGMENT`, "Untitled", if nothing is left). A key can't also be a prefix of another key (`a` and `a/b`).
- **Database:** SQLAlchemy 2 (async) with Alembic.
  - SQLite (`aiosqlite`) at home, PostgreSQL (`psycopg`, the `postgres` extra) in the cloud.
  - Alembic runs with `render_as_batch=True` on SQLite.
- **Web UI:** React, TypeScript and Vite (pnpm), served by the API process. The design tokens in `web/src/theme/` carry the brand: Swiss-minimal, high-contrast, typographic, with a single board-tape accent and tabular-numeral timecodes.
- **Licence:** AGPL-3.0-or-later, REUSE-compliant, with DCO sign-off and no CLA.
- **Docs:** plain Markdown until the user guide matures (no MkDocs). Renovate is the only dependency bot.

### Ported core

These modules move from the prototype at commit `fa49c5b`, with attribution in `NOTICE` and dual `SPDX-FileCopyrightText` headers:

- timecode;
- text cleaning;
- the chapter planner;
- the CUE renderer;
- MP4 chapter remux;
- tags;
- atomic file helpers;
- ffprobe;
- the 1001tracklists parser;
- the import-dir file detector (`storage_local/detect.py`);
- the YouTube metadata baseline (`source_youtube/metadata.py`);
- the yt-dlp argument builder (`source_youtube/argv.py`);
- the bookmarklet extractor.

The port is proven by the golden CUE files. The bootstrap commit reproduces the prototype's goldens **byte for byte**, rendered with its generator string. A later commit regenerates them with a fixed `boardtape` generator line, and that line is the only difference.

### Storage invariant

Library files appear only by atomic rename, and only when their content changed. Small sidecars (CUE, cover) are compared byte for byte by `write_if_changed`; for audio, `stage_copy` always copies, and the caller skips it when the stored content hash already matches.

`/tmp`, `/data` and `/library` are separate mounts. So `storage.atomic.stage_copy` stages a hidden `.<name>.<random>.boardtape-tmp` copy *in the destination directory* (the name cut to 100 bytes, so any valid file name can be staged), fsyncs it, and only then calls `os.replace`. Nothing is ever renamed across filesystems, which would fail with `EXDEV`. In Phase 1, trash will live in `/library/.boardtape-trash/`, so a soft delete is also a same-filesystem rename.

The library is often a shared folder that other users can write to, so the staging rules are strict:

- **Temp files** get an unpredictable name and are created with `O_EXCL | O_NOFOLLOW`. `sweep_stale_tmp` removes those left by a crash. Nothing calls it yet; Phase 1 will run it at startup and periodically ([ADR-0006](0006-open-interface-decisions.md#library-safety)).
- **Symlinks** planted in the library are never followed. Every atomic helper that writes into the library takes its `root=` and walks from it to the destination one directory at a time, with `O_NOFOLLOW`. The root itself may be a symlink (libraries are often mounted that way), but a symlinked directory anywhere below it is refused, never followed. The import detector skips symlinks too, and `index_by_source_id()` indexes the import directory in one pass.
- **Change detection** reads only a regular file of the expected size, never through a symlink or from a FIFO; anything else is replaced, not followed.
- **Permissions:** a new file gets `0644` and a replaced file keeps its mode. The job's own file mode (often `0600`) is never copied.
- **Tagging and remuxing** only ever touch the job's working copy, which is then staged in.

### Phase 0 CI scope

Real jobs now:

| Job | Runs |
|---|---|
| `lint` | `uv lock --check`, ruff, pyright, `reuse lint`, actionlint, the LICENSE/NOTICE-copy parity check, the tool-pin consistency check, the DCO sign-off check |
| `test` | Python 3.12 and 3.15 × SQLite and Postgres 17 |
| `migrations` | up, down to base, up, then an autogenerate drift check, on both databases |
| `web` | `tsc`, eslint, vitest, `vite build` |
| `web-ui-tests` | the server's tests against the built UI (`BOARDTAPE_REQUIRE_WEB_DIST=1`) |
| `package` | `uv build` of both packages, with the web UI built in, then `check-dist.py` on the wheels and sdists (`release.yml` runs the same check) |
| `clients` | the bookmarklet's `node --test` suite and build |
| `docker` | builds the image and checks `/api/v1/system/health` and the placeholder UI |

A separate workflow, `deps.yml` ("Dependency range"), runs the tests against the newest versions the packages allow (Python 3.15) and against the lowest versions of their direct dependencies (Python 3.12), on pull requests, on `main` and daily. It is informational: an upstream release that breaks `newest` doesn't block unrelated pull requests.

Deferred to Phase 1:

- the OpenAPI breaking-change diff (there's no API surface to protect yet);
- the Playwright E2E test of the four screens;
- the Compose smoke test that ingests from a fake source through to a webhook.

CI never contacts YouTube or 1001tracklists.

### Release isolation

`release.yml` runs on `v*` tags:

| Job | Permissions |
|---|---|
| `check` (tag, release notes, pins, tests) | no OIDC token |
| `web` (the UI build) | no OIDC token |
| `dist` (wheels and sdists, in a clean job) | no OIDC token |
| `ffmpeg-source` (the FFmpeg source for the GitHub Release, after `check`) | `contents: read`, no OIDC token |
| `image` (environment `ghcr`, after `check` and `ffmpeg-source`) | `packages: write`, no OIDC token |
| `publish-sdk` (environment `pypi-sdk`, after `dist` and `image`) | `id-token: write` |
| `publish-server` (environment `pypi`, after `publish-sdk`) | `id-token: write` |
| `latest` (environment `ghcr`, stable releases only, after `check` and `image`) | `packages: write`, no OIDC token |
| `github-release` (after `publish-server` and `ffmpeg-source`; notes from `CHANGELOG.md`) | `contents: write`, no OIDC token |

`image` builds and pushes the multi-arch image as `:<version>`; it never touches `:latest`. The `latest` job (`latest.yml`) moves `:latest`, and it's the only job in the `ghcr-latest` concurrency group, which it shares with the weekly rebuild. It runs beside the publish jobs, not before them, so a failed or cancelled `:latest` move never holds up PyPI.

Both PyPI projects have **pending trusted publishers**. A pending publisher doesn't reserve the name: until the first upload, anyone can register it, and the pending publisher is then invalidated. We accept that risk rather than publish empty placeholder packages, and plan an early `v0.1.0a1` pre-release once CI is green. That release claimed both names on 2026-12-05. See [releasing](../releasing.md#pypi-trusted-publishers).

## Consequences

- **Single process, durable jobs.** Homelab installs run one container with SQLite. That forces the job design in ADR-0002.
- **Plugins must be AGPL-compatible.** Third-party plugins load in-process, so their licences must be compatible.
- **Some tests need ffmpeg.** Media tests require `ffmpeg` and `ffprobe` and are skipped without them. CI installs both.

## Roadmap

Moved to [Roadmap](../roadmap.md) on 2026-12-15, unchanged. Phase scope is a product decision, so it no longer lives in an architecture record ([How Boardtape plans work](../process.md#existing-documents)). This ADR still decides the architecture; it no longer decides what each phase contains.

## Phase 0 spike: Music Assistant `music/sync`

**Question.** The `player_music_assistant` plugin will call `music/sync` over Music Assistant's WebSocket API (`ws://host/ws`), authenticated with a long-lived token. It sends `args: {"media_types": [...], "providers": [<provider instance id>]}` and debounces the calls. Does that:

1. refresh only the library provider that holds the Boardtape library;
2. return promptly, rather than blocking until the scan finishes;
3. work with provider instance IDs a Settings picker can discover? That needs a command that lists provider instances with their domain and name, so users aren't typing IDs by hand.

**Method.**

1. Run against a live Music Assistant instance with a filesystem provider pointed at a test library.
2. Record the exact commands and messages, auth included.
3. Find the command that lists provider instances and the fields it returns.
4. Time a sync after adding one file.

**Pass criteria:**

- a scoped sync picks up a new file;
- provider IDs can be listed;
- the protocol is documented here, including the version-compatibility notes.

**Outcome (2026-12-16): passed, on Music Assistant 2.10.16.** The method, the protocol with its version notes, and the measurements are in the [spike report](../spikes/2026-12-music-assistant-sync.md).

- A `music/sync` with `providers: [<instance id>]` scans that one library folder and no other. It replies in about 50 ms with the background tasks it started, without waiting for the scan; on a small test library a new album, or a removed one, was in the library within 0.5 s.
- `providers` with `provider_type: "music"` lists instances with `instance_id`, `domain`, `name` and `type`. The folder path is not among them; with several Filesystem instances, `name` ends with the folder's name.
- The endpoint is `ws://<host>:8095/ws`. The token must be an administrator's Music Assistant token (Home Assistant tokens are rejected), and expires after one year.
- An embedded chapter is not shown in a Music Assistant folder of content type *Music*: a set is one track, or, with its CUE sheet, an album of one track per tracklist entry. In a folder of content type *Audiobooks*, the chapters are listed and seekable.

## Phase 0 spike: arm64 renditions

**Question.** Does the full rendition path work on `linux/arm64` (Raspberry Pi 5, Apple silicon hosts)? That's the ffmpeg chapter remux, mutagen tags and Pillow artwork in the Debian-based image. Do Deno and the yt-dlp challenge solver run there?

**Method.**

1. Build the image natively on arm64.
2. Run the ffmpeg-marked test suite inside a container. The release image ships neither the tests nor pytest, so use a test image built from it, or mount the tests and install pytest into a throwaway container.
3. Remux chapters into a synthetic file, then verify them with ffprobe.
4. Time a 2-hour synthetic set.

**Pass criteria:**

- the media tests pass in an arm64 container built from the release image;
- the remux time is recorded;
- no architecture-specific code paths are needed.

**Preliminary evidence (2026-12-04, not the spike):**

- The Phase 0 image builds natively on arm64 (Apple silicon, Docker 29).
- Its smoke test passes: health check, UI, `boardtape version`, `ffprobe -version`.
- `bundled-versions.json` reports yt-dlp 2026.11.23, yt-dlp-ejs 0.8.0, bgutil plugin 2.0.2 and Deno 2.9.8.

**Outcome (2026-12-05): passed on Apple silicon. A Raspberry Pi 5 was not measured.**

*Setup.* An Apple M5 running Docker 29.10.1 (LinuxKit 7.0.14), with native `linux/arm64` containers limited to 4 CPUs and 2 GB. The spike used the published `ghcr.io/boardtape/boardtape:0.1.0a1` arm64 image (index `sha256:23c0c588…`), not a local build, so it tested what users pull. A throwaway test image added pytest and pytest-asyncio from `uv.lock`, hash-checked, and the tests were mounted from the repository.

- **Tests.** All 29 ffmpeg-marked tests pass. So do all 377 tests in the 14 files that cover the rendition path (`test_artwork`, `test_atomic*`, `test_chapters*`, `test_grouping`, `test_matching`, `test_probe*`, `test_render`, `test_tagging`, `test_tags_crash_safety` and `test_validation`), with none skipped. The whole suite, at the time, gave 2,380 passed and 10 skipped (no PostgreSQL, git or ruff in the image). One failure was environmental: `test_autogenerate_on_sqlite_renders_batch_operations` ran alembic's ruff post-write hook, and the image has no ruff. It now turns the hooks off, since it tests batch mode.
- **A 2-hour set** (`scripts/spikes/renditions_bench.py`, five runs): a 116 MB, 128 kbit/s AAC file with 40 chapters and non-ASCII titles.

  | Step | Time |
  |---|---|
  | Chapter remux (ffmpeg, then the atomic replace) | 2.54–2.67 s |
  | ffprobe; the chapters read back match (start, end and title), and so does the duration | 15–20 ms |
  | Writing the same chapters again | no-op (the probed chapters match), 0 s |
  | Tags (mutagen); chapters still there afterwards | 0.13–0.55 s |
  | Artwork, 1920×1080 PNG to a 1080×1080 JPEG (Pillow) | 16–67 ms |

  Generating the synthetic file takes about 46 s, but that's the AAC encoder making test data, not a pipeline step.
- **Deno and the challenge solver.** In the same image, yt-dlp solved YouTube's JavaScript challenges with Deno 2.9.8 and downloaded (ADR-0005, progress spike).
- **No architecture-specific code.** Nothing in `packages/*/src` looks at the CPU architecture.

*Not covered:* a Raspberry Pi 5, which is much slower than an M5. The remux is mostly a file copy, so expect it to depend on the storage more than the CPU. amd64 is covered by CI: the whole suite on amd64 runners (with Ubuntu's ffmpeg, not the image's), and the image smoke test, which includes a chapter remux with the image's ffmpeg, on both amd64 and arm64 runners.
