# ADR-0019: Environment variable namespaces

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly; it changes names operators set.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

Two tool overrides bypass the settings system, and the Compose-only variables share the prefix the server reads.

## Problem, options and recommendation

- **Environment variable namespaces.** `BOARDTAPE_FFPROBE` and `BOARDTAPE_FFMPEG` bypass the settings. The Compose interpolation variables (`BOARDTAPE_VERSION`, `BOARDTAPE_PORT` …) share the prefix. Recommendation: move the tool paths into settings; give Compose-only names a prefix the server never reads. *Deadline:* before SDK 0.1 on PyPI.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
