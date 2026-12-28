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

### Recording a decision

Every approval in this page, of a brief, a PRD, an ADR or a change request, is tracked by a Decision issue assigned to the person who decides ([Backlog and roadmap](#backlog-and-roadmap)).

1. **The decider writes the outcome as a comment on the Decision issue:** accepted as recommended, accepted with stated changes, or rejected with the reason. That comment is the record of who decided what, and when. A decision given in a chat with an agent counts only once it is posted there.
2. **Anyone may then write it into the document,** an agent included, in one pull request. It quotes the comment with its date and link, sets the status line to match, closes the Decision issue, and lists what the decision unblocks or forces to be revisited.
3. **The decider merges that pull request.** The merge is the approval; the issue closes and the project marks it Done.
4. **The decision is carried into the work.** Issues that waited on it move from Backlog to Ready. An outcome other than the recommendation leads to a change request against the requirements it affects, then a plan update. An accepted ADR is never edited afterwards; a different decision is a new ADR.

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

## Backlog and roadmap

The documents above say what and why. The [Boardtape Planning](https://github.com/orgs/Boardtape/projects/1) project on GitHub says when, who and how far along. The two link by ID and never copy each other: an issue links the document it delivers and lists requirement IDs, but does not restate requirements, and a document never holds dates, assignees or progress.

The project is private while it is being set up, and will be public before it is filled.

### Where each document appears

| Document | In the project |
|---|---|
| [Roadmap](roadmap.md) | The project's Roadmap view. The document keeps the phases and the reasons; the view keeps the dates. |
| Brief | A **Spike** issue while the problem is being explored, or a task under the PRD's Epic once it is being written. |
| PRD | One **Epic** per PRD, titled with its ID, such as "PRD-0001: v0.1", linking the PRD. GitHub allows 100 sub-issues per issue, so a large PRD gets another Epic under the first: PRD-0001's work packages for M7 and M8 go under [#322](https://github.com/Boardtape/boardtape/issues/322), the earlier ones under [#11](https://github.com/Boardtape/boardtape/issues/11). |
| Implementation plan | One issue per work package, titled with its number, such as "0.8 Spike: serving inside Home Assistant", as a sub-issue of the PRD's Epic and in the plan's milestone. |
| ADR | One **Decision** issue per proposed ADR, linking it. Its Target Delivery is the ADR's deadline. It closes when the pull request that records the ADR as accepted or rejected merges, which only a person may do. |
| Spike report | A **Spike** issue, which closes when the report is merged into `docs/spikes/`. |
| Change request | A **Decision** issue from the *Requirement change request* form. The product owner decides; an accepted change becomes a new revision of the PRD. |

### Where ideas start

Ideas and questions start in [GitHub Discussions](https://github.com/Boardtape/boardtape/discussions), not in the backlog, so that the backlog holds only work someone has agreed to consider. When the product owner decides an idea is worth pursuing, they open an issue that links the Discussion: a **Spike** if there is an unknown to answer first, otherwise an **Epic** whose first task is a brief. The brief cites the Discussion as evidence.

Bugs and concrete requests for an existing feature go straight to an issue through the issue forms.

### Issue types

Issue types are set for the whole organisation, so they mean the same in every Boardtape repository. The issue forms set them.

| Type | Use for |
|---|---|
| **Epic** | A parent for a large piece of work, such as a PRD. Its sub-issues are the work. |
| **Feature** | New or changed behaviour that needs code. |
| **Task** | Other work that needs a change: a refactor, a dependency update, a fix to CI or documentation. |
| **Bug** | Something that does not work as documented. |
| **Spike** | An experiment or research that answers a question, with no product change. |
| **Decision** | A choice a person must make: an ADR to accept or reject, or a requirement change request. |

### Fields

| Field | Values | Rule |
|---|---|---|
| **Status** | Backlog, Ready, In Progress, In Review, Done, Deferred | **Ready** means the issue is understood, its documents are accepted, and anyone, person or agent, may take it. **In Review** means a pull request is open. |
| **Priority** | Urgent, High, Medium, Low | How soon we do it. It is not the same as a requirement's Must, Should or Could, which says whether the release needs it. |
| **Severity** | Critical, Major, Minor, Trivial | Bugs only: how bad the failure is. |
| **Effort** | XS to XL | A rough size, to help plan a milestone. |
| **Start Date**, **Target Delivery** | Dates | Set only when someone is committed to them. The Roadmap view places items by them. |
| **Feature Area** | Core, SDK, UI, Plugins: Source, Plugins: Setlist, Plugins: Storage, Plugins: Player, Home Assistant | Where the work lands. **Core** covers the server, the API, the CLI and the bookmarklet. A change to what every plugin shares, such as a plugin protocol or the contract suites, is **SDK**, not one plugin type. **Home Assistant** is the Home Assistant app and its packaging. |
| **Requirements** | Text: requirement IDs, comma-separated, such as `ING-6, SEC-1` | Filled on work-package and change-request issues only. The project can then be filtered by a requirement. |
| **Milestone** | GitHub's own milestones, named after the plan, such as "M4: First vertical slice (0.1.0a2)" | One per milestone of the current implementation plan, with the release it ends in. A repository that has work in a milestone gets a milestone of the same title. |

### Rules

- **An issue is Ready** only when the documents it depends on are accepted. A work package whose ADR is still proposed stays in Backlog.
- **A Decision issue is assigned to the person who decides it,** and agents never take one. An agent may draft the ADR or the PRD revision it asks for only under a separate issue that says so.
- **A pull request closes its issue** (`Closes #123`) and names the same requirement IDs as the issue.
- **A plan change is a project change.** When a merged pull request adds, moves or drops a work package, whoever wrote it creates, moves or closes the matching issue.

## What is enforced

GitHub enforces some of this page and not the rest. The `protect-main` ruleset on this repository applies to `main`:

| Enforced on `main` | Not enforced |
|---|---|
| Every change arrives through a pull request, merged by squash through the merge queue, with linear history. | An approving review: the ruleset requires none. |
| All seventeen required CI checks pass on the pull request's latest commit, and again in the merge queue, on the pull request merged onto the latest `main`. Stale reviews are dismissed by a new push. | A Code Owner review: CODEOWNERS is in place but the ruleset does not require it. |
| `main` cannot be deleted or force-pushed, and no one bypasses the ruleset. | Who may set a document's status to accepted. That is a rule for authors and reviewers ([`AGENTS.md`](../AGENTS.md)), checked in review. |

**The merge queue.** A pull request does not have to be up to date with `main` to merge. Whoever merges it adds it to the queue, and the queue runs the required checks on it merged onto the latest `main`, together with any pull request ahead of it, before it merges. A pull request that has no conflicts with `main` therefore never needs updating: update a branch only when it conflicts, or when something it depends on has merged. Conflicts that git does not see, such as two Alembic heads, fail the queue's checks, and the pull request leaves the queue for its author to fix.

**Prose-only changes.** A pull request that changes only prose (`docs/`, the issue forms in `.github/ISSUE_TEMPLATE/`, and the top-level `AGENTS.md`, `CHANGELOG.md`, `CLAUDE.md`, `CODE_OF_CONDUCT.md`, `CONTRIBUTING.md`, `PRODUCT.md`, `README.md` and `SECURITY.md`) runs only the `lint` and `clients` jobs, on the pull request and in the queue. The other required checks report as skipped, which satisfies them. If `docs/webhook-player.md` changes too, the server tests (`test`) also run, because they check its examples; the browser tests and the rest are still skipped. Other Markdown that a test, a build or a lint step reads, such as `DESIGN.md`, counts as code. [`.github/scripts/code-changed.sh`](../.github/scripts/code-changed.sh) holds the list, and anything it is unsure of counts as code. After a merge, CI on `main` runs only the jobs that refresh the caches pull requests read, because the queue has already tested that exact commit.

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
