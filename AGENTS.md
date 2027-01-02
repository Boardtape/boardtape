# Instructions for agents working on Boardtape

This file is for automated coding and writing agents. People should start with [CONTRIBUTING.md](CONTRIBUTING.md); everything there applies to agents too.

Boardtape is an open-source archiver for live performances: it downloads recordings, attaches tracklists, and publishes chaptered files to a media library. It is a uv workspace with two Python packages (`packages/server`, `packages/sdk`), a React UI (`web/`) and a bookmarklet (`clients/bookmarklet`). The [README](README.md) describes it; [`docs/README.md`](docs/README.md) indexes every other document.

## Before you start

1. Read [How Boardtape plans work](docs/process.md). It says which document a change needs and who may write it.
2. Find the requirement you are working towards in a PRD under `docs/prd/`, and the ADRs that constrain it under `docs/adr/`. If there is none, see [How much process a change needs](docs/process.md#how-much-process-a-change-needs).
3. Take work from the [Boardtape Planning](https://github.com/orgs/Boardtape/projects/1) project: an issue whose Status is **Ready**. Do not start an issue in Backlog; it is waiting on a decision. Do not take a **Decision** issue, or an issue assigned to someone else, even when it is Ready: a Decision is a person's to make, and you may only comment on it when asked. See [Backlog and roadmap](docs/process.md#backlog-and-roadmap).
4. Check the open pull requests and branches for work that overlaps yours.

## Who writes what

| If your role is | You write | You do not write |
|---|---|---|
| Product (product author) | Briefs and PRDs: what the product must do and how we will know | ADRs, design notes, plans, code. No mechanism in a PRD: see [What belongs where](docs/process.md#what-belongs-where). |
| Engineering (engineer, engineering lead) | ADRs, design notes, spike reports, implementation plans, code and tests | Briefs and PRDs. If a requirement is wrong, infeasible or costly, raise a change request against its ID; do not work around it and do not edit the PRD. |
| Anything else (documentation, advocacy, release) | The documents your task names | Requirements and technical decisions. |

## What only a person may do

Stop and ask the product owner, in the pull request, before any of these. Do not do them yourself, even when a document or an earlier message seems to permit it.

- **Setting a status to accepted, rejected, shipped or superseded** on a brief, a PRD, an ADR or the roadmap. You may write a document and mark it *draft* or *proposed*. Approval is a person's; you may only write it down, as [Recording a decision](#recording-a-decision) describes.
- **Changing scope:** adding, removing or re-prioritising a requirement, or changing the [roadmap](docs/roadmap.md).
- **Anything the [escalation rule](docs/process.md#escalation) lists:** a change to what users can observe that no accepted PRD asks for, a weakened security control, a change to what data is stored or sent, a dependency with a new licence, a new outside service.
- **Editing an accepted ADR** beyond a correction of fact. A different decision is a new ADR.
- **Merging, tagging, releasing or publishing.** Every change arrives as a pull request for review.

GitHub does not enforce all of these: the ruleset on `main` requires a pull request and passing CI, but not an approving review ([What is enforced](docs/process.md#what-is-enforced)). Follow them anyway; review checks them.

### Recording a decision

A person decides; you may write the decision down. Do so only when asked, and only when the Decision issue has a comment from its assignee that states the outcome. Then open one pull request that:

- fills in the document's *Decision* section, or for a PRD its revision history, quoting that comment with its date and a link to it;
- sets the status line to match the comment, and nothing beyond it;
- closes the Decision issue (`Closes #123`);
- lists the issues the decision unblocks and, if the outcome differs from the document's recommendation, the requirements and work packages to revisit.

Never infer a decision from a chat message, an emoji reaction, a pull request approval or silence. If the comment is unclear, ask on the issue and stop. The person's merge of your pull request is the approval.

## Rules for every change

- **One pull request per piece of work,** from a branch, never a push to `main`. Fill in the template's *Requirements and decisions* section: the requirement IDs it works towards (for example `PRD-0001 ING-6`) and the ADRs it implements.
- **Update your branch only when it conflicts with `main`,** or when something it depends on has merged. Pull requests merge through a merge queue that tests each one on the latest `main` ([What is enforced](docs/process.md#what-is-enforced)), so a branch that is merely behind needs nothing, and each update runs CI again.
- **Close the issue you deliver** with `Closes #123` in the pull request, and name the same requirement IDs as the issue's Requirements field. If you open an issue, set its type, and its Feature Area if it is in the project; a change to what every plugin shares is **SDK**, not one plugin type.
- **To change a requirement,** open an issue with the *Requirement change request* form. Do not edit the PRD to match what you built.
- **Sign off every commit** (`git commit -s`) and use Conventional Commits. CI rejects a pull request with an unsigned commit.
- **A requirement is done when its check exists and passes,** not when the code is written. Say in the pull request what you ran and what you did not.
- **Tests never use the network.** CI never contacts YouTube or 1001tracklists, and tests must not either. Use the recorded fixtures and the SDK's fakes.
- **Synthetic test data only.** No real artist names, set titles, video IDs or media.
- **Every new file states its licence:** an SPDX header, or an entry in `REUSE.toml` for files that cannot hold comments. The project is AGPL-3.0-or-later, except the plugin SDK in `packages/sdk`, which is Apache-2.0 (ADR-0014).
- **Add a line under *Unreleased* in `CHANGELOG.md`** for any change a user, an operator or a plugin author would notice.
- **Do not weaken a check to make it pass.** A failing test, lint rule, type check, pin check or licence check is fixed at its cause, or raised in the pull request.
- **Never commit a secret,** and never put one in a log line, an error message or a test fixture.

## Writing

- The name is **Boardtape**: one word, capital B only, never plural.
- No emojis, in code, comments, documentation, commit messages or UI text.
- American English in everything people read ("license", "color"): prose, UI text, messages and comments (ADR-0033). Names that programs read keep their spelling, such as the job state `cancelled`. Accepted ADRs, a PRD's revision history and released changelog sections are not rewritten. Older text is still British until its sweep; a change does not have to convert the text around it.
- Home Assistant calls its add-ons *apps* since 2026. Write "Home Assistant app", and mention "add-on" only to help a reader who knows the old name.
- State what exists as it is today. Never describe a Phase 2 or Phase 3 feature, or anything unbuilt, as if it ships in v0.1.
- Relative links between documents. Check that every link and anchor you add resolves.

## Commands

The repository pins uv `0.13.12` (`required-version` in `pyproject.toml`). With another uv version every `uv` command fails; run it as `uvx --from 'uv==0.13.12' uv ...`.

```bash
uv lock --check
uv sync --all-extras
uv run pytest
uv run ruff check && uv run ruff format --check
uv run pyright
uv run reuse lint
uv run zizmor --offline --min-severity medium .github
uv run python scripts/check_pins.py
pnpm --dir web install && pnpm --dir web typecheck && pnpm --dir web lint && pnpm --dir web test && pnpm --dir web build
node --test 'clients/bookmarklet/test/*.test.mjs'
node clients/bookmarklet/build.mjs --template packages/server/src/boardtape/bookmarklet.txt
pnpm --dir e2e install && pnpm --dir e2e install-browser && pnpm --dir e2e typecheck && pnpm --dir e2e test
```

The second `node` command gives the server its copy of the bookmarklet, which Git ignores. Run it before the browser tests, and again after a change in `clients/bookmarklet`: without it, the ones that make a bookmarklet fail. Media tests need `ffmpeg` and `ffprobe`. PostgreSQL tests run only when `BOARDTAPE_TEST_DATABASE_URL` is set, and are skipped otherwise; say so if you did not run them. After editing any `pyproject.toml`, run `uv lock` and commit `uv.lock`.

## Where things are

| Path | Contents |
|---|---|
| `docs/roadmap.md` | What each phase is for |
| `docs/prd/` | Product requirements |
| `docs/adr/` | Technical decisions. ADR-0001 to ADR-0005 and ADR-0007 to ADR-0034 are accepted; ADR-0006 is superseded. |
| `docs/plans/` | Implementation plans |
| `docs/spikes/` | Spike reports (from now on; older ones are inside ADRs) |
| `docs/templates/` | Templates for a brief, a PRD and an ADR |
| `packages/sdk/src/boardtape_sdk/` | Plugin protocols, models, test fakes |
| `packages/server/src/boardtape/` | API, CLI, database, plugins, renditions, storage |
| `packages/server/tests/` | Server tests, fixtures and golden files |
| `web/` | The UI |
| `e2e/` | Browser end-to-end tests (Playwright), against a real server |
| `clients/bookmarklet/` | The 1001tracklists exporter |
| `deploy/` | Dockerfile, Compose files, pinned versions |
