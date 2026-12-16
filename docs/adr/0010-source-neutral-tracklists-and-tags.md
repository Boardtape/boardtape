# ADR-0010: Source-neutral tracklists and tags

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) ING-9, PUB-4, PUB-5.
- **Deadline:** before Phase 1 publishes files. After that, users' libraries and media servers already hold the old file names, tags and sidecars.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Source-neutral tracklists and tags", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The tracklist format, the published tags and the CUE sidecar all name YouTube. A second source would have to copy code or publish files that claim to come from YouTube.

## Problem, options and recommendation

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

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before Phase 1 publishes files.
