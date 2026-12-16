# How Boardtape plans work

This page describes how an idea becomes shipped work: who writes which document, what each one may contain, and who approves it. It applies to people and to automated agents alike.

The short version: **product documents say what and why; engineering documents say how.** Neither side writes the other's.

## Roles

A role can be held by a person or an agent. One person can hold several.

| Role | Responsible for |
|---|---|
| **Product owner** | The roadmap. Approves briefs and PRDs. Has the final say on scope. |
| **Product author** | Writes briefs and PRDs. |
| **Engineering lead** | Approves ADRs, design notes and implementation plans. Decides how work is split. |
| **Engineer** | Writes ADRs, design notes, spikes and code. |

Today the product owner is the project's founder, who is also the only member of the `@Boardtape/maintainers` team named in [CODEOWNERS](../.github/CODEOWNERS).

## The four stages

| Stage | Document | Answers | Written by | Approved by |
|---|---|---|---|---|
| 1. Discovery | [Brief](templates/brief.md) | What problem, for whom, on what evidence, and what we will not do | Product author | Product owner |
| 2. Definition | [PRD](templates/prd.md) | What the product must do, and how we will know it does | Product author | Product owner |
| 3. Technical decisions | [ADR](templates/adr.md), design note, spike report | How it is built, and why that way | Engineer | Engineering lead, and the product owner where the [escalation rule](#escalation) applies |
| 4. Delivery | Implementation plan | In what order, in which parts of the code, verified how | Engineering lead | Engineering lead |

A stage starts only when the one before it is approved. Work can go back a stage at any time; see [Changing an approved document](#changing-an-approved-document).

### 1. Discovery

A brief is one page. It exists so that a solution is never specified before its problem is agreed.

- **Starts when** someone proposes a feature, a user reports a need, or the roadmap names the next phase.
- **Contains** the problem, who has it, the evidence, the outcome wanted, what is out of scope, and the open questions.
- **Does not contain** screens, commands, requirements or technology.
- **Ends when** the product owner accepts it, rejects it, or parks it. A rejected brief is kept, with the reason.

### 2. Definition

A PRD turns an accepted brief into requirements that can be built and tested.

- **Contains** users, goals, non-goals, success criteria, numbered requirements with priorities, acceptance criteria, risks and open questions.
- **Every requirement** has a stable ID, one priority (Must, Should or Could), and a result that someone using the product could observe.
- **Does not contain** mechanism. See [What belongs where](#what-belongs-where).
- **Ends when** the product owner accepts it. Engineering reviews it first for feasibility and for requirements that cannot be tested.

### 3. Technical decisions

Engineering reads the accepted PRD and decides how to meet it.

- **An ADR** records one significant decision: its context, the options considered, the choice and its consequences. It names the requirement IDs it serves.
- **A design note** describes how one feature is built when that is too large for a pull request description and involves no decision worth an ADR.
- **A spike report** records an experiment: the question, the method, the pass criteria and the outcome. ADRs link to spike reports; they do not contain them.
- **Engineering does not change scope here.** If a requirement turns out to be infeasible, costly or wrong, raise a [change request](#changing-an-approved-document).

### 4. Delivery

An implementation plan orders the work into milestones.

- **Contains** milestones, the work in each, the requirement IDs each piece satisfies, and how to verify it.
- **Belongs to engineering.** Module names, table names and the split into pull requests are engineering's to choose and to change.
- **Is a living document.** Re-plan after each milestone; later milestones are expected to be thinner than near ones.

## What belongs where

The test for a PRD sentence: *could a user, an operator or an API client observe whether it is true, without reading the code?* If so, it is a requirement. If it names how the result is achieved, it is mechanism and belongs to engineering.

| Belongs in a PRD | Belongs in an ADR or design note |
|---|---|
| A session ends after seven days without use. | Sessions are rows in a `sessions` table. |
| A copy of the database alone does not reveal a stored secret. | Secrets are encrypted with a key kept in the data directory. |
| A receiver can verify that a webhook came from this instance and reject a replay. | The signature is an HMAC-SHA256 over the timestamp and the body. |
| Job progress on screen is never more than two seconds old. | Progress events are coalesced and published in process. |
| A file in the library is always complete or absent. | Files are staged beside their destination and renamed into place. |

Three things a PRD may state even though they sound technical:

- **Public interfaces.** A command's name, arguments and exit codes, an API's error shape, a file format users exchange: these are what users touch.
- **Constraints.** Limits the product must respect whatever the design: a licence, a supported platform, a size or time budget, a standard such as WCAG.
- **References to accepted ADRs.** A PRD may say "as ADR-0004 requires" where an earlier decision already binds the behaviour. It cites; it does not restate the mechanism.

## Document rules

### Where documents live

| Document | Path | Name |
|---|---|---|
| Brief | `docs/briefs/` | `NNNN-short-title.md` |
| PRD | `docs/prd/` | `NNNN-short-title.md` |
| ADR | `docs/adr/` | `NNNN-short-title.md` |
| Design note | `docs/design/` | `short-title.md` |
| Spike report | `docs/spikes/` | `YYYY-MM-short-title.md` |
| Implementation plan | `docs/plans/` | `short-title.md` |

Numbers are four digits, assigned in order within each folder, and never reused. Every document is listed in [`docs/README.md`](README.md).

### Status

Every brief, PRD and ADR starts with a status line that gives the state, the date and the approver.

| Status | Meaning |
|---|---|
| **Draft** | Being written. Nothing may be built from it. |
| **Proposed** | Complete and waiting for approval. |
| **Accepted** | Approved. Work may proceed from it. |
| **Shipped** | (PRD) Every Must is released. |
| **Superseded** | Replaced; the status line links to the replacement. |
| **Rejected** or **Parked** | Not proceeding; the status line says why. |

### Requirement IDs

- An ID is a short group prefix and a number, such as `ING-6`. It is unique within its PRD; outside it, write `PRD-0001 ING-6`.
- An ID is never reused or renumbered. A removed requirement keeps its ID with the word *withdrawn* and the revision that withdrew it.
- A requirement states one thing. If its acceptance needs the word "and" between unrelated results, split it.

### Changing an approved document

- **A PRD changes by revision.** Anyone may raise a change request: an issue that names the requirement ID, what was found, and the change proposed. The product owner decides. An accepted change produces a new revision of the PRD, with the change listed in its revision history. Work already built against the old text is then reassessed.
- **An ADR does not change after acceptance,** apart from its status line and corrections of fact. A different decision is a new ADR that supersedes the old one.
- **A plan changes freely,** as long as each piece of work still maps to requirement IDs.

### Escalation

The engineering lead approves technical decisions. The product owner also approves an ADR when it:

- changes what a user, an operator or an API client can observe;
- weakens or removes a security control, or changes what data is stored or sent anywhere;
- adds a dependency with a new licence, or a new service the product contacts;
- makes a Must requirement impossible, or changes the cost of one substantially.

### Traceability

- A pull request names the requirement IDs it works towards, and the ADRs it implements.
- A requirement is done when its acceptance check exists and passes, not when the code is merged.
- A release's notes list any Should that was deferred.

## What is enforced

GitHub enforces some of this page and not the rest. The `protect-main` ruleset on this repository applies to `main`:

| Enforced on `main` | Not enforced |
|---|---|
| Every change arrives through a pull request, merged by squash, with linear history. | An approving review: the ruleset requires none. |
| All thirteen CI checks pass on the latest commit, and stale reviews are dismissed by a new push. | A Code Owner review: CODEOWNERS is in place but the ruleset does not require it. |
| `main` cannot be deleted or force-pushed, and no one bypasses the ruleset. | Who may set a document's status to accepted. That is a rule for authors and reviewers ([`AGENTS.md`](../AGENTS.md)), checked in review. |

Branch protection is set per repository, because organisation-wide rulesets need a GitHub plan the organisation does not have. Each Boardtape repository therefore carries its own ruleset, and a new repository needs one before agents work in it.

**Requiring approval.** Turning on a required review, or a required Code Owner review, makes approval binding. GitHub does not let anyone approve their own pull request, so this works only if agents open pull requests from their own GitHub identity (a bot account or a GitHub App), not the product owner's. If agents use the product owner's account, a required review would block every agent pull request.

## How much process a change needs

Not every change needs every stage.

| Change | Needs |
|---|---|
| A bug fix, a refactor, a dependency update, a documentation fix | A pull request. |
| A small improvement inside an accepted PRD's scope | A pull request that cites the requirement. |
| A significant technical decision with no change in behaviour | An ADR. |
| New user-visible behaviour not covered by an accepted PRD | A brief, then a PRD or a revision of one. |
| A new phase, a new kind of user, or a new product surface | A brief, a PRD, and the ADRs it leads to. |

When in doubt about whether behaviour is "new", ask the product owner; that takes less time than building the wrong thing.

## Existing documents

These predate this page. Where one does not follow it, this section says so.

- **The [roadmap](roadmap.md) moved out of ADR-0001** on 2026-12-15, unchanged. ADR-0001 keeps a pointer.
- **[ADR-0006](adr/0006-open-interface-decisions.md) was split** on 2026-12-15 into ADR-0007 to ADR-0022, each still proposed. ADR-0006 is now the list that links to them. Several of the new ADRs group related items that share a deadline; if one item in a group is decided differently from the rest, give it its own ADR.
- **Spike reports are inside ADR-0001, ADR-0002, ADR-0004 and ADR-0005.** New spikes are written as separate reports. The existing ones stay where they are.
- **[PRD-0001](prd/0001-phase1-v0.1.md) has no brief.** Its problem statement is the prototype described in ADR-0001.
- **ADR-0001 to ADR-0005 do not use the [ADR template](templates/adr.md).** They are not rewritten; new ADRs use it.
