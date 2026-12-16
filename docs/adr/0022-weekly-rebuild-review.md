# ADR-0022: Review of the weekly yt-dlp rebuild

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** none directly.
- **Deadline:** before Phase 1 publishes files. After that, users' libraries and media servers already hold the old file names, tags and sidecars.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Supply chain", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The weekly rebuild publishes an image with a new yt-dlp and no human in the loop.

## Problem, options and recommendation

- **Problem.** By design (ADR-0005), the weekly rebuild ships a new yt-dlp after a three-day cooldown, with no human review.
- **Options:** keep it automatic; require a maintainer's approval of the weekly run.
- **Recommendation:** keep it automatic for now, and revisit if a review gate is wanted.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #36](https://github.com/Boardtape/boardtape/issues/36#issuecomment-7783513417):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

No code changes. The weekly rebuild keeps publishing automatically after its cooldown, as [ADR-0005](0005-ytdlp-lifecycle.md) designed it. A review gate is a new ADR if one is wanted later.
