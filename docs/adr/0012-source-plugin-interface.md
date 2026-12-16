# ADR-0012: The SourcePlugin interface and its neighbours

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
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

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #26](https://github.com/Boardtape/boardtape/issues/26#issuecomment-7783235435):

> Accepted as recommended. For EntryKind: keep it, and have the tracklist parser set it.

For `EntryKind`, which the problem list left open, the decision keeps it and has the tracklist parser set it.

## Consequences

Plan work package 1.1 makes the interface changes before SDK 0.1 on PyPI. `EntryKind` stays, with its current values, and the tracklist parser sets it (work package 5.1): a line that 1001tracklists marks as an unknown track is `id`, one it marks as a mashup is `mashup`, and anything else is `track`. Under [ADR-0007](0007-stored-values.md) a value added later does not block a rollback.
