# ADR-0013: The SDK public surface

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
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

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #27](https://github.com/Boardtape/boardtape/issues/27#issuecomment-7783388431):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.1 adds the curated top-level exports, the error subclasses with fixed codes and the capability constants, and moves the CUE timecode module to the server, before SDK 0.1 on PyPI. Anything not re-exported from `boardtape_sdk` is private and may change without notice.
