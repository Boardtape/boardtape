# ADR-0008: Units and absent values in SDK models

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Units and absent values", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The SDK models mix units and mix two ways of saying "no value". Plugin authors and the core both have to remember which field uses which.

## Problem, options and recommendation

- **Problem.** Units are mixed: `SourceChapter.start` and `SourceMetadata.duration` are float seconds, `EntryTime.start_ms` is int milliseconds, and `upload_date` is a `YYYYMMDD` string. Absent values are sometimes `""` (`SetlistCandidate.title`, `performer`, `source_url`) and sometimes `None`.
- **Options:** float seconds everywhere; int milliseconds everywhere; leave as is and document each field.
- **Recommendation:**
  - durations and offsets in int milliseconds (`_ms` suffix);
  - calendar dates as `datetime.date`, instants as `AwareDatetime`;
  - `None` for absent, never `""`.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #22](https://github.com/Boardtape/boardtape/issues/22#issuecomment-7783171627):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.1 renames durations and offsets to int milliseconds with an `_ms` suffix, types dates as `datetime.date` and instants as `AwareDatetime`, and replaces `""` with `None`, before SDK 0.1 on PyPI.
