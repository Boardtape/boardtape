---
name: record-decision
description: Write a decision the product owner has already made on a Decision issue into its ADR, PRD or other document, in one pull request that closes the issue. Use when asked to "record the decision on #N". Never use it to make or infer a decision.
---

# Record a decision

Follow [Recording a decision](../../../docs/process.md#recording-a-decision) in `docs/process.md`. This skill is the procedure; that page is the rule.

1. **Read the issue:** `gh issue view N --comments`. Check that its type is Decision and find the comment from its assignee that states the outcome: accepted as recommended, accepted with stated changes, or rejected with a reason.
2. **Stop if there is no such comment,** or if it is unclear. Ask on the issue what was decided, and record nothing. A chat message, a reaction, a pull request approval or silence is not a decision.
3. **Branch from the latest `main`:** `docs/record-<document>-decision`, for example `docs/record-adr-0017-decision`.
4. **Edit the document the issue links:**
   - an ADR: fill in its *Decision* section with the outcome, the date of the comment, the decider, and a link to the comment, quoting its words; set the status line to `accepted (YYYY-MM-DD)` or `rejected (YYYY-MM-DD)`, as the comment says, and nothing beyond it;
   - a PRD: add a row to its revision history and set its status line the same way;
   - a change request: make only the change the comment accepted, as a new PRD revision.
5. **Work out the consequences,** and list them in the pull request:
   - the open issues that waited on this decision and can now move from Backlog to Ready (`gh issue list --search "ADR-NNNN"`, and the plan);
   - if the outcome differs from the document's recommendation, the requirements to revisit (PRD-0001 section 6.1 lists them for ADR-0007 to ADR-0022) and the work packages affected. Raise a change request for each requirement; do not edit the PRD to match.
6. **Open the pull request** with `Closes #N`, the quoted decision, and the consequences. Use the pull request template.
7. **Do not move issues, merge or change any other status.** The decider's merge is the approval; after it, the issues listed in step 5 move to Ready.
