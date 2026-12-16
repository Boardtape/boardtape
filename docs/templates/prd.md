# PRD-NNNN: Short title

- **Status:** draft, revision 1 (YYYY-MM-DD). Approver: the product owner.
- **Author:**
- **Brief:** link to the accepted brief.
- **Roadmap:** the phase or release this belongs to.

See [How Boardtape plans work](../process.md#2-definition). A PRD says what the product must do and how we will know. It does not say how it is built: see [What belongs where](../process.md#what-belongs-where).

## 1. Summary

Three or four sentences: who can do what once this ships, and why it matters.

## 2. Who it is for

| User | Situation | What they need |
|---|---|---|

## 3. Goals, non-goals and success

### Goals

Numbered outcomes, in the user's terms.

### Non-goals

What a reader might assume is included and is not.

### Success criteria

A short list of end-to-end results that, together, mean this PRD is met.

## 4. Scope

What is in, what is out and where the out items went. State the priority scheme: **Must** (does not ship without it), **Should** (expected; may slip with the product owner's agreement), **Could** (only if cheap).

## 5. Baseline

What exists today, so that no requirement is mistaken for present behaviour.

## 6. Dependencies and decisions

Accepted ADRs that constrain this PRD; open decisions it assumes an answer to; product decisions it makes itself, each with its reason.

## 7. Concepts

The words the product uses, each with one meaning.

## 8. Requirements

Group by area. One line per requirement:

- **AREA-1 (Must).** A result a user, an operator or an API client could observe. Cite an ADR where an earlier decision binds it.

Rules: one result per requirement; IDs are never reused or renumbered; no mechanism.

## 9. Cross-cutting requirements

Security and privacy, accessibility, performance, reliability, operations, documentation. Same format.

## 10. Acceptance and release

How each kind of requirement is verified, the checks that must be done by hand, and the exit criteria for the release.

## 11. Risks

| Risk | Effect | Mitigation |
|---|---|---|

## 12. Open questions

Each with who can answer it and what it blocks.

## Revision history

| Revision | Date | Change |
|---|---|---|
