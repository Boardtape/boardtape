# ADR-0013: The SDK public surface

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly; it defines what plugin authors may rely on.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("SDK public surface", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

Every module of `boardtape_sdk` is public by default, errors carry free-form codes, and capabilities are free strings.

## Problem, options and recommendation

- **Re-exports.** `boardtape_sdk` exports only `__version__`, so plugin authors import from its modules, and every module is public by default. Recommendation: a curated set of top-level re-exports in `boardtape_sdk`, and everything else private.
- **Errors.** Apart from `PluginConfigError`, every error is a `PluginError` with a free code string. Recommendation: subclasses with fixed codes (for example storage conflict, not found, rate limited), still carrying `code` and `retryable`.
- **Capabilities.** `capabilities` is a set of free strings. Recommendation: a documented vocabulary per group, as constants.
- **CUE timecode.** CUE frame maths lives in `boardtape_sdk.timecode`, but only the server renders CUE. Recommendation: move it to the server.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
