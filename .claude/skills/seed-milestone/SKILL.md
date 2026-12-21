---
name: seed-milestone
description: Create the issues for one milestone of the implementation plan in the Boardtape Planning project, with type, milestone, priority, status, Feature Area and Requirements set. Use when a milestone is about to start, for example "seed M1".
---

# Seed a milestone

Create a milestone's issues only when the milestone before it is exiting: the plan expects later milestones to be re-planned. Follow [Backlog and roadmap](../../../docs/process.md#backlog-and-roadmap) for what each field means.

1. **Check access:** `gh auth status` must list the `project` scope. If it does not, ask the person to run `gh auth refresh -s project`, and stop.
2. **Read the milestone** in `docs/plans/` on the latest `main`: its work packages, files, requirement IDs and checks, and the coverage table.
3. **Check what exists** so nothing is created twice: the GitHub milestone (`gh api repos/Boardtape/boardtape/milestones`), and any issue whose title starts with a work package number (`gh issue list --state all --search "<number> in:title"`).
4. **Draft the list first and show it to the person** before creating anything. One issue per work package, titled `<number> <short name>`, with:
   - **type:** Feature, Task, Bug or Spike; Decision only for a choice a person makes, assigned to them;
   - **milestone:** the GitHub milestone of the same name;
   - **Requirements:** the IDs the work package serves, comma-separated, with ranges written out (`HA-1, HA-2, HA-3`), so a filter on one ID finds them;
   - **Feature Area,** **Priority** and **Status:** Ready only if every document it depends on is accepted, otherwise Backlog;
   - **body:** what the work is, what "done" means (the plan's check), and a link to the work package. Link documents; do not restate requirements.
5. **Create them** once the person agrees:
   - issues: `gh api repos/Boardtape/boardtape/issues --method POST` with `title`, `body`, `type`, `milestone` and, for a Decision, `assignees`;
   - Priority and Severity are organisation issue fields: `POST repos/Boardtape/boardtape/issues/N/issue-field-values` with each field's ID from `gh api orgs/Boardtape/issue-fields`;
   - make each issue a sub-issue of the PRD's Epic that holds this milestone's work ([Where each document appears](../../../docs/process.md#where-each-document-appears) names it: for M7 and M8, #322): `POST repos/Boardtape/boardtape/issues/<epic>/sub_issues` with the child's numeric `id`;
   - add each to the project (`gh project item-add 1 --owner Boardtape --url <issue URL>`), then set Status, Feature Area and Requirements with `gh project item-edit`, looking up field and option IDs with `gh project field-list 1 --owner Boardtape --format json`. Never hard-code IDs.
6. **Read it back** (`gh project item-list 1 --owner Boardtape --format json`) and report the issue numbers and any field that did not take.
