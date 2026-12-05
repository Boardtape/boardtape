# ADR-0006: Open interface decisions for Phase 1

- **Status:** proposed (2026-12-04).
- **Deciders:** the Boardtape maintainers.

## Context

A design review of the Phase 0 code found interface problems that are cheap to fix now and expensive later. Most of them are in the SDK, the stored models and the deployment contract. Phase 0 fixed the small ones. The maintainers decided that the bigger changes land in Phase 1, and that this ADR records them until each one is decided.

Each item has a deadline: the last point at which it can change without breaking someone.

| Deadline | Why it's a deadline |
|---|---|
| **Before SDK 0.1 on PyPI** | After that, third-party plugins depend on the interface. The early `0.1.0a1` pre-release that claims the PyPI names doesn't count: pre-releases promise no stability. |
| **Before schema 0001** | After that, a change needs a migration, and stored rows already use the old form. |
| **Before Phase 1 ships `source_youtube`** | After that, people download with it, and work around what it lacks. |
| **Before Phase 1 publishes files** | After that, users' libraries and media servers already hold the old file names, tags and sidecars. |

## Decision

Each item below gives the problem, the options, a recommendation and its deadline. When an item is decided, record the outcome under it (or in a new ADR that supersedes it) and change the code before the deadline.

### Stored values

- **Problem.** Stored models use closed enums and literals: `SourceRef.kind`, `SourceItem.live_status`, `EntryKind`, `TimingSource`, `DeliveryConventions.renditions` and `tag_schema`, `PublishedChange.event` and `PluginHealth.status`. `load_stored()` tolerates unknown *fields*, but not unknown *values*. So a release that adds a value can't be rolled back without a database restore (ADR-0001).
- **Options:**
  - keep closed enums, and document every new value as a one-way change;
  - closed enums plus an `unknown` member that `load_stored()` maps unknown values to (this loses the value);
  - open strings, with the known values as constants.
- **Recommendation:** open strings with known constants. Writers use the constants; readers keep values they don't know and treat them as "other".
- **Deadline:** before SDK 0.1 on PyPI.

### Units and absent values

- **Problem.** Units are mixed: `SourceChapter.start` and `SourceMetadata.duration` are float seconds, `EntryTime.start_ms` is int milliseconds, and `upload_date` is a `YYYYMMDD` string. Absent values are sometimes `""` (`SetlistCandidate.title`, `performer`, `source_url`) and sometimes `None`.
- **Options:** float seconds everywhere; int milliseconds everywhere; leave as is and document each field.
- **Recommendation:**
  - durations and offsets in int milliseconds (`_ms` suffix);
  - calendar dates as `datetime.date`, instants as `AwareDatetime`;
  - `None` for absent, never `""`.
- **Deadline:** before SDK 0.1 on PyPI.

### StorageDriver gaps

- **Soft delete.**
  - *Problem:* trash and temp names live in the reserved `.boardtape-` namespace, so the core can't soft-delete through the protocol.
  - *Options:* driver methods `trash(key)` and `restore(key)`; or core-private operations that bypass the key check for the reserved namespace only.
  - *Recommendation:* `trash`/`restore` on the driver. Only the driver knows whether a same-volume rename is possible (filesystem, SMB) or a copy is needed (S3).
- **Key/prefix conflicts.**
  - *Problem:* "a key can't also be a prefix of another key" is costly and racy on object stores, where it needs a listing before every write.
  - *Options:* keep it a MUST for every driver; make it a MAY, and have the layout templates guarantee it by construction.
  - *Recommendation:* MAY. Filesystem drivers still raise `storage.conflict`; the core never generates such a pair.
- **Range and stream reads.**
  - *Problem:* `get(key, dest)` only copies a whole object to a local path. Phase 2 streaming from SMB or S3 needs ranges.
  - *Options:* add `open_range(key, start, length)` now; add it in Phase 2 behind a capability.
  - *Recommendation:* reserve the method name and a capability now, implement it in Phase 2.
- **Unspecified semantics.** Decide and document:
  - whether `put` may consume (move) `src`, or must leave it;
  - whether a driver must verify `meta.content_hash`, may, or must ignore it;
  - whether `get` is atomic at `dest` (a temp file then a rename);
  - what readers see during a non-atomic S3 `move` (copy then delete).
  - *Recommendation:* `put` leaves `src`; the driver verifies `content_hash` when it's given; `get` is atomic; during `move`, readers may see both keys but never neither.
- **Deadline:** before SDK 0.1 on PyPI.

### Source-neutral tracklists and tags

- **Problem.** The format is still tied to YouTube:
  - the bookmarklet export (`superset.tracklist/1`) requires `youtube_id`;
  - published files carry a `YOUTUBE_ID` tag and a `REM YOUTUBE_ID` line in the CUE sidecar;
  - the baseline tags are built in `source_youtube/metadata.py`, so another source would have to copy that code.
- **Options:**
  - keep the YouTube fields, and add others per source;
  - a source-neutral format and source-neutral tags.
- **Recommendation:**
  - a `boardtape.tracklist/1` schema with an optional `media[]` list (source, id, URL). The parser keeps reading `superset.tracklist/1`;
  - source-neutral tags and CUE lines (a source name and an id, for example `SOURCE` and `SOURCE_ID`);
  - baseline tagging moves into the core; sources only supply `SourceMetadata`.
- **Deadline:** before Phase 1 publishes files.

### Job context

- **Cancellation.**
  - *Problem:* there are several paths: task cancellation, `JobContext.cancelled` plus `raise_if_cancelled()`, and the SDK's own `Cancelled` exception.
  - *Recommendation:* task cancellation only (`asyncio.CancelledError`), plus a read-only `cancelled` flag for code that must clean up between steps.
- **Progress.**
  - *Problem:* `progress()` is async, so every update is an await on the core, and a chatty plugin slows itself down.
  - *Recommendation:* a sync, non-blocking `progress(fraction, *, stage, message, done, total)`. The core coalesces updates and writes them at its own pace.
- **Warnings.**
  - *Problem:* `emit_warning(code, hint)` has no human-readable message.
  - *Recommendation:* `emit_warning(code, message, *, hint=None)`.
- **Search outside jobs.**
  - *Problem:* `SetlistSearcher.search` takes a `JobContext`, but a search is interactive, not a job.
  - *Recommendation:* `search(query)`, using the instance's `PluginContext`.
- **Rate limits.**
  - *Problem:* `rate_limit` is a `ClassVar`, so every instance of a source shares one policy, and "request" isn't defined.
  - *Recommendation:* a per-instance `rate_limit`, which config can tune. Define a request as one call to the remote service (one HTTP request, or one yt-dlp run).
- **Secrets.**
  - *Problem:* secrets are reachable from both `PluginContext` and `JobContext`, and plugins can't declare which they need.
  - *Recommendation:* one home (`PluginContext.secrets`). Plugins declare secrets as `SecretStr` fields of their `config_model`, so the UI can render and redact them.
- **Deadline:** before SDK 0.1 on PyPI.

### SourcePlugin

- **Incremental discovery.** `discover` has no way to stop early. Recommendation: yield newest first, and accept `since` or an opaque cursor that the core stores.
- **Double extraction.** `metadata()` and `download()` each run yt-dlp's extraction. Recommendation: let `DownloadedMedia` carry the metadata it already has, and drop `info_path`.
- **Short links.** `claims()` is sync and offline, so it can't follow a redirecting link, such as one from a URL shortener. Options: an optional async `resolve(url)` step before `claims()`; or require the full URL. Recommendation: an optional async `resolve(url)`.
- **Extension data.** There's no place for source-specific data. Recommendation: a `provider_data: dict[str, JSON]` field on the source models, stored but never interpreted by the core.
- **Hand-off to `setlist_youtube`.** It needs the chapters and description from `SourceMetadata`, but `ImportPayload` has no typed field for them. Recommendation: a typed `metadata: SourceMetadata | None` on the payload.
- **`PublishedChange.paths`.** It isn't defined whether these are storage keys or host paths. Recommendation: storage keys, plus the storage instance id; players map them to their own paths.
- **`NotifyResult`.** `delivered=False` doesn't say whether to retry. Recommendation: add `retryable`, and fill `retry_after` from a 429's `Retry-After`.
- **`EntryKind`.** It's defined but never set. Decide its values with the parser, or remove it.
- **Deadline:** before SDK 0.1 on PyPI.

### SDK public surface

- **Re-exports.** `boardtape_sdk` exports only `__version__`, so plugin authors import from its modules, and every module is public by default. Recommendation: a curated set of top-level re-exports in `boardtape_sdk`, and everything else private.
- **Errors.** Apart from `PluginConfigError`, every error is a `PluginError` with a free code string. Recommendation: subclasses with fixed codes (for example storage conflict, not found, rate limited), still carrying `code` and `retryable`.
- **Capabilities.** `capabilities` is a set of free strings. Recommendation: a documented vocabulary per group, as constants.
- **CUE timecode.** CUE frame maths lives in `boardtape_sdk.timecode`, but only the server renders CUE. Recommendation: move it to the server.
- **The SDK licence.** It's AGPL-3.0-or-later today. Options: keep AGPL; LGPL-3.0-or-later for the SDK only. Relicensing later needs the consent of every DCO contributor to the SDK, so decide **before the first outside contribution** to `packages/sdk`.
- **Deadline:** before SDK 0.1 on PyPI (the licence earlier, as above).

### Deployment contract

- **Plugin install directory.** The image's root filesystem is read-only, so there's nowhere to install a third-party plugin. Recommendation: a directory such as `/data/plugins`, put on `sys.path` at startup. *Deadline:* before SDK 0.1 on PyPI.
- **Proxy support.** `--proxy` and the other proxy options are refused in `extra_args`, because they would send cookie-carrying requests through an arbitrary host, and proxy environment variables don't reach yt-dlp. Operators behind a proxy can't download at all. Recommendation: a dedicated `source_youtube` setting, validated as an `http(s)`/`socks5` URL, and shown as such in Settings. *Deadline:* before Phase 1 ships `source_youtube`.
- **Job workdir.** `/tmp` is a 256 MiB tmpfs in the Compose file: held in RAM, which a Raspberry Pi can't spare, and too small for a 3-hour download. Recommendation: `/data/work`. *Deadline:* before Phase 1 publishes files.
- **Audio format.** The progress spike (ADR-0005) found that `bestaudio[ext=m4a]`, the format chain's second choice, picks AAC 5.1 (format 258, three times the size of the stereo stream) when YouTube offers it. AC-3 and E-AC-3 formats also have the `m4a` extension. Options: keep the chain; prefer stereo AAC (`141/bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a]/bestaudio`; the `?` also admits a format whose channel count YouTube doesn't report); make the channel count a plugin setting. Recommendation: prefer stereo AAC, and keep the last two choices as fallbacks. *Deadline:* before Phase 1 ships `source_youtube`.
- **Deno's cache.** The image sets `DENO_DIR=/data/.cache/deno`, but `subprocess_env` passes no `DENO_DIR` and points `HOME` and `XDG_CACHE_HOME` into the job's workdir. So Deno, which yt-dlp runs to solve YouTube's challenges, builds a fresh cache there for every job, including an 85 MB `node_compat_bin/node` (ADR-0005, progress spike). Options: a read-only cache built into the image; a shared `DENO_DIR` under `/data/.cache/deno`, which every job writes, so one job could leave cache entries that a later job runs (the per-job cache isolates jobs from each other); keep the per-job cache. The cache can't go under `/tmp`: Compose mounts it `noexec`, and `node_compat_bin/node` is executed. Recommendation: a cache built into the image, if Deno then needs no writes; otherwise the shared `DENO_DIR`. The bgutil spike shows Deno tolerating a read-only `DENO_DIR` for its code cache (those writes fail silently), but not `node_compat_bin/node`, which yt-dlp's Deno writes and then runs; check that before choosing. *Deadline:* before Phase 1 ships `source_youtube`.
- **Auto-migration.** Decide whether `serve` migrates at startup, or refuses to start until `boardtape migrate` has run. Recommendation: migrate at startup for SQLite, refuse for PostgreSQL with several replicas. *Deadline:* before schema 0001.
- **Environment variable namespaces.** `BOARDTAPE_FFPROBE` and `BOARDTAPE_FFMPEG` bypass the settings. The Compose interpolation variables (`BOARDTAPE_VERSION`, `BOARDTAPE_PORT` …) share the prefix. Recommendation: move the tool paths into settings; give Compose-only names a prefix the server never reads. *Deadline:* before SDK 0.1 on PyPI.
- **`migrate --down base`.** It drops every table. Options: require a confirmation flag; remove it from the user CLI and keep it for tests. Recommendation: remove it from the user CLI. *Deadline:* before schema 0001.
- **SQLite file permissions.** Schema 0001 stores password hashes and secrets. Recommendation: create the database files with umask 077. *Deadline:* before schema 0001.
- **First-run setup wizard.** Until an admin exists, anyone who reaches the instance can create one. The always-on `Host` check stops DNS rebinding, but it accepts any IP address, so anyone on the network can still get there. Recommendation: without `server.base_url`, serve the wizard to loopback hosts only, and require a one-time setup token printed to the log. *Deadline:* before schema 0001.
- **Write routes.** Phase 0 has no route that changes anything, but the cross-site request guard (`Origin`/`Sec-Fetch-Site`, and no `text/plain` or form-encoded bodies) and the 1 MiB body limit already apply to every unsafe method. Every Phase 1 route that writes must keep both, and add authentication and an `authorize()` call (ADR-0003). A route that needs a bigger body, such as an upload, gets its own explicit limit rather than lifting the global one. *Deadline:* before schema 0001.

### Library safety

A review of the storage helpers before `0.1.0a1` found these gaps. None is reachable yet, because nothing writes to the library or imports files in Phase 0, but each must be closed before the code that would reach it ships.

- **An unmounted library.** If `/library` isn't mounted, writes either fail on the read-only root filesystem or, without `read_only`, land in the container's own layer and vanish with it. The image no longer declares `/library` as a volume, so Docker doesn't quietly create an anonymous one, but nothing refuses an unmounted path yet. Options: a marker file (such as `.boardtape-library`) written when a library is created, and required before every write; or comparing the root's `st_dev` with its parent's. Recommendation: the marker file. It also catches a mount of the wrong share, and works on SMB, where `st_dev` says little. *Deadline:* before Phase 1 publishes files.
- **Stale temp files.** `sweep_stale_tmp` exists, but nothing calls it, and it can't tell one job's temp file from another's. Recommendation: run it at startup and periodically, and track each job's temp files, so a sweep never removes one a running job still owns and a failed job's are removed at once. *Deadline:* before Phase 1 publishes files.
- **Retries after an interrupted job.** Tagging and remuxing replace the job's copy only through a temp file and a rename, so a killed job never leaves a half-tagged file, but the download itself (yt-dlp's `--continue`) and any step that never reached its rename can leave partial or stale files in the workdir, and a retry would build on them. Options: discard the workdir on every retry; or record the file's hash after the download and check it before reuse. Recommendation: a job cancelled or failed before yt-dlp printed its file line always starts again from an empty workdir; after that line, a retry reuses the workdir only if the hash recorded after the download still matches. The progress spike (ADR-0005) shows why: a job cancelled during the Opus-to-AAC transcode left a partial `<id>.m4a` (truncated, or still being finalised by ffmpeg when the workdir was listed) under a finished-looking name. *Deadline:* before Phase 1 ships `source_youtube`.
- **Case-insensitive filesystems.** vfat, exFAT, APFS and HFS+ in their default modes and most SMB shares fold case, so two keys that differ only by case (`Artist/Set.m4a`, `artist/set.m4a`) are one file there: the second write replaces the first and keeps the old spelling. `check_key()` allows both. (`move_into` already counts a name that differs only in case as taken, and never replaces an existing name.) Options: refuse a key that case-folds to an existing key (a listing before every write on object stores); or have the layout templates generate case-normalised keys, so the core never produces such a pair, with drivers raising `storage.conflict` when they detect one. Recommendation: the second, as for key/prefix conflicts above. *Deadline:* before Phase 1 publishes files.
- **Import files.** The import detector finds files by scanning a directory. Between the scan and the import, a scanned path can be replaced by a symlink or another file. `storage_local.detect.open_import_file()` opens each directory and the file relative to its parent without following symlinks, and returns the open file descriptor; `storage.atomic.stage_copy_fd()` stages a copy from it. Decision to make binding: the import job opens files only through these two, and never resolves a scanned path again. *Deadline:* before Phase 1 publishes files.

### Before schema 0001

- **Time zones on SQLite.** SQLite drops the time zone of a stored datetime, so an aware value reads back naive. Recommendation: a UTC `TypeDecorator` that stores UTC and returns aware datetimes.
- **A core exception base.** The `jobs` table stores `error{code, message, hint, retryable}`, but only `PluginError` carries a code. Recommendation: one core exception base with `code` and `retryable`, which `PluginError` and core errors share.
- **Deadline:** before schema 0001.

### Performance

- **Rendition I/O.** A file is read and written several times: remux, tag, copy into staging, hash. Recommendation: remux straight into the library staging file, and hash while copying.
- **`sweep_stale_tmp`.** It walks the whole library, including NAS snapshot directories (`@eaDir`, `#snapshot`). Recommendation: skip those, and sweep only the directories Boardtape wrote to.
- **SSE and the pool.** An SSE stream that holds a database connection starves the pool. Recommendation: keep the in-process fan-out, so streams never hold a connection.
- **WAL pragma retry.** The connect-time retry calls `time.sleep` on the event loop. It only happens in the first-open race, but it blocks every task meanwhile. Recommendation: make the retry async, or open the first connection before the loop starts.
- **Deadline:** before Phase 1 publishes files.

### Supply chain

- **Problem.** By design (ADR-0005), the weekly rebuild ships a new yt-dlp after a three-day cooldown, with no human review.
- **Options:** keep it automatic; require a maintainer's approval of the weekly run.
- **Recommendation:** keep it automatic for now, and revisit if a review gate is wanted.
- **Deadline:** before Phase 1 publishes files.

### Simplifications

Each of these is worth doing on its own. None changes behaviour.

- **The `Target` union** in `db/migrate.py` (URL, engine or connection) makes every entry point handle three cases. Accept a URL or an engine only. *Deadline:* before schema 0001.
- **`PluginError.__reduce__`** exists for pickling (process pools, the Phase 2 remote worker), but the `jobs` table and an HTTP worker need JSON anyway. Use `to_dict()`/`from_dict()` and drop `__reduce__`, so there's one way to serialise errors. *Deadline:* before SDK 0.1 on PyPI.
- **`requires_sdk`** duplicates the package's `Requires-Dist` on `boardtape-sdk`. Read the requirement from the distribution's metadata instead. *Deadline:* before SDK 0.1 on PyPI.
- **`GROUP_METHODS`** in the registry is a hand-copied list of the protocols' methods. Derive it from the protocols. *Deadline:* before SDK 0.1 on PyPI.
- **`Phase1Plugin` stubs** are registered as real entry points, so the UI will list plugins that do nothing. Register each one only when it works. *Deadline:* before Phase 1 publishes files.
- **The genre "DJ Set"** is hardcoded twice (`renditions/tags.py` and `renditions/cue.py`), and it's wrong for concerts. Make it one setting, per library or per subscription. *Deadline:* before Phase 1 publishes files.
- **`probe.Chapter`** duplicates the SDK's `SourceChapter`. Use one type. *Deadline:* before SDK 0.1 on PyPI.

## Consequences

- **SDK 0.1 waits for these decisions.** The `v0.1.0a1` pre-release that secures the PyPI names may ship first, because 0.x pre-releases promise no stability.
- **Schema 0001 waits for its items,** so the first migration is the one users keep.
- **Every item gets an outcome here,** or in a superseding ADR, before its deadline. This ADR is accepted once every item has one.
