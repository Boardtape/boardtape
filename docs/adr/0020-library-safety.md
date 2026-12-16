# ADR-0020: Library safety

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) PUB-8, PUB-9, PUB-10, IMP-4.
- **Deadline:** before Phase 1 publishes files. After that, users' libraries and media servers already hold the old file names, tags and sidecars.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Library safety", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The library is the user's own media folder, often a shared one. These are the gaps a review found in how Boardtape will write to it and import from it.

## Problem, options and recommendation

A review of the storage helpers before `0.1.0a1` found these gaps. None is reachable yet, because nothing writes to the library or imports files in Phase 0, but each must be closed before the code that would reach it ships.

- **An unmounted library.** If `/library` isn't mounted, writes either fail on the read-only root filesystem or, without `read_only`, land in the container's own layer and vanish with it. The image no longer declares `/library` as a volume, so Docker doesn't quietly create an anonymous one, but nothing refuses an unmounted path yet. Options: a marker file (such as `.boardtape-library`) written when a library is created, and required before every write; or comparing the root's `st_dev` with its parent's. Recommendation: the marker file. It also catches a mount of the wrong share, and works on SMB, where `st_dev` says little. *Deadline:* before Phase 1 publishes files.
- **Stale temp files.** `sweep_stale_tmp` exists, but nothing calls it, and it can't tell one job's temp file from another's. Recommendation: run it at startup and periodically, and track each job's temp files, so a sweep never removes one a running job still owns and a failed job's are removed at once. *Deadline:* before Phase 1 publishes files.
- **Case-insensitive filesystems.** vfat, exFAT, APFS and HFS+ in their default modes and most SMB shares fold case, so two keys that differ only by case (`Artist/Set.m4a`, `artist/set.m4a`) are one file there: the second write replaces the first and keeps the old spelling. `check_key()` allows both. (`move_into` already counts a name that differs only in case as taken, and never replaces an existing name.) Options: refuse a key that case-folds to an existing key (a listing before every write on object stores); or have the layout templates generate case-normalised keys, so the core never produces such a pair, with drivers raising `storage.conflict` when they detect one. Recommendation: the second, as for key/prefix conflicts in [ADR-0009](0009-storage-driver-contract.md). *Deadline:* before Phase 1 publishes files.
- **Import files.** The import detector finds files by scanning a directory. Between the scan and the import, a scanned path can be replaced by a symlink or another file. `storage_local.detect.open_import_file()` opens each directory and the file relative to its parent without following symlinks, and returns the open file descriptor; `storage.atomic.stage_copy_fd()` stages a copy from it. Decision to make binding: the import job opens files only through these two, and never resolves a scanned path again. *Deadline:* before Phase 1 publishes files.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #34](https://github.com/Boardtape/boardtape/issues/34#issuecomment-7783440245):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Before Phase 1 publishes files: work package 4.1 adds the library marker file, required before every write, and case-folded conflict detection in the local driver; 4.6 runs the staging sweep at startup and on a timer, tracking each job's temp files (PUB-10); layout templates generate case-normalised keys; and the import job opens scanned files only through `open_import_file()` and `stage_copy_fd()` (IMP-4).
