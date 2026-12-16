# ADR-0011: The job context

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) ACT-3, CFG-6, PERF-2.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Job context", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The context a plugin receives during a job has several ways to cancel, an awaited progress call, warnings without messages, and secrets reachable from two places.

## Problem, options and recommendation

- **Cancellation.**
  - *Problem:* there are several paths: task cancellation, `JobContext.cancelled` plus `raise_if_cancelled()`, and the SDK's own `Cancelled` exception.
  - *Recommendation:* task cancellation only (`asyncio.CancelledError`), plus a read-only `cancelled` flag for code that must clean up between steps.
- **Progress.**
  - *Problem:* `progress()` is async, so every update is an await on the core, and a chatty plugin slows itself down.
  - *Recommendation:* a sync, non-blocking `progress(fraction, *, stage, message, done, total)`. The core coalesces updates and writes them at its own pace.
- **Warnings.**
  - *Problem:* `emit_warning(code, hint)` has no human-readable message.
  - *Recommendation:* `emit_warning(code, message, *, hint=None)`.
- **Search outside jobs.**
  - *Problem:* `SetlistSearcher.search` takes a `JobContext`, but a search is interactive, not a job.
  - *Recommendation:* `search(query)`, using the instance's `PluginContext`.
- **Rate limits.**
  - *Problem:* `rate_limit` is a `ClassVar`, so every instance of a source shares one policy, and "request" isn't defined.
  - *Recommendation:* a per-instance `rate_limit`, which config can tune. Define a request as one call to the remote service (one HTTP request, or one yt-dlp run).
- **Secrets.**
  - *Problem:* secrets are reachable from both `PluginContext` and `JobContext`, and plugins can't declare which they need.
  - *Recommendation:* one home (`PluginContext.secrets`). Plugins declare secrets as `SecretStr` fields of their `config_model`, so the UI can render and redact them.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #25](https://github.com/Boardtape/boardtape/issues/25#issuecomment-7783214584):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.1 makes the context changes before SDK 0.1 on PyPI: cancellation through `asyncio.CancelledError` plus a read-only flag, a sync `progress`, `emit_warning` with a message, `search(query)`, a per-instance rate limit, and secrets only in `PluginContext.secrets`. Work package 3.2 coalesces progress in the worker (PERF-2).
