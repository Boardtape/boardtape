# ADR-0018: First-run setup and write routes

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SETUP-1 to SETUP-5, SEC-3, SEC-4, and decision PD-3.
- **Deadline:** before schema 0001. After that, a change needs a migration, and stored rows already use the old form.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

Phase 1 adds the first account and the first routes that change data. Both need rules before any of them is written.

## Problem, options and recommendation

- **First-run setup wizard.** Until an admin exists, anyone who reaches the instance can create one. The always-on `Host` check stops DNS rebinding, but it accepts any IP address, so anyone on the network can still get there. Recommendation: without `server.base_url`, serve the wizard to loopback hosts only, and require a one-time setup token printed to the log. *Deadline:* before schema 0001.
- **Write routes.** Phase 0 has no route that changes anything, but the cross-site request guard (`Origin`/`Sec-Fetch-Site`, and no `text/plain` or form-encoded bodies) and the 1 MiB body limit already apply to every unsafe method. Every Phase 1 route that writes must keep both, and add authentication and an `authorize()` call (ADR-0003). A route that needs a bigger body, such as an upload, gets its own explicit limit rather than lifting the global one. *Deadline:* before schema 0001.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #32](https://github.com/Boardtape/boardtape/issues/32#issuecomment-7783434307):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

Work package 2.3 builds the setup token and the host rule (SETUP-1 to SETUP-5). Every write route in Phase 1 keeps the cross-site request guard and the global 1 MiB limit, and adds authentication and `authorize()` (SEC-3, SEC-4); a route that needs a bigger body states its own limit. Inside Home Assistant there is no wizard: a Home Assistant administrator is Boardtape's administrator (HA-8), as the Home Assistant ADR (plan item 0.9) will specify.
