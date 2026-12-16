# ADR-0021: Performance of renditions, sweeps, streams and connections

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) ACT-4, PERF-1, PERF-3.
- **Deadline:** before Phase 1 publishes files. After that, users' libraries and media servers already hold the old file names, tags and sidecars.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Performance", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

A review found four places where the Phase 0 code does more I/O, or blocks more, than it needs to.

## Problem, options and recommendation

- **Rendition I/O.** A file is read and written several times: remux, tag, copy into staging, hash. Recommendation: remux straight into the library staging file, and hash while copying.
- **`sweep_stale_tmp`.** It walks the whole library, including NAS snapshot directories (`@eaDir`, `#snapshot`). Recommendation: skip those, and sweep only the directories Boardtape wrote to.
- **SSE and the pool.** An SSE stream that holds a database connection starves the pool. Recommendation: keep the in-process fan-out, so streams never hold a connection.
- **WAL pragma retry.** The connect-time retry calls `time.sleep` on the event loop. It only happens in the first-open race, but it blocks every task meanwhile. Recommendation: make the retry async, or open the first connection before the loop starts.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #35](https://github.com/Boardtape/boardtape/issues/35#issuecomment-7783445093):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Before Phase 1 publishes files: work package 4.5 remuxes straight into the library staging file and hashes while copying; 4.6 sweeps only the directories Boardtape wrote to and skips NAS snapshot directories; 3.3 keeps the in-process fan-out, so no stream holds a database connection (ACT-4, PERF-1); and the WAL pragma retry no longer blocks the event loop.
