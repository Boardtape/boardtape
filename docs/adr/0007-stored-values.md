# ADR-0007: Stored values are open strings

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly; it decides whether a release can be rolled back.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Stored values", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The SDK models that are written to the database use closed enums and literals, which makes every new value a one-way change.

## Problem, options and recommendation

- **Problem.** Stored models use closed enums and literals: `SourceRef.kind`, `SourceItem.live_status`, `EntryKind`, `TimingSource`, `DeliveryConventions.renditions` and `tag_schema`, `PublishedChange.event` and `PluginHealth.status`. `load_stored()` tolerates unknown *fields*, but not unknown *values*. So a release that adds a value can't be rolled back without a database restore (ADR-0001).
- **Options:**
  - keep closed enums, and document every new value as a one-way change;
  - closed enums plus an `unknown` member that `load_stored()` maps unknown values to (this loses the value);
  - open strings, with the known values as constants.
- **Recommendation:** open strings with known constants. Writers use the constants; readers keep values they don't know and treat them as "other".

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
