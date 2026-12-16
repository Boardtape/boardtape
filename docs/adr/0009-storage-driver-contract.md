# ADR-0009: The StorageDriver contract

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) REC-7, REC-8, PUB-7, PUB-9.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("StorageDriver gaps", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The `StorageDriver` protocol has no soft delete, a conflict rule that object stores cannot keep cheaply, no range reads, and several behaviours it leaves unsaid.

## Problem, options and recommendation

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

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
