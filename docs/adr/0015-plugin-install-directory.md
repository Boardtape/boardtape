# ADR-0015: Where third-party plugins are installed

- **Status:** accepted (2026-12-16). Approver: the engineering lead.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) CFG-4.
- **Deadline:** before SDK 0.1 on PyPI. After that, third-party plugins depend on the interface.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The image runs with a read-only root filesystem, so an operator has nowhere to install a plugin.

## Problem, options and recommendation

- **Plugin install directory.** The image's root filesystem is read-only, so there's nowhere to install a third-party plugin. Recommendation: a directory such as `/data/plugins`, put on `sys.path` at startup. *Deadline:* before SDK 0.1 on PyPI.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #29](https://github.com/Boardtape/boardtape/issues/29#issuecomment-7783394162):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Plan work package 1.6 puts `/data/plugins` on `sys.path` at startup, before plugin discovery, so an operator installs a third-party plugin there (CFG-4). The directory survives image updates, and inside Home Assistant it is part of the app's data and its backups (HA-4).
