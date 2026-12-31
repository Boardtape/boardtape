<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0033: Boardtape's text is in American English

- **Status:** accepted (2026-12-31). Approver: the product owner ([escalation rule](../process.md#escalation)): it changes what users can observe, the spelling of the text they read, and it reverses a decision the product owner made.
- **Deciders:** the Boardtape maintainers.
- **Serves:** no requirement of [PRD-0001](../prd/0001-phase1-v0.1.md) names a spelling. This decision governs the text of the UI that HA-7 and the UI requirements describe, the messages of the server and the command line, and the documents of every Boardtape repository. Decided in [#631](https://github.com/Boardtape/boardtape/issues/631).
- **Supersedes:** in part, [ADR-0026](0026-following-home-assistant-design.md): "Decision 2, UI text: as recommended. British spelling everywhere." in its acceptance, and the clause "and the UI's text keeps British spelling" in point 6 of its Decision section. The rest of ADR-0026 stands.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

On 2026-12-19 the product owner decided, in [#193](https://github.com/Boardtape/boardtape/issues/193#issuecomment-7870881821), that the UI's text keeps British spelling everywhere, and ADR-0026 records it. The same rule is written in `AGENTS.md`, `PRODUCT.md` and `DESIGN.md`, and in the documentation site's own writing rules, so every contributor and agent has written British English.

On 2026-12-31 the product owner asked for American English everywhere. The same day they asked for a redesign of the UI, which will rewrite most of its words, so the spelling had to be settled before the wording.

What was found when #631 was written:

- **The text.** A rough count from a list of common British spellings, with some false matches: about 150 lines of UI source and as many of its tests, about 350 lines in the server, the SDK and the bookmarklet (messages, comments and names), about 290 in this repository's documents, about 280 in `Boardtape/home-assistant-app`, and about 80 on the documentation site.
- **Dates and numbers.** The UI already shows dates and times in the browser's own locale and zone (UI-7). Counts are grouped with a fixed locale whose grouping is the same in American English. Neither changes.
- **Names that programs read.** A few carry British spelling: the job states `cancelled` and `cancelling`, the columns `cancelled_with_id` and `case_normalised`, the setting `normalise_case`, and the error code `ingest_recognise`. Changing them changes the API, the database, and what plugins and scripts see.

## Options

1. **American English everywhere that people read** (chosen): the UI's text, error messages, the command line's output, the documents of every repository, the Home Assistant app's page and store text, and the documentation site.
2. **American English for the UI and the user documentation only.** Developer documents keep what they have, and new ones are written in American English. Less to convert, and two spellings side by side for good.
3. **Keep British spelling,** as ADR-0026 decided. No work, and not what the product owner wants.

## Decision

Accepted on 2026-12-31 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #631](https://github.com/Boardtape/boardtape/issues/631#issuecomment-8256464141):

> Decision (2026-12-31): accepted, option 1. Boardtape uses American English everywhere people read it: the UI's text, error messages, the command line's output, the documents of every Boardtape repository, the Home Assistant app's page and store text, and the docs site.
>
> 1. What is not rewritten: as proposed. Accepted ADRs, the PRD's revision history and released sections of the changelog stay as written.
> 2. Names that programs read: as proposed. They stay; only text that people read changes.
> 3. The order of the work: as proposed. The rule first, then the UI's text with the redesign's wording, and one sweep of the documents for each repository.
>
> This supersedes decision 2 of ADR-0026 and the spelling clause of its consequence 6.

The comment's "consequence 6" is point 6 of ADR-0026's Decision section, which is where the clause stands; #631 misnamed it.

1. **What is in American English.** Everything a person reads: the UI's text, error messages, the command line's output, comments in the code, the documents of every Boardtape repository, the Home Assistant app's page and store text, and the documentation site.
2. **What is not rewritten.** Accepted ADRs, the revision history of a PRD, and released sections of `CHANGELOG.md` stay as they were written.
3. **Names that programs read stay as they are:** states, columns, settings, error codes, routes and fields, whatever their spelling. A message that explains a name is text, and follows point 1.
4. **The order.** The rule changes first, with this ADR. The UI's text is converted with the wording work of the redesign. The documents are converted in one sweep for each repository.

## Consequences

- **The written rule changes with this ADR** in `AGENTS.md`, `PRODUCT.md` and `DESIGN.md`. The documentation site's rule is in its own repository and changes there.
- **Until the sweeps are done, the two spellings stand side by side.** New text is American from now on; a pull request does not have to convert the text around the lines it touches.
- **Text and names can differ.** The UI may say "Canceled" of a job whose state is `cancelled`. Documentation quotes a name as the program has it.
- **Tests and golden files that hold messages change with the messages.** Error codes do not change, so API clients and plugins that read codes are unaffected; one that matches message text is not, as with any change of wording.
- **The conversion is work of its own,** not part of this decision's pull request: the UI's text and its tests; the server's and the command line's messages; this repository's documents; `Boardtape/home-assistant-app`; and the documentation site.
- **boardtape.org is not covered.** It is maintained separately.
- **Worth revisiting** if the UI is ever translated: American English would then be the source language, and the rule would need to say how other locales are written.
