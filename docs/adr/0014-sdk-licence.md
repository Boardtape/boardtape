# ADR-0014: The SDK licence

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md), open question 2.
- **Deadline:** before the first outside contribution to `packages/sdk`. Relicensing later needs the consent of every DCO contributor to the SDK.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("SDK public surface", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The SDK is AGPL-3.0-or-later, like the server. The licence of the SDK decides what licences third-party plugins can use.

## Problem, options and recommendation

- **The SDK licence.** It's AGPL-3.0-or-later today. Options: keep AGPL; LGPL-3.0-or-later for the SDK only. Relicensing later needs the consent of every DCO contributor to the SDK, so decide **before the first outside contribution** to `packages/sdk`.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #28](https://github.com/Boardtape/boardtape/issues/28#issuecomment-7783501108):

> Accepted with a change: the SDK (packages/sdk) moves to Apache-2.0. The server and everything else stay AGPL-3.0-or-later.

This ADR listed options without a recommendation. The decision is a third option: Apache-2.0, for the SDK only.

## Consequences

`packages/sdk` moves to Apache-2.0 before SDK 0.1 on PyPI and before any outside contribution to it; the server, the UI, the bookmarklet and everything else stay AGPL-3.0-or-later. The SDK's own licence then no longer requires a third-party plugin to be AGPL. The maintainer is the only contributor to the SDK so far, so no other consent is needed. Plan work package 1.9 does it: the SDK's licence files and package metadata, `REUSE.toml`, the CI check that today requires the SDK's licence copies to match the root `LICENSE`, and `THIRD_PARTY_LICENSES.md` where it names the SDK.
