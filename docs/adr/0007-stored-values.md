# ADR-0007: Stored values are open strings

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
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

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #21](https://github.com/Boardtape/boardtape/issues/21#issuecomment-7783148774):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.1 changes the stored models to open strings with known constants before SDK 0.1 on PyPI. From then on, a release that adds a value can be rolled back without a database restore, because older readers keep the value and treat it as "other".
