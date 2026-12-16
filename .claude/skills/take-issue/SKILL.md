---
name: take-issue
description: Pick up a Ready issue from the Boardtape Planning project, do the work on a branch, and open a pull request that closes it. Use when asked to work on an issue, or to "take the next Ready issue".
---

# Take an issue

Follow [`AGENTS.md`](../../../AGENTS.md) and [Backlog and roadmap](../../../docs/process.md#backlog-and-roadmap). This skill is the procedure.

1. **Choose the issue.** If you were given a number, use it. Otherwise list the project's items (`gh project item-list 1 --owner Boardtape --format json`) and take the highest-priority issue in the earliest open milestone whose Status is Ready.
2. **Check that you may take it.** Stop and say why if it is a Decision issue, if it is assigned to someone else, if its Status is not Ready, or if an open pull request or branch already covers it (`gh pr list --search "#N"`).
3. **Read what it serves.** Open the plan work package, the requirement IDs in the issue's Requirements field (look each up in the PRD), and the ADRs that constrain it. If a requirement is wrong or cannot be met, raise a change request instead of working around it.
4. **Branch from the latest `main`,** named for the change: `feat/...`, `fix/...`, `docs/...` or `chore/...`.
5. **Do the work,** with its tests. Tests never use the network, and use synthetic data only.
6. **Run the checks** in the *Commands* section of `AGENTS.md` that apply to what you changed, and note any you could not run.
7. **Commit** with `git commit -s` and a Conventional Commits title. Add a `CHANGELOG.md` line if a user, an operator or a plugin author would notice.
8. **Open the pull request** with the template filled in: `Closes #N`, the same requirement IDs as the issue, the ADRs it implements, and what you ran and did not run.
9. **Stop there.** Do not merge, and do not move the issue: the project marks it In Review, then Done when the person merges.
