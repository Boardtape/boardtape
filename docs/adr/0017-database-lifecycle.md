# ADR-0017: Database lifecycle: migration at startup, resets, file modes, time zones and errors

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) CLI-2, CLI-3, SEC-9, OPS-5, and open question 5.
- **Deadline:** before schema 0001. After that, a change needs a migration, and stored rows already use the old form.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract; Before schema 0001", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

Schema 0001 is the first migration real users keep. These five items change how the database is created, upgraded and read, so they are settled before it.

## Problem, options and recommendation

- **Auto-migration.** Decide whether `serve` migrates at startup, or refuses to start until `boardtape migrate` has run. Recommendation: migrate at startup for SQLite, refuse for PostgreSQL with several replicas. *Deadline:* before schema 0001.
- **`migrate --down base`.** It drops every table. Options: require a confirmation flag; remove it from the user CLI and keep it for tests. Recommendation: remove it from the user CLI. *Deadline:* before schema 0001.
- **SQLite file permissions.** Schema 0001 stores password hashes and secrets. Recommendation: create the database files with umask 077. *Deadline:* before schema 0001.
- **Time zones on SQLite.** SQLite drops the time zone of a stored datetime, so an aware value reads back naive. Recommendation: a UTC `TypeDecorator` that stores UTC and returns aware datetimes.
- **A core exception base.** The `jobs` table stores `error{code, message, hint, retryable}`, but only `PluginError` carries a code. Recommendation: one core exception base with `code` and `retryable`, which `PluginError` and core errors share.

## Decision

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before schema 0001.
