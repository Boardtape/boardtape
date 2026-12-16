# ADR-0006: Open interface decisions for Phase 1

- **Status:** superseded (2026-12-15) by ADR-0007 to ADR-0022. It was never accepted: it listed about forty open items under one status, and the [planning process](../process.md) asks for one decision per ADR. No item was decided here.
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

This ADR decided nothing. Each group of items is now its own proposed ADR, with the original problem, options and recommendation carried over unchanged. The headings below are kept so that existing links still land on the right pointer.

| ADR | Decision | Deadline | Status |
|---|---|---|---|
| [ADR-0007](0007-stored-values.md) | Stored values are open strings | Before sdk 0.1 on pypi | proposed |
| [ADR-0008](0008-units-and-absent-values.md) | Units and absent values in SDK models | Before sdk 0.1 on pypi | proposed |
| [ADR-0009](0009-storage-driver-contract.md) | The StorageDriver contract | Before sdk 0.1 on pypi | proposed |
| [ADR-0010](0010-source-neutral-tracklists-and-tags.md) | Source-neutral tracklists and tags | Before phase 1 publishes files | proposed |
| [ADR-0011](0011-job-context.md) | The job context | Before sdk 0.1 on pypi | proposed |
| [ADR-0012](0012-source-plugin-interface.md) | The SourcePlugin interface and its neighbours | Before sdk 0.1 on pypi | proposed |
| [ADR-0013](0013-sdk-public-surface.md) | The SDK public surface | Before sdk 0.1 on pypi | proposed |
| [ADR-0014](0014-sdk-licence.md) | The SDK licence | Before the first outside contribution to `packages/sdk` | proposed |
| [ADR-0015](0015-plugin-install-directory.md) | Where third-party plugins are installed | Before sdk 0.1 on pypi | proposed |
| [ADR-0016](0016-download-job-environment.md) | The download job: proxy, audio format, caches, workdir and retries | Before phase 1 ships `source_youtube` | proposed |
| [ADR-0017](0017-database-lifecycle.md) | Database lifecycle: migration at startup, resets, file modes, time zones and errors | Before schema 0001 | proposed |
| [ADR-0018](0018-first-run-setup-and-write-routes.md) | First-run setup and write routes | Before schema 0001 | proposed |
| [ADR-0019](0019-environment-variable-namespaces.md) | Environment variable namespaces | Before sdk 0.1 on pypi | proposed |
| [ADR-0020](0020-library-safety.md) | Library safety | Before phase 1 publishes files | proposed |
| [ADR-0021](0021-performance.md) | Performance of renditions, sweeps, streams and connections | Before phase 1 publishes files | proposed |
| [ADR-0022](0022-weekly-rebuild-review.md) | Review of the weekly yt-dlp rebuild | Before phase 1 publishes files | proposed |

### Stored values

Moved to [ADR-0007](0007-stored-values.md).

### Units and absent values

Moved to [ADR-0008](0008-units-and-absent-values.md).

### StorageDriver gaps

Moved to [ADR-0009](0009-storage-driver-contract.md).

### Source-neutral tracklists and tags

Moved to [ADR-0010](0010-source-neutral-tracklists-and-tags.md).

### Job context

Moved to [ADR-0011](0011-job-context.md).

### SourcePlugin

Moved to [ADR-0012](0012-source-plugin-interface.md).

### SDK public surface

Re-exports, errors, capabilities and the CUE timecode moved to [ADR-0013](0013-sdk-public-surface.md). The SDK licence moved to [ADR-0014](0014-sdk-licence.md).

### Deployment contract

| Item | Now in |
|---|---|
| Plugin install directory | [ADR-0015](0015-plugin-install-directory.md) |
| Proxy support, job workdir, audio format, Deno's cache | [ADR-0016](0016-download-job-environment.md) |
| Auto-migration, `migrate --down base`, SQLite file permissions | [ADR-0017](0017-database-lifecycle.md) |
| First-run setup wizard, write routes | [ADR-0018](0018-first-run-setup-and-write-routes.md) |
| Environment variable namespaces | [ADR-0019](0019-environment-variable-namespaces.md) |

### Library safety

An unmounted library, stale temp files, case-insensitive filesystems and import files moved to [ADR-0020](0020-library-safety.md). Retries after an interrupted job moved to [ADR-0016](0016-download-job-environment.md).

### Before schema 0001

Time zones on SQLite and the core exception base moved to [ADR-0017](0017-database-lifecycle.md).

### Performance

Moved to [ADR-0021](0021-performance.md).

### Supply chain

Moved to [ADR-0022](0022-weekly-rebuild-review.md).

### Simplifications

Each of these is worth doing on its own. None changes behaviour.

- **The `Target` union** in `db/migrate.py` (URL, engine or connection) makes every entry point handle three cases. Accept a URL or an engine only. *Deadline:* before schema 0001.
- **`PluginError.__reduce__`** exists for pickling (process pools, the Phase 2 remote worker), but the `jobs` table and an HTTP worker need JSON anyway. Use `to_dict()`/`from_dict()` and drop `__reduce__`, so there's one way to serialise errors. *Deadline:* before SDK 0.1 on PyPI.
- **`requires_sdk`** duplicates the package's `Requires-Dist` on `boardtape-sdk`. Read the requirement from the distribution's metadata instead. *Deadline:* before SDK 0.1 on PyPI.
- **`GROUP_METHODS`** in the registry is a hand-copied list of the protocols' methods. Derive it from the protocols. *Deadline:* before SDK 0.1 on PyPI.
- **`Phase1Plugin` stubs** are registered as real entry points, so the UI will list plugins that do nothing. Register each one only when it works. *Deadline:* before Phase 1 publishes files.
- **The genre "DJ Set"** is hardcoded twice (`renditions/tags.py` and `renditions/cue.py`), and it's wrong for concerts. Make it one setting, per library or per subscription. *Deadline:* before Phase 1 publishes files.
- **`probe.Chapter`** duplicates the SDK's `SourceChapter`. Use one type. *Deadline:* before SDK 0.1 on PyPI.

These are refactors, not decisions, so they have no ADR. Each is done by a pull request before its deadline.

## Consequences

- **SDK 0.1 waits for** ADR-0007 to ADR-0009, ADR-0011 to ADR-0013, ADR-0015 and ADR-0019.
- **Schema 0001 waits for** ADR-0017 and ADR-0018.
- **`source_youtube` waits for** ADR-0016.
- **Publishing files waits for** ADR-0010, ADR-0020, ADR-0021 and ADR-0022.
- **The SDK licence** (ADR-0014) is decided before the first outside contribution to `packages/sdk`.
