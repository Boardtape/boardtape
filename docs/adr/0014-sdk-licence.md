# ADR-0014: The SDK licence

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md), open question 2.
- **Deadline:** before the first outside contribution to `packages/sdk`. Relicensing later needs the consent of every DCO contributor to the SDK.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("SDK public surface", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The SDK is AGPL-3.0-or-later, like the server. The licence of the SDK decides what licences third-party plugins can use.

## Problem, options and recommendation

- **The SDK licence.** It's AGPL-3.0-or-later today. Options: keep AGPL; LGPL-3.0-or-later for the SDK only. Relicensing later needs the consent of every DCO contributor to the SDK, so decide **before the first outside contribution** to `packages/sdk`.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before the first outside contribution to `packages/sdk`.
