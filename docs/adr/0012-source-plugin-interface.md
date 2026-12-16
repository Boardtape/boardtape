# ADR-0012: The SourcePlugin interface and its neighbours

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SUB-3, SET-3, PLY-2.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("SourcePlugin", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

A review of the `SourcePlugin` protocol and the models around it found gaps in discovery, extraction, link resolution and the hand-off to setlist and player plugins.

## Problem, options and recommendation

- **Incremental discovery.** `discover` has no way to stop early. Recommendation: yield newest first, and accept `since` or an opaque cursor that the core stores.
- **Double extraction.** `metadata()` and `download()` each run yt-dlp's extraction. Recommendation: let `DownloadedMedia` carry the metadata it already has, and drop `info_path`.
- **Short links.** `claims()` is sync and offline, so it can't follow a redirecting link, such as one from a URL shortener. Options: an optional async `resolve(url)` step before `claims()`; or require the full URL. Recommendation: an optional async `resolve(url)`.
- **Extension data.** There's no place for source-specific data. Recommendation: a `provider_data: dict[str, JSON]` field on the source models, stored but never interpreted by the core.
- **Hand-off to `setlist_youtube`.** It needs the chapters and description from `SourceMetadata`, but `ImportPayload` has no typed field for them. Recommendation: a typed `metadata: SourceMetadata | None` on the payload.
- **`PublishedChange.paths`.** It isn't defined whether these are storage keys or host paths. Recommendation: storage keys, plus the storage instance id; players map them to their own paths.
- **`NotifyResult`.** `delivered=False` doesn't say whether to retry. Recommendation: add `retryable`, and fill `retry_after` from a 429's `Retry-After`.
- **`EntryKind`.** It's defined but never set. Decide its values with the parser, or remove it.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
