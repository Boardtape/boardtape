# ADR-0015: Where third-party plugins are installed

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) CFG-4.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The image runs with a read-only root filesystem, so an operator has nowhere to install a plugin.

## Problem, options and recommendation

- **Plugin install directory.** The image's root filesystem is read-only, so there's nowhere to install a third-party plugin. Recommendation: a directory such as `/data/plugins`, put on `sys.path` at startup. *Deadline:* before SDK 0.1 on PyPI.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before SDK 0.1 on PyPI.
