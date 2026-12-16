# ADR-0022: Review of the weekly yt-dlp rebuild

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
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

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before Phase 1 publishes files.
