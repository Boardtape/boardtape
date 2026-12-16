# ADR-0019: Environment variable namespaces

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly; it changes names operators set.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

Two tool overrides bypass the settings system, and the Compose-only variables share the prefix the server reads.

## Problem, options and recommendation

- **Environment variable namespaces.** `BOARDTAPE_FFPROBE` and `BOARDTAPE_FFMPEG` bypass the settings. The Compose interpolation variables (`BOARDTAPE_VERSION`, `BOARDTAPE_PORT` …) share the prefix. Recommendation: move the tool paths into settings; give Compose-only names a prefix the server never reads. *Deadline:* before SDK 0.1 on PyPI.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #33](https://github.com/Boardtape/boardtape/issues/33#issuecomment-7783401170):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.5 moves the ffmpeg and ffprobe paths into settings and gives the Compose-only variables a prefix the server never reads, before SDK 0.1 on PyPI. An operator who set the old names on `0.1.0a1` must rename them; the changelog says so.
