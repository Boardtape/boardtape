<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: the UX and UI in both modes, and a proposed redesign

- **Date:** 2026-12-31
- **Issue:** [#632](https://github.com/Boardtape/boardtape/issues/632), in [M8](../plans/phase1-implementation-plan.md#m8-hardening-and-release)
- **Informs:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-8, PD-2, PD-11, LIB-1, LIB-2, ING-1, ING-3, ING-8, SET-8, ARC-1, ARC-3, ARC-4, ARC-5, ACT-1, ACT-2, PLY-6, SUB-4, UI-6, UI-7 and manual release checks 2, 5 and 8; [ADR-0004](../adr/0004-bookmarklet-handoff.md), [ADR-0023](../adr/0023-serving-inside-home-assistant.md), [ADR-0025](../adr/0025-design-system.md) and [ADR-0026](../adr/0026-following-home-assistant-design.md)
- **Audited:** `main` at `9d67b0b` (nothing under `web/src` changed between it and `eca7a85`, on which this report is written); `Boardtape/home-assistant-app` at `fa5e7ff`; the Home Assistant app `0.1.0rc4` and a build of `main`, on the [development VM](../development/home-assistant-dev-vm.md) with Music Assistant 2.11.2; the user pages of docs.boardtape.org as published on 2026-12-31
- **Earlier audit:** [Spike: UX audit of the Home Assistant app and the web UI](2026-12-ux-audit.md) (2026-12-25), checked again here
- **Prototypes:** four clickable pages on the branch [`spike/ux-redesign-prototypes`](https://github.com/Boardtape/boardtape/tree/spike/ux-redesign-prototypes), at commit [`549057a`](https://github.com/Boardtape/boardtape/tree/549057a330a326abdb819911ce4a4a878d4fd0a4/prototypes). Not merged; see [Prototypes](#prototypes).
- **Tool:** the Impeccable skill, version 4.13.21

This report changes no product: nothing under `web/src`, `packages/` or `clients/`. It edits no PRD and no accepted ADR. Everything in it is research or a proposal. Two of its candidate change requests were opened at the product owner's request once the draft had been read: [#637](https://github.com/Boardtape/boardtape/issues/637) (A1) and [#638](https://github.com/Boardtape/boardtape/issues/638) (A2). The others are not opened. Merging it accepts nothing; the decisions are listed under [For the product owner to decide](#for-the-product-owner-to-decide-in-order).

## Questions

The issue asks four:

1. In each journey, where does a new user not know what to do, not see how to do it, or not see that it worked?
2. How should the product be organized, and what should the onboarding flow in each mode and each multi-step flow be, step by step?
3. Which requirements, accepted ADRs and product decisions would the proposal change?
4. What must the redesign's first release, `0.1.0`, contain, and what can follow without leaving a gap in a flow?

## Answers

**1. A new user loses the path, the words and the outcome, not the function.** Nothing found is a malfunction of the main path: with every offered value kept, a recording of 1 h 20 min was saved 32 seconds after it was added, and Music Assistant was asked to rescan 16 seconds later. Six reviews produced 143 findings (1 that blocks its task, 41 at which most people stumble or need the documentation, 72 of friction, 29 of polish), and a second read of everything added 22 that overlap them by design. They reduce to [thirteen problems](#the-thirteen-problems). A first-time user cannot avoid the first six:

1. The first run has no path.
2. Connecting what plays the music is the hardest part, and it is unguided.
3. Chapters, the point of the product, are off the path.
4. After you act, nothing tells you the outcome.
5. Statuses say more than is known.
6. The words: several names for one thing, and several things under one name.

The product owner's seven findings of 2026-12-31 are instances of these. Six stand on `main` and one is partly addressed ([table](#the-findings-of-2026-12-31-on-main)). Of the earlier audit's 117 findings, 15 are fixed, 7 partly, 94 stand, and 1 could not be told from the source.

**2. Organize by task, and guide every multi-step task.** Four places, Archive, Add, Activity and Settings, in that order. A guided first run in each mode that ends with a recording in the media server: four steps inside Home Assistant, six standalone. A guided flow for giving a recording its chapters, and one for fixing something that failed. One word for one thing, starting with *recording*, *media server* and *Saved*. [The proposal](#the-proposal) gives each step, each screen's structure, the vocabulary and the design system changes, and the [prototypes](#prototypes) show the four main flows.

**3. Fifteen requirement changes and nine new capabilities.** The largest are HA-8's "no setup wizard" and PD-2's four screens. The [table](#candidate-change-requests) gives each as a candidate change request with what it says today, what is proposed, why, and a rough size. No accepted ADR has to change if ADR-0023's decision 17 is read as being about account setup; that reading is the product owner's.

**4. Thirteen parts in `0.1.0`, six things later.** [The cut](#the-cut-for-010) recommends what a first-time user must not stumble on, in a build order, with sizes. What follows later moves no screen a second time. Every manual release check is run again on the new release candidate; checks 2, 5, 6, 7 and 8 in full.

## The product owner's direction during the spike

Given in the working session on 2026-12-31, at the audit's end and on the draft proposal. These steer the proposal. They are not recorded on Decision issues, and each one that changes a requirement still needs its change request.

1. Inside Home Assistant the first run ends when the first recording is listed in Music Assistant. Music Assistant is a real step that can be skipped, not an optional one. Chapters are the first thing offered afterward, as their own guided flow.
2. The proposal may add a short list of capabilities the requirements do not have, each as a candidate change request with a size.
3. One word for the thing in the archive: **recording**.
4. Prototypes: the two first runs, giving a recording its chapters, and fixing something that failed.
5. No date or size limit for `0.1.0`. The cut follows what a first-time user must not stumble on.
6. The status word is **Saved**, not "Published".
7. Subscriptions move under Archive.
8. Marking the times while you listen is in `0.1.0`.
9. Deleting a library: the person chooses whether its files stay on disk or are moved to the trash.
10. The body of a screen is centered on the page whether or not a step list is shown.

Earlier, on 2026-12-31, the product owner decided that `0.1.0` waits for the redesign ([roadmap](../roadmap.md)). So this report does not weigh whether, only what must be in and what can follow.

## For the product owner to decide, in order

Later items depend on earlier ones. None is decided by merging this report.

1. **Whether this proposal is the basis for `0.1.0`.** Everything below assumes it.
2. **Change requests A1 and A2**, because every other part builds on them: a guided first run ([#637](https://github.com/Boardtape/boardtape/issues/637)), and the four places with their new names and order ([#638](https://github.com/Boardtape/boardtape/issues/638)). Both are open and wait for the product owner's comment.
3. **How to read ADR-0023, decision 17.** If it is about account setup only, A1 needs no new ADR. If it forbids any guided run inside Home Assistant, A1 needs one.
4. **The vocabulary as a whole** (A4), since requirement texts name the words people read. The table is in [the proposal, section 3](#3-vocabulary).
5. **The other change requests to open:** A3 and A5 to A15, then the new capabilities B1 to B9. Section [Candidate change requests](#candidate-change-requests) has each with its size.
6. **The cut:** the thirteen parts for `0.1.0` and the six things that follow. The two largest things left for later are Activity as one entry per recording, and media server presets.
7. **The two engineering spikes to start first:** how audio reaches the browser for marking times (part 11), and what Music Assistant's API allows (adding the folder for the person, and asking whether a recording is listed).
8. **Deleting a library: what happens to a subscription that adds to it.** The rest of the rule was given during the spike.
9. **A14: how a time's zone is given without hover** and without making every time a keyboard stop. It needs an accessibility decision.
10. **The usability test:** who the tester is, and who runs the session. The [script](#usability-test) is ready.
11. **Release check 5** (keyboard-only and screen-reader passes) has not been run on any release candidate. Confirm that it is run in full on the next one.
12. **The prototypes branch:** keep it until `0.1.0`, or delete it once the work packages exist.

## Method

- **Captures.** 220 states of the UI, at 360 and 1280 px, in light and dark, with synthetic data: standalone, inside a stand-in for Home Assistant's frame, and (for the first-run path) the real app on the development VM. 1,540 pictures, each with the text of its state.
- **A real first run inside Home Assistant,** on the development VM, with the product owner's leave to wipe it: the store install of `0.1.0rc4` (timed, and the second finding reproduced), then a build of `main` as a local app, from first open to a recording listed in Music Assistant 2.11.2, at desktop and phone width. Every form, hop and screen was counted.
- **One real recording of 1 h 20 min,** provided by the product owner, with its real tracklist page. Nothing of it was captured, and nothing of it is named here.
- **Seven independent reviews,** each by a separate reviewer agent with the Impeccable skill, none seeing another's findings: five cognitive walkthroughs by journey, as the Home Assistant user and the Compose operator [PRODUCT.md](../../PRODUCT.md) describes; one accessibility and technical audit; and one second read across everything, which also produced a 60-term vocabulary table and a first usability test.
- **The earlier audit, checked again.** Each of its 117 findings was read against the source at `9d67b0b`.
- **The product owner's seven findings.** Their private log of the 2026-12-31 run was read. This report restates the findings in its own words and says for each whether a change since `0.1.0rc4` touches it.
- **Home Assistant's design guidelines.** Read in full for what they rule on. They have written rules for text, dialogs, confirmations, forms, empty states and alerts. They have none for a step-by-step flow or for an app's own pages; for those, Home Assistant's own onboarding and backup setup were read as models, and its data entry flow conventions (the button reads Next until the last step, test inside the step, rarely used options in a collapsed section).
- **Comparable products,** from their public documentation: Home Assistant's onboarding, backup setup and add-integration flow, Music Assistant, Jellyfin, Immich, Sonarr and Radarr, ESPHome Device Builder, Zigbee2MQTT, Frigate, Paperless-ngx, Navidrome, Tube Archivist, Pinchflat, MeTube, ytdl-sub and, partly, Plex. The patterns taken from them: a linear first run that can be skipped; test the connection inside the step and show the real thing as proof; discover first, ask second; defaults accepted in one press with the rest folded away; a lasting list of what is set up and what remains; and "added" is not "started".
- **Verification.** Of the 41 findings rated P0 or P1 in the six first reviews, 18 were checked as the reviews came in, against the source or the running UI on the development VM, and hold. For the other 23 the lines the reviewer cited were read at `9d67b0b` when this report was written: 16 say what the finding says; two show the structure but not the whole claim (SU-08, SU-13); two were narrowed (SA-4, SU-29, as their rows say); HA-4 was seen on the running UI; IG-02 and SU-12 rest on captures alone.
- **Prototypes.** Four static pages with simulated checks, built outside `web/` with the product's own tokens and fonts, each clicked through to its last step by script in both schemes, and every step opened at 1280 px and at 360 px.

**Severity.** P0: the task cannot be finished. P1: most people stumble, or need the documentation. P2: friction. P3: polish.

**Evidence.** A finding's evidence is the source lines its reviewer cited (line numbers at `9d67b0b`), "captures" where it was seen in the captured states, and "dev VM" where it was seen on the real Home Assistant. The captures, the reviews and the working notes are kept outside the repository; the tables below carry each finding's headline, severity and evidence, not its full text.

## What was not checked

- **A real phone, and Home Assistant's companion app.** Phone widths were emulated in a desktop browser.
- **A screen reader and a keyboard-only pass,** of the product or of the prototypes. Accessibility was judged from source, captures and measured colors.
- **Real Jellyfin, Plex and Navidrome.** The standalone journey was walked in captures and source, not end to end against a media server.
- **The bookmarklet's new-tab hand-off on a real tracklist page.** Its fallback (an exported file) was walked.
- **Sound from a speaker.** The first run ended when Music Assistant listed the recording.
- **A long download** and its in-between states; **Boardtape's own port** turned on.
- **Findings rated P2 and P3 were not checked a second time,** apart from five (HA-5, HA-8, AA-09, AA-11, AU-6). They rest on their reviewer's citation. The issue's method said every finding would be checked; this is where the report falls short of it.
- **Most pictures.** The reviewers worked from the text of every captured state and a sample of the pictures.
- **Whether Music Assistant's API can add a Local files source or say that a recording is listed.** The proposal marks both as open.
- **The prototypes** inside Home Assistant's real frame, in Firefox or Safari, with every combination of their options, or with a person other than their author.
- **The sizes** in the change request table and the cut. They are estimates by the report's author, not by whoever will build the parts.
- **The demo videos** and the documentation site beyond its user pages.
- **No test suite was run:** the pull request adds this document and one index line. The license check and a check of this report's links were run.

## The findings of 2026-12-31, on main

The product owner's seven findings from the install of `0.1.0rc4` on their own Home Assistant, restated, with what has changed since.

| | Finding, in short | On `main` | Evidence |
|---|---|---|---|
| F1 | The install runs for minutes with no sign of progress. | Stands. Home Assistant's page shows a spinner in the Install button and nothing else. Measured on the development VM: 2 min 21 s. The app builds its image on the user's machine, which is where the time goes. Since the audit, the app's page says how long to expect (`Boardtape/home-assistant-app` at `3f4e437`). | dev VM |
| F2 | "Failed to install app" after Install was pressed twice. | Stands, and reproduced. The app's store page sends the reader to the Documentation tab; on the way back Home Assistant offers Install again; the second press fails when the first finishes, because the app is then installed. Since the audit, the app's page says to press Install once and what a second press does (`3f4e437`). The behavior is Home Assistant's and stands. | dev VM |
| F3 | The library form does not say what a library or a genre is, and the default genre is unwanted. | Stands. The genre starts at "DJ Set"; its hint says where it is written, not what to choose. One sentence defines a library. The name is offered as "Library". | `web/src/routes/settings/libraries/LibraryForm.tsx:151,283`, `web/src/routes/settings/libraries/LibrariesSection.tsx:95-98` |
| F4 | "There is no player yet. Add one under Players." reads as a step that was skipped. | Stands. The link leaves the form. The first library's form is offered already filled, so it counts as unchanged and is left without a question unless something was typed. On the development VM the player's form says the mirror image: "There is no library yet. Create one under Libraries." | `web/src/routes/settings/libraries/LibraryForm.tsx:159-166`; dev VM |
| F5 | After saving, the page becomes the library's own page. | Stands. "Created ... Add recordings to it on Ingest." is one line under the heading, above the folder, the edit form and the files sections. | `web/src/routes/settings/libraries/LibrariesSection.tsx:112-116` |
| F6 | The bookmarklet has no icon in the bookmarks bar. | Stands. A `javascript:` bookmark cannot carry one, and the page that makes it does not say so. | `web/src/routes/settings/bookmarklet/BookmarkletSection.tsx` |
| F7 | A recording's preview and the bookmarklet's tracklist end up in two windows; the bookmarklet alone is the better way in and nothing says so. | Partly addressed. Since `0.1.0rc4`, "Attach a tracklist" says that it can bring a new recording with the tracklist, and the preview points to it. Nothing yet says to start from the tracklist's page when there is one, and the bookmarklet still opens Boardtape in another window. | `git diff v0.1.0rc4..9d67b0b -- web/src/routes/ingest` |

## The thirteen problems

In order of weight. Ids point into the tables under [Findings by journey](#findings-by-journey); F is the table above, O is [Seen on the development VM](#seen-on-the-development-vm), R is [What one real recording showed](#what-one-real-recording-showed).

**1. The first run has no path.** The first screen lists three links. Each drops the person into a full settings page built for later upkeep; nothing carries them to the next step, shows where they are, or says they have arrived. Inside Home Assistant the step the goal depends on reads "Optional". The UI, the app's Documentation tab and the documentation site give three different orders.

*Findings:* HA-1, HA-9, HA-10, HA-15, HA-17, SA-1, SA-7, SA-22, SR-01, SR-02, SR-11, O-7 to O-9, F2, F5. Measured on the development VM: four forms saved in Boardtape, two tasks in Music Assistant, three hops between the two products, one value carried by hand, nine Boardtape screens.

**2. Connecting what plays the music is the hardest part, and it is unguided.** Two long forms and two saves for one choice; the library form and the player form each send the person to the other; "Added" is said even when the token was refused; the connection is first proven by an optional test on another page. Standalone: the webhook form is an HTTP request builder whose default fits none of the three servers it names, and nothing says that the media server must read the same folder.

*Findings:* HA-5, HA-6, HA-7, SA-2, SA-4, SA-5, SA-12, SA-13, SU-16, SU-19, SU-20, SR-03, AA-19, O-11, O-12, O-16, O-17.

**3. Chapters, the point of the product, are off the path.** No first-run step mentions a tracklist. Ingest names the bookmarklet once, without a link, and never names the tracklist site. The bookmarklet lives in Settings, works on a desktop only, and a phone is not told. Its arrival opens out of sight below an empty form. A real tracklist without times (the one real recording's: 19 tracks, 18 of them without a start time) is accepted with no plain statement of what the person gets, and giving that set chapters means typing every time by hand with nothing that plays the recording.

*Findings:* HA-3, IG-01 to IG-04, IG-10, IG-12, IG-15, IG-16, SA-21, AA-08, AA-09, AA-11, AA-15, AA-16, SR-13, F6, F7, R-8 to R-10, O-18.

**4. After you act, nothing tells you the outcome.** "Added" stays on "Queued". A set's page says "Open this page again once it has finished". A check's findings are not reported where it was asked for. Activity lists seven to nine jobs per recording as equals, in the machinery's words, and a job's page does not say what follows it.

*Findings:* HA-4, IG-08, SA-15, AA-03 to AA-07, SU-08, SR-08, R-3, R-4.

**5. Statuses say more than is known.** "Published" for a set whose file is missing or changed, and the "Needs attention" filter does not find it. "Ready" for a player that refuses connections. "Delivered" for a message nobody checked. "Every check passed." beside an open warning.

*Findings:* AA-01, AA-02, SA-11, SU-17, SU-25, SR-07, SR-12.

**6. The words.** One thing has several names (performance, set, recording, item) and one name several meanings (source: four; check: five; State and Status). A "player" plays nothing; to this audience it means a speaker. "Ingest" is not a word people use. The offered name "Library" gives "Library: Library" and "Add to Library". The genre "DJ Set" is preset. Errors carry internal nouns (plugin identifiers, `server.base_url`, yt-dlp, PO-token sidecar).

*Findings:* HA-2, HA-14, HA-20, SA-10, SA-16, SA-18, IG-13, IG-14, IG-18, SU-18, SU-26, SU-34, SR-05, SR-06, SR-10, SR-15, SR-17, SR-20, F3, O-13, O-14. The second read has a 60-term vocabulary table.

**7. Screens are organized as the system is built, not as people work.** Ingest is four or five tasks on one scroll, hides one (subscribe) and omits the way into another (the bookmarklet). A set's page is the stored record in storage order, with nothing about listening. Settings has no index and names its sections after parts of the system; Plugins is a second door to the same things; Security is mostly a raw log; Sources puts every expert setting first.

*Findings:* HA-16, SA-14, IG-06, IG-07, IG-17, AA-10, AA-12, SU-01, SU-12, SU-21, SU-22, SU-23, SU-28, SU-31, SR-04, SR-14, SR-16.

**8. On a phone, the content starts late and the action is far away.** Inside Home Assistant four rows name the place before any content. The Archive opens on its filters. Save in the chapter editor is 6,500 px down for 12 rows; Activity is about 20,000 px for 90 jobs.

*Findings:* AA-08, AA-13, SU-02, SU-03, SA-20, SR-18, IG-16, the phone-width pass on the development VM.

**9. Guards are missing where they matter and present where they mislead.** "Move files to new layout" renames every published file on one press. Delete on a player asks "This cannot be undone", then refuses. A library cannot be deleted at all, and nothing says so. A failed library attempt leaves storage behind. A subscription cannot be changed. Every chapter save adds another tracklist that cannot be removed.

*Findings:* SU-07, SU-09, SU-11, SU-16, IG-05, SU-35, AA-16, AA-20.

**10. Before Boardtape opens: the store, the app page, the documents, standalone setup.** Inside Home Assistant: 2 min 21 s behind a spinner (F1); the app's own page sends the reader away during the install, which ends in "Failed to install app" (F2, reproduced); "Experimental" and "rc4" unexplained; after install two more actions before the app opens. Standalone: the setup form is shown at addresses where setup will be refused, and the refusal uses words the person's file does not; a forgotten password has no way on.

*Findings:* F1, F2, O-1 to O-8, HA-12, HA-13, HA-18, HA-19, SA-3, SA-6, SA-8, SA-9, SA-17, SR-09, SR-19.

**11. Upkeep is absent from the UI.** Nothing in Settings says how to back up, restore or update Boardtape; the one mention of a backup is in a message on a recording's page. Nothing in Settings checks that a source works. "Update yt-dlp now" explains the mechanism, not the occasion. The bug-report text contradicts the documentation on privacy.

*Findings:* SU-13, SU-14, SU-15, SU-27, SU-29.

**12. What a real recording showed.** The set's date is the upload day, four weeks after it was played, and it goes into the folder name at once. The uploader's title repeats the performer. The cover crop cuts the name. The tracklist's cleaner title and true date are not offered.

*Findings:* R-1, R-2, R-6, R-9.

**13. Accessibility and build quality: sound, with a few real gaps.** Scored 14 of 20 ("Good"): every text color pair in use passes 4.5:1 in both designs and both schemes. The gaps: in standalone at 360 px the fixed masthead is 155 px, a fifth of the screen, and can cover a focused field; every date and time is a keyboard stop (149 on Activity); three states scroll sideways at 360 px; filtered lists announce nothing; the page for a non-administrator is unstyled, black on dark in the stand-in; five UI words and three server words are still in British spelling. Nothing was run with a screen reader or a keyboard.

*Findings:* AU-1 to AU-6, AU-13, AA-22, AA-23, SR-21, SR-22.

## Findings by journey

| Review | Ids | Findings | P0 | P1 | P2 | P3 |
|---|---|---|---|---|---|---|
| 1. Onboarding inside Home Assistant | HA | 20 | 0 | 4 | 13 | 3 |
| 2. Standalone onboarding | SA | 22 | 0 | 4 | 13 | 5 |
| 3. Ingest | IG | 22 | 0 | 7 | 11 | 4 |
| 4. Archive and Activity | AA | 23 | 0 | 7 | 13 | 3 |
| 5. Settings and upkeep | SU | 32 | 1 | 17 | 9 | 5 |
| 6. Accessibility and technical audit | AU | 24 | 0 | 2 | 13 | 9 |
| **Six reviews** | | **143** | **1** | **41** | **72** | **29** |
| 7. Second read, across everything (overlaps the six by design) | SR | 22 | 0 | 7 | 13 | 2 |

Each finding is listed once, under the journey where it weighs most, P0 and P1 first. A finding of the second read (SR) restates, across screens, what the journey reviews found on one.

#### 1. Inside Home Assistant: from the store to a first recording in Music Assistant

On the development VM, with every offered value kept, the path was: an install of 2 min 21 s behind a spinner; two more actions on Home Assistant's page before Boardtape opens; then four forms saved in Boardtape, two tasks in Music Assistant, three hops between the two products and one value carried by hand, across nine Boardtape screens. The download itself was the fastest part.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| HA-1 | P1 | The step the goal depends on is filed under an optional setting | `web/src/routes/archive/FirstSteps.tsx:74-80`, `web/src/routes/settings/players/MusicAssistantSteps.tsx:12-22`; captures, dev VM |
| HA-2 | P1 | "Player" and "library source" mislead this person | captures, dev VM |
| HA-3 | P1 | Chapters are not on the first-run path, and a phone has no way to them | `web/src/routes/settings/bookmarklet/BookmarkletSection.tsx`, `web/src/lib/timecode.ts`; captures |
| HA-4 | P1 | After Add, nothing tells the person when the set is ready | `web/src/routes/ingest/IngestScreen.tsx:583-589`, `web/src/styles.css:520`; captures, dev VM |
| SR-01 | P1 | The Music Assistant leg is presented as one optional link, and its real steps appear late | `web/src/routes/archive/FirstSteps.tsx:76`, `web/src/routes/settings/players/PlayersSection.tsx:316-345`; captures |
| SR-02 | P1 | Leaving for Music Assistant and coming back is unsupported | `web/src/routes/settings/players/PlayersSection.tsx:340`, `packages/server/src/boardtape/builtin/player_music_assistant/__init__.py:227`; captures |
| SR-03 | P1 | After Create, one small decision sits at the top of a long edit form, and success is announced before it is true | captures |
| HA-5 | P2 | Connecting Music Assistant is two long forms and two saves for one choice | `web/src/routes/settings/players/PlayersSection.tsx:114-119`; captures, dev VM |
| HA-6 | P2 | The token instructions are in three places, and the address hint contradicts the address | `web/src/routes/settings/players/PlayersSection.tsx:335-341`; captures, dev VM |
| HA-7 | P2 | The journey ends without telling the person where the set is | captures, dev VM |
| HA-8 | P2 | The first library form asks questions that have one right answer here | `web/src/routes/settings/libraries/LibrariesSection.tsx:94-110`, `web/src/routes/settings/libraries/defaults.ts:8-11`; captures, dev VM |
| HA-9 | P2 | After each first-run save, the person lands on a maintenance page | `web/src/routes/settings/libraries/LibrariesSection.tsx:112-116`; captures, dev VM |
| HA-10 | P2 | The three things the person reads give three orders and different facts | `web/src/routes/archive/FirstSteps.tsx:55-82`; dev VM |
| HA-11 | P2 | Ingest does not say that only YouTube addresses work | captures, dev VM |
| HA-12 | P2 | The install warning sits where reading it causes the problem | dev VM |
| HA-13 | P2 | "Experimental" and "rc4" are unexplained where the person decides to install | dev VM |
| HA-14 | P2 | The default name "Library" makes later screens read as nonsense | `web/src/routes/settings/libraries/defaults.ts:11`; captures |
| HA-15 | P2 | The first steps show no progress and no finish | `web/src/routes/archive/FirstSteps.tsx:53-82`, `web/src/routes/archive/ArchiveScreen.tsx:167`; captures, dev VM |
| HA-16 | P2 | Ingest is three tools on one page at the moment the person needs one | captures |
| HA-17 | P2 | The trip to Music Assistant and back loses the person's place | `web/src/lib/home-assistant.ts:16-17` |
| SR-06 | P2 | Operator and developer language on the path a Home Assistant user must walk | `packages/server/src/boardtape/builtin/storage_local/__init__.py:131`, `web/src/routes/archive/FirstSteps.tsx:92-94`; captures |
| SR-10 | P2 | The first library is named "Library", which makes every later sentence ambiguous | `web/src/routes/settings/libraries/defaults.ts:11`, `web/src/routes/setup/FirstLibraryPage.tsx:34`; captures |
| SR-11 | P2 | Creating the first library lands on a maintenance page | `web/src/routes/settings/libraries/LibrariesSection.tsx:138`; captures |
| SR-18 | P2 | Before content, a phone shows four rows of navigation | captures |
| SR-19 | P2 | The app's documentation and the site disagree in order and in figures | captures |
| HA-18 | P3 | The Documentation tab opens on memory arithmetic | captures |
| HA-19 | P3 | The wordmark cannot be read in Home Assistant's dark theme | dev VM |
| HA-20 | P3 | One thing has three names on the path | captures |

#### 2. Standalone: from `docker compose up` to a first recording in a media server

Walked in captures and source; not run end to end against a real media server. The setup form is shown at addresses where setup will be refused, and the last third of the journey, the media server, is one generic form.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| SA-1 | P1 | The standalone Archive's next steps name only Music Assistant | `web/src/routes/archive/FirstSteps.tsx:74-81`; captures |
| SA-2 | P1 | The webhook form asks the person to build an HTTP request, with a default that fits none of the servers it names | `packages/server/src/boardtape/builtin/player_webhook/__init__.py:200-245`, `web/src/routes/settings/forms/fields.ts:89`; captures |
| SA-3 | P1 | The setup form is offered where setup is refused, and the refusal comes after the form is filled, in words the `.env` file does not use | `web/src/routes/setup/SetupPage.tsx:69-97`, `packages/server/src/boardtape/api/v1/setup.py:94-110`; captures |
| SA-4 | P1 | No screen says that the media server must read the same folder. (Narrowed: the first library's form does say where the folder is on the host with Compose, `web/src/components/ComposeLibraryFolder.tsx:14-15`; no later screen does.) | `web/src/routes/setup/FirstLibraryPage.tsx:175-181`; captures |
| SR-09 | P1 | Standalone setup refuses a remote browser late, with advice in another dialect | captures |
| SA-5 | P2 | A set published before the player exists is never announced, and the "test" is a real scan | `packages/server/src/boardtape/builtin/player_webhook/__init__.py:15-16,33-38,380-392`; captures |
| SA-6 | P2 | A forgotten password has no way on from the sign-in page | `web/src/routes/sign-in/SignInPage.tsx:78-107`, `packages/server/src/boardtape/api/errors.py:226-227`; captures |
| SA-7 | P2 | The wizard has no sense of steps, of what is being set up, or of an end | `web/src/App.tsx:97-104`, `web/src/routes/setup/SetupPage.tsx:105-108`; captures |
| SA-8 | P2 | The library step asks for a path only one value of which can work under Compose, and hides what it sets silently | `web/src/routes/setup/calls.ts:104-107`, `packages/server/src/boardtape/renditions/__init__.py:9`; captures |
| SA-9 | P2 | Finding the token: the screen does not name the command, a hint names the wrong one, and the log's address ignores `BT_PORT` | `packages/server/src/boardtape/cli/serve.py:93-134`, `packages/server/src/boardtape/api/errors.py:320-331`; captures |
| SA-10 | P2 | "Player" means the media server in one place and the connection to it in another | `web/src/routes/settings/players/PlayersSection.tsx:191`; captures |
| SA-11 | P2 | READY and Delivered promise more than they know | `packages/server/src/boardtape/builtin/player_webhook/__init__.py:365-375`, `web/src/routes/settings/players/PlayersSection.tsx:266-271`; captures |
| SA-12 | P2 | A webhook left in the default mode fails with advice about the wrong thing | `packages/server/src/boardtape/builtin/player_webhook/__init__.py:407-412`; captures |
| SA-13 | P2 | An unreachable address gets no hint about containers | `packages/server/src/boardtape/builtin/player_webhook/__init__.py:497-504`; captures |
| SA-14 | P2 | Ingest gives a first-time visitor three tasks and five new words | captures |
| SA-15 | P2 | Activity shows the machinery, not the outcome | captures |
| SA-16 | P2 | One thing, three names, inside the first ten minutes | captures |
| SA-21 | P2 | The UI never says that Jellyfin will show the set as one track without chapters | captures |
| SA-20 | P3 | At 360 the fixed masthead takes about a fifth of the screen | `web/src/styles.css:203-205`; captures |
| SA-17 | P3 | The documentation and the screens disagree in small ways along the first run | `web/src/routes/settings/players/MediaServerGuide.tsx:17-20`; captures |
| SA-18 | P3 | Error wording leaks internals | `packages/server/src/boardtape/api/v1/libraries.py:390`; captures |
| SA-19 | P3 | Signing out is silent, and at 360 nothing says who is signed in | `web/src/styles.css:292`; captures |
| SA-22 | P3 | After the wizard, the next action is the quietest element on the page | `web/src/routes/archive/FirstSteps.tsx:59`; captures |

#### 3. Adding a recording

Pasting a link and confirming a preview works without the documentation. What follows the confirmation does not say what happens next, and the screen holds other tasks beside this one.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| IG-08 | P2 | After "Add", the status is frozen and nothing says what happens next | `web/src/routes/ingest/IngestScreen.tsx`, `web/src/routes/ingest/TracklistForm.tsx`; captures |
| IG-09 | P2 | Two libraries: asked repeatedly, an error before any action, and the wrong choice can add a second copy | `web/src/routes/ingest/TracklistForm.tsx`, `web/src/routes/ingest/tracklist-draft.ts`; captures |
| IG-10 | P2 | The preview does not say whether the recording has chapters of its own | `web/src/api/schema.d.ts`; captures |
| IG-11 | P2 | "Add" is offered when there is nothing to add | `web/src/routes/ingest/IngestScreen.tsx`; captures |
| IG-13 | P2 | The address check speaks in the system's terms | `web/src/routes/ingest/IngestScreen.tsx`; captures |
| IG-14 | P2 | One act has three names; one thing has three names | `web/src/routes/ingest/TracklistForm.tsx`, `web/src/routes/ingest/IngestScreen.tsx`; captures |
| SR-04 | P2 | The screen for adding is named in a word nobody uses and holds three unrelated forms | `web/src/routes/archive/FirstSteps.tsx:70`, `web/src/routes/ingest/TracklistForm.tsx`; captures |
| SR-12 | P2 | "Added" is said for three different outcomes | `web/src/routes/ingest/IngestScreen.tsx:598`; captures |
| IG-18 | P3 | "Preview" is a button, a heading and a job | `web/src/routes/ingest/IngestScreen.tsx`; captures |
| SR-20 | P3 | "Published" means two things on the preview | captures |

#### 4. Giving a recording its chapters, and correcting them

The route to chapters is not on the first-run path, the best way in (the bookmarklet) is not named where the task starts, and a tracklist without times is accepted with no plain statement of what the file will get.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| IG-01 | P1 | The Ingest screen does not lead to the bookmarklet, or say that it is the best way in | `web/src/routes/ingest/TracklistForm.tsx`, `web/src/routes/ingest/IngestScreen.tsx`; captures |
| IG-02 | P1 | A bookmarklet's arrival opens out of sight | `web/src/routes/ingest/TracklistForm.tsx`; captures |
| IG-03 | P1 | The tracklist route is desktop-only, and the phone is not told | `web/src/routes/settings/bookmarklet/BookmarkletSection.tsx`; captures |
| IG-04 | P1 | "With this performance chosen" shows no performance | `web/src/routes/ingest/TracklistForm.tsx`, `web/src/routes/archive/PerformanceView.tsx`; captures |
| AA-08 | P1 | At 360 px, Save in the chapter editor is at the end of 6,500 pixels | `web/src/routes/archive/editor/ChapterEditor.tsx:598-643`, `web/src/styles.css:395-415`; captures |
| IG-12 | P2 | A plain list of times and titles has no way in | `web/src/routes/ingest/TracklistForm.tsx`; captures |
| IG-15 | P2 | Making the bookmarklet asks for confirmation of a technical fact, and does not prepare the person for the click | `web/src/routes/settings/bookmarklet/BookmarkletSection.tsx`; captures |
| IG-16 | P2 | At 360 px, tracklist rows as cards bury the decision | captures |
| AA-09 | P2 | Rows can be added only at the end, and a deleted row cannot be brought back | `web/src/routes/archive/editor/ChapterEditor.tsx:394-410`; captures |
| AA-11 | P2 | The editor gives no way to find the right time | `web/src/routes/archive/editor/ChapterEditor.tsx:559-578`; captures |
| AA-15 | P2 | The editor's plan column speaks in the planner's strings | `packages/server/src/boardtape/chapters/planner.py:55`, `web/src/routes/archive/editor/ChapterEditor.tsx:779-781`; captures |
| AA-16 | P2 | Every save adds another tracklist that cannot be told apart or removed | `web/src/routes/archive/PerformanceView.tsx:341-367`; captures |
| AA-17 | P2 | The details form hides a rule that changes what the person typed | `web/src/routes/archive/PerformanceEdits.tsx:154-159`; captures |
| AA-18 | P2 | Two Republish buttons on one page do different things | `web/src/routes/archive/PerformanceRepairs.tsx:261-329`, `web/src/routes/archive/performances.ts:149-156`; captures |
| SR-13 | P2 | The tracklist journey assumes a desktop, one browser and one library | captures |
| IG-19 | P3 | Home Assistant: an empty arrival always blames the sign-in page | `web/src/lib/handoff.ts`; captures |
| IG-21 | P3 | Small wording and format slips in the tracklist preview | `web/src/routes/ingest/TracklistForm.tsx`; captures |

#### 5. Subscribing to a channel or playlist

Subscribing is offered only after a preview, shows counts instead of what would be added, and cannot be changed afterward.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| IG-05 | P1 | A subscription cannot be changed | `web/src/routes/settings/subscriptions/SubscriptionsSection.tsx`, `packages/server/src/boardtape/api/v1/subscriptions.py`; captures |
| IG-06 | P1 | Subscribing cannot be found on Ingest until after a preview | `web/src/routes/ingest/IngestScreen.tsx`; captures |
| IG-07 | P1 | A playlist's or channel's preview shows counts, not what would be added | `web/src/routes/ingest/IngestScreen.tsx`, `packages/server/src/boardtape/api/v1/ingest.py`; captures |
| IG-17 | P2 | The subscribe form shows every option for a decision usually taken at its defaults | `web/src/routes/ingest/SubscribeForm.tsx`, `web/src/routes/ingest/subscription.ts`; captures |
| SU-35 | P2 | A subscription can be run, paused or deleted in Settings, but not changed | `web/src/routes/settings/subscriptions/SubscriptionsSection.tsx:160-180`; captures |
| IG-22 | P3 | Settings > Subscriptions: small things | `web/src/routes/ingest/subscription.ts`; captures |

#### 6. Connecting a player

The findings of the first run inside Home Assistant and standalone (HA-1, HA-2, HA-5 to HA-7, SA-1, SA-2, SA-4, SA-5) belong here as well. These are the ones met after setup, in Settings.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| SU-16 | P1 | Delete asks "This cannot be undone", then refuses | `web/src/routes/settings/forms/DeleteInstance.tsx:36-46,60-72`, `packages/server/src/boardtape/api/v1/plugins.py:516-522`; captures |
| SU-17 | P1 | "Ready" means the settings are valid, not that the player works | `web/src/routes/settings/players/TestNotification.tsx:25-27`; captures |
| SU-19 | P1 | A new player serves no library unless there is exactly one | `web/src/routes/settings/players/PlayerForm.tsx:53-55`; captures |
| SU-18 | P2 | "Player" means two things | `web/src/routes/settings/players/PlayersSection.tsx:191`; captures |
| SU-20 | P2 | The player forms are the plugin's raw schema | captures |
| AA-19 | P2 | "No player has been told of it yet." reads as waiting, and nothing can change it | `packages/server/src/boardtape/pipeline/notify.py:12-22`, `web/src/routes/archive/PerformanceView.tsx:485`; captures |

#### 7. Finding out why a job failed, and putting it right

Trouble is shown where the person is not looking: the list says Published for a recording that needs attention, a failure is one job among seven to nine, and its cause is written for someone who knows the stack.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| AA-01 | P1 | A set with a problem reads "Published" in the Archive, and the "Needs attention" filter does not find it | `web/src/routes/archive/ArchiveScreen.tsx:295-307`, `web/src/routes/archive/performances.ts:59-66`; captures |
| AA-02 | P1 | A failed notification to a player has no repair, and two screens give two different remedies | `web/src/routes/archive/PerformanceRepairs.tsx:290-291`, `web/src/routes/archive/performances.ts:172-178`; captures |
| AA-03 | P1 | The set's page hands over a job number and does not show the outcome | `web/src/routes/archive/PerformanceRepairs.tsx:104-108`, `web/src/routes/archive/PerformanceView.tsx:64-75`; captures |
| AA-04 | P1 | The linked job is the first of several, and a job's page does not say what follows it | `packages/server/src/boardtape/api/v1/tracklists.py:139-141`, `web/src/routes/activity/JobView.tsx:220-226`; captures |
| AA-05 | P1 | Activity shows seven to nine rows per recording and no line per set | `web/src/routes/activity/ActivityScreen.tsx:258-287`; captures |
| AA-07 | P1 | Failure causes are written for someone who knows the stack, and hints are not links | `packages/server/src/boardtape/builtin/source_youtube/runner.py:539-562`, `packages/server/src/boardtape/pipeline/tracklists.py:512-554`; captures |
| SR-07 | P1 | The Archive says Published when a set needs attention | captures |
| SR-08 | P1 | Activity reports Boardtape's internal steps, not the person's sets | `web/src/routes/activity/jobs.ts:182-185`, `web/src/routes/activity/ActivityScreen.tsx:276`; captures |
| AA-06 | P2 | Activity and the job's page lead with the machinery's facts | `web/src/routes/activity/JobView.tsx:189-219`, `web/src/routes/activity/jobs.ts:219`; captures |
| SR-15 | P2 | Error and status messages: a good pattern, with internal nouns in it | `web/src/routes/settings/forms/fields.ts:329`; captures |

#### 8. Importing files the user already has

The import report itself is good: it says what would be imported, what is skipped and why. One finding.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| IG-20 | P2 | Import asks the Home Assistant user for knowledge they do not have | `web/src/routes/ingest/ImportForm.tsx`, `packages/server/src/boardtape/api/v1/ingest_imports.py`; captures |

#### 9. Upkeep

Checking files, moving to a new layout, backups and restore, updating yt-dlp, and the rest of Settings as a place to look after Boardtape.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| SU-09 | P0 | A library cannot be deleted, and nothing says so | no control in `web/src/routes/settings/libraries/`, and no route that deletes a library in `packages/server/src/boardtape/api/v1/libraries.py`; captures |
| SU-07 | P1 | "Move files to new layout" renames every published file at once, unasked | `web/src/routes/settings/libraries/LibraryFiles.tsx:35,62-71`; captures |
| SU-08 | P1 | A check's findings are not reported where the check was asked for, or anywhere a person would look | `web/src/routes/settings/libraries/LibraryFiles.tsx:199-213`; captures |
| SU-10 | P1 | Inside Home Assistant, the second-library form does not say where a second folder can be | `web/src/routes/settings/libraries/LibrariesSection.tsx:89,106-110`; captures |
| SU-11 | P1 | Failed attempts leave storage behind, and the form then asks about it | `web/src/routes/settings/libraries/calls.ts:88-101`; captures |
| SU-12 | P1 | Sources shows every expert setting before the one a person comes for | captures |
| SU-13 | P1 | The cookie form's refusal names no field, and its gate does not explain itself | `web/src/routes/settings/sources/CookieFields.tsx:33`, `web/src/routes/settings/forms/ConfigFields.tsx:105`; captures |
| SU-14 | P1 | Nothing in Settings checks that a source works | `packages/server/src/boardtape/builtin/source_youtube/__init__.py:635-646`; captures |
| SU-25 | P1 | "Every check passed." is said when things are known to be wrong or unknown | `web/src/routes/settings/diagnostics/Report.tsx:56-70`; captures |
| SU-27 | P1 | "Paste it into an issue as it is" names no place and contradicts the documentation | `web/src/routes/settings/diagnostics/Report.tsx:194-197`; captures |
| SU-29 | P1 | Settings never mentions backups, restore or updating Boardtape. (Narrowed: one message on a recording's page names a backup, `web/src/routes/archive/PerformanceEdits.tsx:197`.) | absence, read in `web/src/routes/settings/`; captures |
| SU-22 | P1 | The audit log is raw and unbounded, and it is most of the Security page | `web/src/routes/settings/security/audit.ts:28-33,53-62`; captures |
| SU-23 | P1 | Inside Home Assistant, Security opens with a feature most people never need, and enabling it crosses five places | `web/src/routes/settings/security/OwnPort.tsx:76-82`; captures |
| SU-31 | P2 | The library page is three forms that save separately | captures |
| SU-15 | P2 | "Update yt-dlp now" explains the mechanism, not the occasion | `web/src/routes/settings/sources/SourcesSection.tsx:210-214`; captures |
| SU-24 | P2 | One check, many buttons, pressed one at a time | `web/src/routes/settings/diagnostics/Report.tsx:179`; captures |
| SU-28 | P2 | Boot-time settings and the OK rows bury the report, most of all for the Home Assistant user | `web/src/routes/settings/diagnostics/BootSettings.tsx:46`; captures |
| SU-30 | P3 | Sessions cannot be seen | `web/src/routes/settings/security/SecuritySection.tsx:253-265`; captures |

#### Across journeys: the Archive, a recording's page, Settings as a whole, and the words

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| SU-01 | P1 | Settings has no index, and its sections are named after parts of the system | `web/src/routes/settings/SettingsScreen.tsx:23`, `web/src/router/routes.ts:111-120`; captures |
| SU-21 | P1 | Plugins is a second door to the same things, without the guidance | `web/src/routes/settings/plugins/PluginsSection.tsx:143-158`, `web/src/routes/settings/players/PlayerForm.tsx:79-93`; captures |
| SR-05 | P1 | Vocabulary: several names for one thing, several things under one name | `web/src/routes/activity/jobs.ts:60-78`, `web/src/routes/archive/performances.ts:64`; captures |
| AA-10 | P2 | The set's page is the stored record in storage order | `web/src/routes/archive/PerformanceView.tsx:100-113`; captures |
| AA-12 | P2 | The Archive list does not show what the product is about | `web/src/routes/archive/ArchiveScreen.tsx:313-329`; captures |
| AA-13 | P2 | On a phone the Archive opens on its filters, and the trash is a checkbox | `web/src/routes/archive/ArchiveScreen.tsx:252-267`; captures |
| AA-14 | P2 | Opening a set and going back loses the search, filters and sort | `web/src/routes/archive/ArchiveScreen.tsx:48-55`, `web/src/routes/activity/ActivityScreen.tsx:44-73`; captures |
| SU-02 | P2 | On a phone, leaving a long section means scrolling back to the top | `web/src/routes/settings/settings.css:13-14`; captures |
| SU-26 | P2 | Plugins' words are the code's | `web/src/routes/settings/plugins/PluginsSection.tsx:210`; captures |
| SR-14 | P2 | A set's page is a record of everything, in the order Boardtape made it | captures |
| SR-16 | P2 | Settings shows the machine room beside the living room | captures |
| SR-17 | P2 | Button labels: verb-first, but not one system | captures |
| AA-20 | P3 | A set in the trash still offers editing, and says it was published after it was deleted | `web/src/routes/archive/PerformanceView.tsx:401-409`, `web/src/routes/archive/PerformanceTrash.tsx:106-123`; captures |
| AA-21 | P3 | Empty and no-match messages carry a sentence that does not apply | `web/src/routes/activity/ActivityScreen.tsx:297-301`; captures |
| SU-03 | P3 | Four stacked titles before any content | captures |
| SU-32 | P3 | The primary action of an empty or short list is an underlined link | `web/src/routes/settings/libraries/LibrariesSection.tsx:178`; captures |
| SU-33 | P3 | A wrong Settings address leads away from Settings | `web/src/routes/settings/SettingsScreen.tsx:26`; captures |
| SU-34 | P3 | Plugin messages keep their own voice | captures |
| SR-22 | P3 | Spelling and small copy | `web/src/routes/ingest/IngestScreen.tsx:381`, `web/src/routes/settings/security/SecuritySection.tsx:534`; captures |

#### Accessibility and build quality

Scored 14 of 20, rated Good, in the audit's own scoring. Every text color pair in use passes 4.5:1 in both designs and both schemes. The number AU-17 is not used.

| Id | Sev. | Finding | Evidence |
|---|---|---|---|
| AU-1 | P1 | The standalone masthead stays on screen and takes a fifth of a phone | `web/src/styles.css:203-214,285-293,422`, `web/src/shell/Shell.tsx:147`; captures |
| AU-2 | P1 | Every date and time is a keyboard stop | `web/src/components/Time.tsx:86`, `web/src/styles.css:67-97`; captures |
| AU-3 | P2 | Long screens on a phone, with the list under the filters | `web/src/styles.css:570-612`; captures |
| AU-4 | P2 | Three screens scroll sideways at 360 px in the standalone look | `web/src/routes/settings/players/players.css:13`, `web/src/styles.css:496`; captures |
| AU-5 | P2 | Lists change without saying so, and never say how many | `web/src/routes/archive/ArchiveScreen.tsx:167-218`, `web/src/routes/archive/archive.css:29` |
| AU-6 | P2 | The non-administrator page inside Home Assistant has no styles and no color scheme | `packages/server/src/boardtape/api/guards.py:282-296,321-325`, `packages/server/src/boardtape/api/errors.py:286`; captures |
| AU-7 | P2 | A refused library folder gets a message that does not say why, next to the field | `web/src/routes/settings/libraries/LibraryForm.tsx:339`, `web/src/routes/setup/FirstLibraryPage.tsx:70`; captures |
| AU-8 | P2 | Status messages and loading text follow no single rule | `web/src/routes/ingest/ImportForm.tsx:135`, `web/src/routes/ingest/TracklistForm.tsx:478-481,546` |
| AU-9 | P2 | "Required." is the last word of a long hint, at 12 px in the Home Assistant look | `web/src/theme/home-assistant.css:131-133`; captures |
| AU-10 | P2 | Single-line fields cut long values at 360 px | `web/src/routes/archive/editor/editor.css`; captures |
| AU-11 | P2 | Home Assistant look: weak edges, one unclamped color, fixed metrics, native controls | `web/src/theme/home-assistant.css:59,84,86-102,157-166,199,208-225`; captures |
| AU-12 | P2 | The Activity table at desktop width is too wide for its column | `web/src/styles.css:565`, `web/src/routes/activity/ActivityScreen.tsx`; captures |
| AU-13 | P2 | British spellings in text people read | captures |
| AU-15 | P2 | Four ways to confirm, one of them none | `web/src/routes/ingest/TracklistForm.tsx:652-668`; captures |
| AU-19 | P2 | A request that never answers has no end | `web/src/session/http.ts:44-61`; captures |
| AA-23 | P2 | Every time is a keyboard stop | `web/src/components/Time.tsx:86`, `web/src/routes/activity/ActivityScreen.tsx:284-286` |
| SR-21 | P2 | The page for a non-administrator is unstyled | captures |
| AU-14 | P3 | Sizes and numbers use two conventions | captures |
| AU-16 | P3 | Visible label not in the accessible name | `web/src/routes/settings/subscriptions/SubscriptionsSection.tsx:167`, `web/src/routes/settings/plugins/PluginsSection.tsx:292` |
| AU-18 | P3 | Busy buttons look disabled while their label carries the progress | `web/src/styles.css:126`, `web/src/routes/archive/editor/ChapterEditor.tsx:634-637` |
| AU-20 | P3 | Weight that could be shed | `web/src/lib/home-assistant.ts:199-215`, `web/src/theme/theme.tsx` |
| AU-21 | P3 | Links that open a new tab do not say so | `web/src/routes/archive/PerformanceView.tsx:287`, `web/src/routes/settings/players/MediaServerGuide.tsx:18` |
| AU-22 | P3 | Many region landmarks on the performance page; lists without a heading | `web/src/routes/archive/PerformanceView.tsx`, `web/src/routes/archive/ArchiveScreen.tsx` |
| AU-23 | P3 | New color functions with no stated floor | `web/src/theme/home-assistant.css:74-85`, `web/src/theme/tokens.css` |
| AU-24 | P3 | The meter says 100% and 0% for jobs that are over | captures |
| AU-25 | P3 | Empty "Warnings" on every tracklist row card | captures |
| AA-22 | P3 | 27 pixels of sideways scrolling on the changed-file page at 360 (standalone) | captures |

### Seen on the development VM

Notes from the real first run, beyond what the reviews found in captures.

| Id | Seen |
|---|---|
| O-1 | The app's page in the dark theme: the logo's wordmark is dark on a dark card and close to invisible. |
| O-2 | The store description ends in Home Assistant's own sentence, "Visit Boardtape page for more details.", whose link text is just "Boardtape". |
| O-3 | After an uninstall, the library's files stay in `/media/boardtape`. Home Assistant's dialog does not mention the media folder, and nothing of Boardtape's says so. |
| O-4 | The store card and the page carry an orange "Experimental" chip, unexplained. |
| O-5 | The cause of F2: the store page sends the reader to the Documentation tab while the install runs. |
| O-6 | The Documentation tab opens on "What you need" and "Install", the steps the reader has just done. "Your first library" is below the first screen. |
| O-7 | After the install the page shows "Stopped", a Start button, and "Show in sidebar" off. Two more actions stand between a finished install and Boardtape's first screen, and only the documentation names them. |
| O-8 | The Documentation tab, the first steps in the UI and the tutorial on the documentation site give three different orders. |
| O-9 | The step "Connect Music Assistant" is marked optional, though for this user playing in Music Assistant is the purpose. |
| O-10 | The folder's hint speaks of containers and a marker file to a person who installed an app from a store. None of it asks them to do anything. |
| O-11 | The two forms point at each other: the library's says to add a player, and the player's says to create a library. Neither says which comes first, or that either can wait. |
| O-12 | The Music Assistant form opens with three numbered steps, two of which happen in Music Assistant, and shows two addresses for one thing on one screen. Its fields include "Time limit in seconds". |
| O-13 | The offered name "Library" makes later labels read "Library: Library", a column "Library" holding "Library", and a button "Add to Library". |
| O-14 | An address no source accepts is answered three times at once, with the plugin's identifier and its kinds in the sentence. |
| O-15 | After a reload, the Address field still held the address that had failed. |
| O-16 | Music Assistant's "Local files" dialog opens with all of `/media` ticked and Finish enabled. Boardtape's step does not name the two folder presses that choose `/media/boardtape` instead. |
| O-17 | Creating the connection is not the end: the page becomes the connection's page, with a second choice (which of Music Assistant's sources) and a second save. The first proof that it works is an optional test on another page. |
| O-18 | The bookmarklet's section first asks a network question (which address another browser uses to reach Home Assistant), before it says what a bookmarklet is. |

### What one real recording showed

One recording of 1 h 20 min, with its real tracklist page, added on the development VM. Nothing of it is named here.

| Id | Seen |
|---|---|
| R-1 | The recording's date is the day the video was uploaded, four weeks after it was played, and it goes into the folder name at once. The preview says so in a sentence, and offers no way to change it there. |
| R-2 | The uploader's title begins with the performer's name, so the file is named with the name twice and Music Assistant shows it twice. Nothing offers to tidy it. |
| R-3 | Saved 32 seconds after it was added, and Music Assistant asked to rescan 16 seconds later: 48 seconds for 1 h 20 min of audio (78 MB). The screen that started it does not show this: its "Added" box stays on "Queued". |
| R-4 | Activity lists seven jobs for this one recording, as equals. |
| R-5 | The recording's page is ten sections in storage order. With no chapters it says "No tracklist yet. Attach a tracklist on the Ingest screen, with this performance chosen." |
| R-6 | The cover is the thumbnail cropped to a square, which cuts the performer's name on both sides. |
| R-7 | Nothing on the recording's page plays it, or opens it in Music Assistant. |
| R-8 | The real tracklist page has no times: 19 tracks, 18 without a start time. The bookmarklet read it correctly. The tracklist was accepted, the file got one chapter, and the count read "1 chapters". Nothing said plainly that tracks without a start time cannot become chapters. |
| R-9 | The tracklist carries a cleaner title and the true date. Neither was offered. |
| R-10 | The chapter editor for it: 19 rows, 57 fields and 57 row buttons, and at 921 px the Artist and Title fields show three letters. To give this recording chapters a person types 18 times, with nothing that plays the recording. |

### What works

- **The preview before anything is added,** and the sentence that says so: "Preview it first: nothing is added until you confirm."
- **Refusals that say what to do,** and session and connection messages that are honest about what was lost.
- **Destructive actions say what happens to the files,** and the trash keeps them 30 days.
- **The tracklist's row-by-row plan before it is stored,** and the fewer-chapters question, which names both outcomes on its buttons.
- **The import report:** what it would import, what it skips and why.
- **Finding Music Assistant and filling in its address.** The test's answer names the server, its version and the folder it rescans.
- **Status never rests on color alone:** a shape and a word each time.
- **Inside Home Assistant it looks like Home Assistant, and standalone it looks like itself.** Every text color pair passes.
- **The speed of a first download.**
- **The tutorial for Home Assistant** is in the right order for a first hour and ends with a recording playing. The UI can follow it.

The proposal keeps all of these.

## The proposal

Nothing here is decided, and no requirement or accepted ADR is edited. Where a part would change a requirement or a decision it is marked **CR** and listed under [Candidate change requests](#candidate-change-requests). Its sections are numbered 1 to 8; "section 6.2" below means this proposal's.

### 1. Principles

Each principle answers one of the audit's thirteen problems and can be checked on a screen.

1. **One path to the first recording.** A new installation opens on a guided setup that ends with a recording in the media server. It can be skipped, left and resumed, and run again from Settings. (Problem 1.)
2. **Every flow ends by saying what happened and what comes next.** No flow ends on a form that was saved. The last step names the result in the person's terms, shows where it is, and offers one next thing. (Problem 4.)
3. **Check, do not ask.** Where Boardtape can find out (the folder is writable, Music Assistant is installed, a token works, which source reads the folder), it finds out and shows the result. It asks only for what it cannot know. (Problems 1, 2.)
4. **A status says only what is known.** "Saved" means the file is in the library now. "Delivered" means the media server answered. Anything older than its last check says when it was checked. A recording has one status, built from its steps. (Problem 5.)
5. **One word for one thing.** The vocabulary in section 3 holds across the UI, the Home Assistant app's page and the documents. (Problem 6.)
6. **Screens follow tasks, not parts.** A person picks what they want to do; the parts that do it (plugins, instances, jobs) stay out of sight until something goes wrong. (Problem 7.)
7. **A problem carries its repair.** Wherever something failed, the same place says why, in plain words, and has the button that starts fixing it. (Problems 4, 5, 9.)
8. **Content first on a phone.** At 360 px the first screen shows the task, not the chrome: one row of navigation, nothing fixed over the content. (Problems 8, 13.)
9. **Guard what cannot be undone, and only that.** A step that moves, replaces or deletes files says what it will touch and asks once. Everything else acts at once and can be undone. (Problem 9.)
10. **Inside Home Assistant, Home Assistant's written rules win.** Where its guidelines have a rule (text, dialogs, confirmations, forms, empty states, alerts, accessibility), Boardtape follows it. Where they have none (a step-by-step flow, an app's own pages), Boardtape follows Home Assistant's own onboarding and backup setup as a model.

### 2. Organization and navigation

#### 2.1 Top level

Four places, in this order. At 360 px they fit in one row of words.

| Today | Proposed | What it is for |
|---|---|---|
| Archive | **Archive** | What you have: recordings, and the subscriptions that keep it current. The home screen. |
| Ingest | **Add** | Start one of four tasks: a recording, chapters for a recording, a subscription, files you already have. |
| Activity | **Activity** | What Boardtape is doing and did, one entry per recording. |
| Settings | **Settings** | Set up and look after Boardtape. |

**CR** against PD-2, which names the four screens "Ingest, Activity, Archive, Settings".

Order changes too: Archive comes first because it is where a person lands and returns. Today the masthead lists Ingest first while the app opens on the Archive.

#### 2.2 Inside each place

**Archive** has two tabs: **Recordings** and **Subscriptions**. Subscriptions move here from Settings: what you follow is content, not configuration, and today a subscription is made on one screen (Ingest) and managed on another (Settings). The trash stays a filter of Recordings.

Above the list, only when there is something to act on:

- **Finish setting up** while the guided setup is unfinished and not dismissed: one line with what is left and a **Continue setup** button.
- **Needs attention** when any recording, subscription or media server connection has a problem: a count, the oldest problem in one sentence, and **Fix**. This is the entry to the guided repairs (section 6.2).

**Add** is a chooser, then one page per task. The four tasks today share one scroll with three open forms.

| Task | Page |
|---|---|
| A recording from a link | The link field, alone on the page. |
| Chapters for a recording | The chapters flow (section 6.1), which starts by asking which recording unless it was opened from one. |
| A playlist or channel to follow | The subscription flow (section 6.3). |
| Files you already have | The import flow (section 6.4). |

Pasting a link on the chooser itself goes straight to the first task, so the common case costs no extra press.

**Activity** lists recordings being worked on and recently finished, each with its steps (Downloading, Making the file, Saved, Media server notified). The jobs behind a recording open from it. Background work that belongs to no recording (verifying files, a subscription looking for new recordings, updates) is a second group below.

**Settings** is grouped by what a person comes to do:

| Group | Sections | Today |
|---|---|---|
| Set up | **Setup** (the guided setup, to continue or run again; shows each step's state) | new |
| Where recordings go | **Libraries** | Libraries |
| Where they play | **Media servers** | Players |
| Where they come from | **Sites** (YouTube and others), **Bookmarklet** | Sources, Bookmarklet |
| Keeping it safe | **Backups**, **Security** | Security; Backups is new |
| When something is wrong | **Diagnostics** | Diagnostics |
| Advanced | **Plugins** | Plugins |

Subscriptions leave Settings (above).

#### 2.3 The recording's page

One page per recording, in this order: what it is (cover, title, performer, date, status in one line), **Chapters** (how many, where they came from, **Add chapters** or **Edit chapters**), **Files in your library** (path, size, last verified), **Media servers** (delivered or not, each with its time), then details and history. A problem appears at the top as an alert with its repair.

Today the page leads with details and tables, the route to chapters is one link among them, and the file's state and the media server's state are in separate sections with separate words.

### 3. Vocabulary

The second read reviewed 60 terms, with where each appears and how often. These are the changes; everything not listed keeps its word.

| Today | Becomes | Meaning, as the UI would say it once |
|---|---|---|
| performance, set, item, title, show | **recording** | One live recording in your archive, with its details and chapters. |
| Ingest | **Add** | |
| player | **media server**; the configured thing is a **media server connection** | Lets Boardtape tell your media server that there are new files. |
| library source, Local files source, music source | **Music Assistant folder** ("the folder Music Assistant reads") | |
| tells, told, notify, deliver, rescan (five verbs) | **asks to rescan** for Music Assistant; **notifies** for a webhook; result **Delivered** or **Not delivered** | |
| publish, published (as a status) | **save to your library**; status **Saved** | The product owner's direction. |
| publication | **Files in your library** | |
| chapter plan, in the plan | **chapters** | |
| active, make active (tracklist) | **in use**, **use this one** | |
| timecode, timestamp, starts at | **start time** | |
| setlist | **tracklist** | |
| provider, origin (tracklist table) | **from**, **how** | |
| source (four meanings) | **site** for YouTube and the like; **link** for one recording's address | |
| address (what you paste), URL | **link**; **address** only for a server | |
| canonical address | not shown | |
| layout, path layout | **file naming** | |
| genre | **genre tag**, optional, no default | **CR** against LIB-2. |
| check (four meanings) | **verify files**; **look for new recordings**; **test** (a connection); **run again** (diagnostics) | |
| state, status | **status** | |
| needs attention, needs your attention | **Needs attention** | |
| job, operation, stage, target, attempts | **step** outside Activity; in Activity's detail: **job**, **what**, **recording**, **tries** | The stage column goes. |
| import root | inside Home Assistant **the share folder**; standalone **a folder Boardtape may import from** | |
| own port | **direct access** | |
| token | always with its owner: **Music Assistant token**, **setup token** | |
| plugin instance, storage instance | not shown outside Plugins | |
| work directory, working folder, work folder | **downloads folder** | |
| MiB | **MB** | |
| boot-time settings | **startup settings** | |
| enabled (a connection) | **paused**, as subscriptions say | |
| favourites and the other British spellings | American spelling (ADR-0033) | |

"Published" was used 128 times as a status, and the audit found people read it as "made public". The product owner chose **Saved** during the spike. PRD-0001 keeps "publish" for the mechanism; the UI and the documents for users say "save".

### 4. First run inside Home Assistant

A full-page guided flow, shown when Boardtape opens with no library. **CR** against HA-8, which says "no setup wizard (PD-11)".

Shape, and where it comes from:

- One decision per screen and one main button, as in Home Assistant's onboarding. The button reads **Next** until the last step, as in its data entry flows.
- Each step tests what it sets before moving on (Home Assistant's "test before configure" rule for flows).
- Rarely needed options sit in a collapsed section (its flow rule; "advanced mode" is deprecated there).
- The body is centered on the page at the content width on every screen of a flow, with or without a step list, so it never moves between steps. Where the window has room beside it (about 1280 px and up), the named steps hang in the left margin, with what each settled once done. Where it does not, on a phone or in a narrower window, the list folds to one line above the body ("Step 2 of 4: Music Assistant"). No empty sidebar is drawn to balance the page. Home Assistant has no stepper component and no rule for one; its loading pattern asks that a multi-step operation show progress through the steps. This list is Boardtape's own.
- **Skip setup** is on every step. Leaving and coming back resumes at the first unfinished step. Every step can be reached later from Settings > Setup.
- Width: 720 px content, Home Assistant's narrow content width. Dialogs inside it are bottom sheets on a phone, per its dialog rules.

##### The steps

**Welcome.** One sentence on what Boardtape does ("Boardtape saves live sets from the web as files with chapters, in a folder Music Assistant can play."), what setup will do (make a library, connect Music Assistant, add your first recording), and how long (about five minutes). **Start setup**. Below it: **Skip setup**.

**1. Library: where your recordings go.**

- Not a form. One statement: "Boardtape will save finished recordings in `/media/boardtape`. Music Assistant can read this folder."
- **Create library** makes it and checks the folder can be written. The result is shown in place: "Library created. The folder is ready."
- Collapsed **More options**: name (default "Library"), file naming (with one example line of the path a recording would get), genre tag (empty, optional).
- If the folder cannot be written: the reason, and what to change, in the step.

**2. Music Assistant: where you will listen.**

Boardtape already knows whether Music Assistant is installed and which version. Three openings:

- *Installed.* "Music Assistant 2.11 is installed. Two things have to be done there, in one visit." Then, numbered, in that version's own words:
  1. Add a music source: Settings > Music > Add a music source > Local files, and choose the folder `/media/boardtape`.
  2. Create a token: Settings > Profile > Security > Long-lived access tokens > Create new token, name it "Boardtape", and copy it.

  **Open Music Assistant** (a new tab, so this page keeps its place). Back here: a **Music Assistant token** field and **Connect**. Boardtape then checks the token, finds which Music Assistant folder reads the library, and chooses it. Result in place: "Connected to Music Assistant 2.11.2. It reads this library through Local files [boardtape]." If no folder there reads the library: says so, repeats instruction 1, and **Check again**. If several do: asks which.
- *Not installed.* "Music Assistant is not installed." A link to its app page in Home Assistant, **Check again**, and the two other choices below.
- Always available: **I use another media server** (opens the standalone flow's step, section 5, step 3) and **Set this up later**, which states the consequence before it moves on: "Recordings will still be saved in `/media/boardtape`. Music Assistant will not show them until you add that folder there."

Today this is four saved forms in Boardtape and two tasks in Music Assistant across nine screens, with one value carried by hand, and making the connection is not the end: a second choice and a second save follow on a page that repeats the form.

**Open to engineering, not assumed:** whether Boardtape can add the Local files source itself through Music Assistant's API once it has the token. If it can, instruction 1 disappears. A short spike.

**3. Your first recording.**

- A link field: "Paste a link to a live set, for example from YouTube." **Find it**.
- A preview: cover, title, performer, date, length, and what will be saved ("One audio file, about 78 MB"). Title, performer and date can be corrected here, because the date becomes part of the folder name. **Add to library**.
- Then the step shows the recording's progress itself, one line per step, each with its state: Downloading, Making the file, Saved to your library, Music Assistant asked to rescan. When the last is done the result is stated and **Next** appears; the page does not move on by itself.
- **I do not have a link at hand** finishes setup without a recording and leaves "Add your first recording" on the Archive.
- If the download fails here, the step says why and offers the repair or another link; the person is not sent to Activity.

**4. Done: listen.**

- "Your recording is in Music Assistant." Where to find it there (Albums, under the performer's name), and **Open Music Assistant**.
- "It plays as one long track." The first thing offered: **Add chapters**, with one sentence on what chapters do ("so you can skip from track to track").
- Then, smaller: follow a playlist or channel; add the bookmarklet; back up. And **Go to your archive**.

Playing is in Music Assistant; Boardtape cannot confirm that sound came out, so the step says "is in Music Assistant", not "is playing". What Boardtape knows today is that Music Assistant answered the request to rescan. Whether it can also ask Music Assistant if the recording is listed belongs to the same engineering spike as adding the folder; if it cannot, this title becomes "Music Assistant has been asked to rescan" and the step says where the recording will appear.

##### What changes around it

- The Home Assistant app's page and the tutorial on the documentation site name the same four steps in the same words and order. (Problem 10. The app's `DOCS.md` follows the image it pins, so this lands with the app's release, not before.)
- The store text says what Boardtape is in one sentence that a newcomer can read.
- The first screen after install is the Welcome step, not an empty Archive with three links.

### 5. First run standalone

The same flow with two more steps before and one changed step. Boardtape's own look; the same structure.

**0. Reach it.** Shown only when this address cannot finish setup. Today the refusal comes after the form is filled in and submitted. Instead, before any form: "Setup is open only from this computer or from the address in `BT_BASE_URL`." Then the one change that fixes it for the person's installation (Compose, Docker, native), in its words. The log line that announces setup gives an address that opens, with the port actually in use.

**1. Administrator.** Setup token (with the command that shows it), username, password. One line on recovery: "A lost password is reset from the command line." **Create account**.

**2. Library.** The mounted folder is checked, not explained: "`/library` is ready." One line says which folder that is on the host, because the media server has to read the same folder. **More options** as inside Home Assistant.

**3. Media server.** A choice first: Jellyfin, Plex, Navidrome, Music Assistant, Something else (webhook), None yet. For the chosen one: its address and its key and nothing more, then **Connect**, which sends a real request and reports honestly what the server answered and what it will show (chapters, or one long track). **None yet** states the consequence and moves on.

Presets for Jellyfin, Plex and Navidrome do not exist today: the webhook is one generic form whose default body format suits none of them without changes. Presets are a new capability (**CR**, sized in the cut). Without them this step is the generic form with a recipe per server beside it.

**4. Sites.** Shown only if something needs attention: whether YouTube downloads are ready and, if not, what to start.

**5. Your first recording.** As inside Home Assistant.

**6. Done.** Where the file is on disk, whether the media server was notified, and the same next things.

### 6. The other flows

Every flow has the same three parts the audit found missing: a first step that says what the task is and what it needs, a review before anything is written, and a last step that says what happened. Named steps; **Back** keeps what was entered.

#### 6.1 Give a recording its chapters

Opened from **Add chapters** on a recording, from Add, or from the first run's last step.

1. **Where will the tracklist come from?** Four choices, each with one line on what it needs:
   - *A 1001tracklists page.* Needs the bookmarklet, on a computer.
   - *Paste a list.* Times and titles as text, one track per line. (New capability, **CR**.)
   - *A CUE file.*
   - *Mark the times while you listen.* No tracklist needed. (New capability, **CR**.)

   On a phone, the first choice says it needs a computer and the others are offered first.
2. **Get the tracklist.** Depends on the choice.
   - Bookmarklet, first time: what it is in one sentence, drag it to the bookmarks bar, **Try it**. Every time: "Open the tracklist's page and press Send to Boardtape." This page waits and shows it when it arrives.
   - Paste: a text box and what was understood from it, line by line.
   - CUE: a file field.
3. **Check the chapters.** The list as chapters, with the count stated: "19 tracks, 19 with a start time. The file will get 19 chapters." When times are missing, that is the headline, not a footnote: "18 of 19 tracks have no start time. As it is, the file would get 1 chapter." with three ways on: **Mark the times while you listen**, **Paste the times**, **Save with 1 chapter**.
4. **Mark the times** (only when chosen). The recording plays on the page. Each track has **Starts here**, which sets its start to the player's position; nudge buttons move it by a second or five. Tracks without a time are counted down ("12 left"). Can be left and resumed.
5. **Review.** What will change against what is in the library now: "Chapters: 1 becomes 19. The file is written again; this takes about a minute." **Save chapters**.
6. **Done.** The steps as they complete (Writing the file, Saved, Music Assistant asked to rescan), then "This recording now has 19 chapters." and **Back to the recording**.

Correcting chapters later is the same flow entered at step 3 with the current chapters.

Today: the recording's page links to Ingest; a tracklist without times is accepted and gives one chapter with no plain statement; the editor has 57 fields and nothing to listen to; after saving, the page says to open it again once the work has finished.

#### 6.2 Fix something that failed

Opened from **Needs attention** on the Archive, from the alert on a recording, or from a failed step in Activity. One repair per cause; each is short.

1. **What happened.** In the person's terms, with what is and is not affected: "Music Assistant did not accept Boardtape's token when Boardtape asked it to rescan. Your recordings are saved; Music Assistant does not show the 3 newest." The technical answer is under **Details**.
2. **Fix it.** The one control that cause needs, in the step: a new token and **Connect**; or **Try again** for a download that was rate limited; or the choice of which Music Assistant folder. Where there is no fix (the video was removed), the step says so and offers **Remove this recording** or **Use another link**.
3. **Catch up.** What was missed while it was broken, and one button for all of it: "3 recordings were saved while Music Assistant could not be reached. **Ask Music Assistant to rescan**."
4. **Done.** Each item with its result (Delivered), and the Needs attention count going down.

Repairs proposed for `0.1.0`: media server not reached or refused; download failed, by cause; files missing or changed (today's repair, with its last step added). Others follow the same shape.

Today a failed notification crosses four places (the recording, Settings, the connection's page, a job in Activity), the hint is "retry this job once the player is reachable", and a recording whose file is gone still reads Published.

#### 6.3 Follow a playlist or channel

1. Paste the link. 2. What it is and what it holds now ("A playlist with 42 recordings"). 3. Take what is there once, or follow it. 4. How often, and how far back (with the number it means: "the 5 newest", "all 42, about 3 GB"). 5. Review: what is added now, when it looks next. 6. Done: where it is managed (Archive > Subscriptions).

A subscription can be changed afterward (how often, how far back, the filter). Today it can only be paused, resumed, run or deleted. (New capability, **CR** against SUB-4.)

#### 6.4 Import files you already have

1. Where the files must be, in this mode (inside Home Assistant: the share folder). 2. Choose the folder. 3. Review what would be imported and what skipped, and why. 4. Choose the library; confirm. 5. Done.

#### 6.5 Connect a media server (after setup)

The first run's media server step, opened from Settings > Media servers > Add. One flow, not a page that repeats its form after saving.

#### 6.6 Look after the library

Not step-by-step flows; single actions that say what they will touch.

- **Verify files** reports in place and offers the repair for anything missing or changed.
- **Move files to the new naming** shows how many files move and an example before and after, and asks once. Today one press starts it.
- **Delete a library** exists and asks once, with a choice the person makes there: leave the files on disk (Boardtape forgets them), or move them to the trash, where they stay 30 days as a deleted recording's files do. It says how many recordings and how much space either way. (New capability, **CR**: no requirement covers it, and today a library cannot be removed at all.)
- **Backups** is a page that says what to back up and how in this mode: inside Home Assistant, to include both the Boardtape app and Media in a backup, and what a backup leaves out; standalone, the two folders. It links to the document. (New page, **CR**.)
- **Updates** (yt-dlp) stay in Sites, with what the update fixes when a download fails for that reason.

### 7. Each screen's structure

In reading order. "Today" names what changes.

| Screen | Structure | Today |
|---|---|---|
| **Setup** (first run; Settings > Setup) | Step list (side on wide, one line on a phone); the step's title, one sentence, its control, its result; Back, Next, Skip setup. | Three links on the empty Archive. |
| **Archive > Recordings** | Finish setting up (if any); Needs attention (if any); search and filter; the list: cover, title, performer, date, length, chapters count, one status. Empty: one sentence and **Add a recording**. | No chapters count; status from the pipeline alone; first-steps list above an empty table. |
| **Archive > Subscriptions** | The list: name, what it follows, how often, last looked, next look, new recordings last time; per row Pause, Look now, Change, Delete. Empty: one sentence and **Follow a playlist or channel**. | In Settings; no Change. |
| **A recording** | Alert with repair (if any); header: cover, title, performer, date, one status line; Chapters; Files in your library; Media servers; Details (edit); History. | Details and tables first; three status vocabularies. |
| **Add** | A link field with **Find it**; below, the three other tasks as rows with one line each. | One scroll with three open forms. |
| **Add > a recording** | Link; preview with corrections; **Add to library**; then the recording's steps in place and a link to it. | The "Added" box stays on "Queued". |
| **Chapters flow** | Section 6.1. | Ingest's tracklist form and a separate editor. |
| **Activity** | Now: recordings in progress with their steps. Recently: finished and failed, newest first, 20 at a time. Background: work with no recording. A job's page opens from a step. | About 90 jobs on one page, seven per recording; a stage column of internal names. |
| **Settings > Libraries** | Each library: folder, file naming with an example, genre tag, media servers notified; actions: Verify files, Change, Delete. | No delete; Move files acts on one press. |
| **Settings > Media servers** | Each connection: what it is, the folder it reads, status with the time of its last answer; Test, Change, Pause, Delete. Add opens the flow. | "Players"; "Ready" without a check. |
| **Settings > Sites** | Each site: ready or not, and what to do if not; updates. | "Sources", with internal parts on the surface. |
| **Settings > Bookmarklet** | What it is; install on this browser; **Try it**; which address it sends to. | Asks for "Home Assistant's address" first. |
| **Settings > Backups** | What is backed up by what, in this mode; what is not; restore in three lines; link to the document. | Absent. |
| **Settings > Security** | Account and sign-in; API keys; direct access; the audit log, 20 at a time. | One page about 12,000 px tall at 360 px. |
| **Settings > Diagnostics** | A verdict that agrees with the sections below it; each check with its result; copy the report. | "Every check passed." beside a warning elsewhere. |
| **Settings > Plugins** | As today, marked Advanced. | |

### 8. The design system: what stays, what changes

**Stays.** Both looks (Boardtape's own, and Home Assistant's inside Home Assistant), the token set, the two schemes, the type scale and fixed steps, the One Cobalt Rule, words beside every status color, sheets with a full border for regions that stand apart, 44 px targets, WCAG AA. The audit found every text color pair passes.

**New components.**

| Component | For |
|---|---|
| Step flow | The page frame every guided flow uses: a centered body (title, content, result, Back and Next) and the step list in the left margin or folded to one line. |
| Check result | One line that states the outcome of a check in place: working, passed with its evidence, failed with its reason and the way on. |
| Recording steps | A recording's progress as named steps with states; used in Add, Setup, Activity and the recording's page. One component, one vocabulary. |
| Task row | A large row that starts a task: title, one line on what it needs. Used on Add and in step 1 of the chapters flow. |
| Problem alert | What is wrong, what is affected, and the button that starts the repair. |
| Player bar | Play, pause, position, back and forward 5 seconds, for marking chapter times. New capability. |

**Changes.**

- The standalone masthead is one row at 360 px and scrolls with the page. Today it is fixed and 155 px tall there.
- Dates and times are text, not keyboard stops; the exact time is in a title and in the accessible name.
- Long lists show 20 and **Show more**; filtered lists announce their count.
- A wide table becomes cards at the container's width, as the Wide Table Rule already says; the three states that scroll sideways at 360 px are brought under it.
- Inside Home Assistant: text follows its rules (sentence case, verb-first buttons, "remove" and "delete" as it defines them); confirmations only for what cannot be undone, with the action's name on the button; a form in a dialog is a bottom sheet on a phone; flows use the 720 px content width.
- The page for a signed-in person who is not an administrator gets the stylesheet.

**Not proposed.** No new color, no second accent, no icons as the only label, no motion beyond state changes. `DESIGN.md` gains the components above; its rules stand.

## Candidate change requests

Each row is one candidate *Requirement change request*; the product owner decides which to open. A1 and A2 are open, as [#637](https://github.com/Boardtape/boardtape/issues/637) and [#638](https://github.com/Boardtape/boardtape/issues/638); #637 also covers the standalone run (SETUP-5) and suggests a new requirement for the run itself, and #638 covers CFG-1. The others are not opened. "Size" is the work the change would add to the redesign: S a day or two, M up to a week, L up to two weeks, for one person with agents. Requirement texts are quoted from [PRD-0001](../prd/0001-phase1-v0.1.md) as it stands on `main`.

### A. Changes to existing requirements

| # | Against | Today | Proposed | Why (audit) | Size |
|---|---|---|---|---|---|
| A1 | HA-8, PD-11 | "signed in as Boardtape's administrator, with no Boardtape sign-in and no setup wizard" | Keep "no Boardtape sign-in". Replace "no setup wizard" with: a guided first run that asks for no account, can be skipped and resumed, and ends with a recording in Music Assistant. | Problem 1. All reviewers; the product owner's own run. ADR-0023 decision 17 is about account setup, so no ADR changes if the product owner reads it that way. | L |
| A2 | PD-2; also the words "four screens" in HA-7 and release check 5, "Ingest" in ACT-2, ARC-2, ARC-4 | Four screens: Ingest, Activity, Archive, Settings | Archive, Add, Activity, Settings, in that order. Subscriptions are a tab of Archive. Settings gains Setup and Backups and is grouped by purpose. | Problems 6, 7. | L |
| A3 | LIB-2, LIB-1 | Genre is a library setting "with 'DJ Set' as its default" | Genre tag is optional and empty by default. | The product owner's finding; SR and SU reviews. | S |
| A4 | UI vocabulary across PRD-0001 (ARC-1, PLY-7, REC-7 and others name UI words) | performance, player, publish, tell, check, state | The vocabulary in the proposal, section 3. Requirement ids and meanings stay; the words people read change. | Problem 6: 60 terms reviewed, several names for one thing. | with A2 |
| A5 | ING-1 | "The screen opens on a URL field and a clearly separate area for a tracklist file (drop or pick) and pasted JSON." | Add opens on the link field and three other tasks. A tracklist is handed over in the chapters flow. ING-6 and ING-7 (the bookmarklet's handoff) keep their rules; they land in that flow. | Problem 7: five tasks share one scroll. | M |
| A6 | ING-3 | A single item shows title, uploader, duration, thumbnail, library, and whether it is already there | The same, and the person can correct title, performer and date before adding. The preview says the date is the upload day. | Problem 12: the real recording got its upload day as its date, in the folder name. | S |
| A7 | ING-8, SET-8 | A tracklist with no timings "still publishes" | The same, and before it is confirmed the preview says how many chapters the file will get and that tracks without a start time cannot become chapters. (As SET-2 already requires when an import would give fewer chapters.) | Problem 3: 19 tracks, 18 without a time, accepted with no plain statement, 1 chapter. | S |
| A8 | ARC-4 | "attach a tracklist (which opens Ingest ...)" | Add chapters opens the chapters flow from the recording's page. | Problem 3. | with B1 |
| A9 | ARC-1, ARC-3, ARC-5 | A list with state; a page with metadata, tracklists, chapter plan, publication; five named problem states | The list adds the chapter count and one status that reflects the last file check and the last delivery. The page leads with status, chapters, files, media servers. The five states stay, as causes under Needs attention, each with its repair. PLY-2 stands: a failed delivery does not change the file's own status; the line shows both. | Problem 5: "Published" with a missing file. | M |
| A10 | ACT-1, ACT-2 | Jobs listed with operation, target, library, status, stage, progress, attempt count, three times | One entry per recording with its named steps; the jobs open from it with today's detail. Stage is not shown. 20 at a time. | Problems 4, 7, 8: seven jobs per recording; about 20,000 px at 360 px. An open change request from the earlier audit, [#537](https://github.com/Boardtape/boardtape/issues/537), already proposes this for ACT-1. | M to L |
| A11 | PLY-6 | "Settings lists the Music Assistant library sources to choose from" | Boardtape chooses the folder that reads the library when exactly one does, and says which; it lists them only when several do. | Problem 2: a second choice and a second save after the connection is made. | S |
| A12 | SUB-4 | "paused, resumed, run now and deleted" | And changed: how often, how far back, the filter. | IG-05: the only way to change one is to delete it. | M |
| A13 | UI-6 | "Every destructive action asks for confirmation and says what will happen to files." | Name "Move files to the new naming" under it: it shows the count and one example, and asks once. | SU-07: one press starts it today. | S |
| A14 | UI-7 | Times "with the zone named on hover" | The zone is available without hover and without making every time a keyboard stop (for example, named once per page and in each time's accessible name). | AU-2: 149 keyboard stops on Activity. Needs an accessibility decision. | S |
| A15 | Release checks 2, 5, 8 (section 11.2) | "the real Ingest screen"; "the four screens" | Name the chapters flow in check 2; "every screen and each guided flow" in check 5; check 8 walks the guided first run. | Follows A1, A2, A5. | none |

### B. New capabilities (no requirement today)

| # | Capability | What it is | Why (audit) | Size |
|---|---|---|---|---|
| B1 | Guided chapters flow | One flow from "Add chapters" to "this recording now has 19 chapters": choose where the tracklist comes from, get it, check, review, done. Uses what exists (bookmarklet, CUE, editor). | Problem 3. | L |
| B2 | Paste a list of times and titles | A tracklist as plain text, one track per line. | Problem 3; the cheapest way to add times that a tracklist page lacks. | M |
| B3 | Mark the times while you listen | The recording plays in the chapters flow; a button sets a track's start to the player's position. Needs the audio to reach the signed-in person's browser, which Boardtape does not do today: an engineering decision first (route, range requests, what it does to PERF-4 and to the security review). | Problem 3: the editor has 57 fields and nothing to listen to. | L, after a short spike. In `0.1.0` by the product owner's direction during the spike. |
| B4 | Needs attention and guided repairs | One place that lists what is wrong; a short repair per cause. For `0.1.0`: media server refused or unreachable (with "ask it to rescan" for everything it missed); download failed, by cause; files missing or changed (today's repair plus its last step). | Problems 4, 5, 7. | M to L |
| B5 | Delete a library | The person chooses in the confirmation: the files stay on disk, or they are moved to the trash (30 days, as for a deleted recording). The product owner's direction during the spike. Still open: what happens to a subscription that adds to that library. | SU-09, the audit's one blocking finding: a library cannot be removed at all. | M |
| B6 | Backups page | Settings > Backups says what to back up in this mode and links to the document. No new mechanism. | Problem 11. | S |
| B7 | Setup, rerunnable | Settings > Setup shows each step's state and continues or reruns the guided setup. | Comparables; principle 1. | with A1 |
| B8 | Media server presets | Jellyfin, Plex, Navidrome as choices with only their address and key; today PLY-4 asks the documentation for examples. Each needs a test against the real server. | SA-2: the generic form's default suits none of them unchanged. | M to L |
| B9 | Add the Music Assistant folder for the person | Boardtape adds the Local files source through Music Assistant's API once it has a token. Unknown whether its API allows it: a spike. | Problem 2: removes one of two tasks in another product. | spike, then S to M |

### C. Decisions and documents touched, with no change to their decision

| Document | Effect |
|---|---|
| ADR-0023 (decision 17) | Read as being about account setup. If the product owner reads it as forbidding any guided run inside Home Assistant, A1 needs a new ADR instead. |
| ADR-0025 (design system), `DESIGN.md` | Six new components (proposal, section 8). The rules stand. Whether that is an addition to `DESIGN.md` or a new ADR is engineering's call. |
| ADR-0026 (Home Assistant look) | Stands. Adds: Home Assistant's written rules for text, dialogs, confirmations and forms are followed; the step flow is Boardtape's own, modeled on Home Assistant's onboarding. Probably a new short ADR. |
| ADR-0004 (bookmarklet handoff) | Stands. The handoff lands in the chapters flow. |
| ADR-0033 (American English) | Stands; the vocabulary follows it. |
| `PRODUCT.md` | Follows the PRD once it changes. |
| The Home Assistant app's page and store text; the documentation site's tutorial and screenshots; the README; the three demo videos | All show today's screens and words. They change with the release that carries the redesign, not before (the app's page follows the image it pins). |

### D. Found by the audit, but defects, not change requests

Fixes that need no requirement change; they are work packages.

- The setup refusal comes after the form is submitted, and the log's setup address ignores `BT_PORT` (SA-3, SA-9).
- "Every check passed." while Sites warns (SU-25).
- The page for a signed-in person who is not an administrator is unstyled (AU-6).
- Three states scroll sideways at 360 px; the standalone masthead is fixed and 155 px tall there (AU-1, AU-4).
- British spellings left in five UI words and three server words (AU-13).
- "1 chapters" (the real recording's walk).
- The cover crop cuts the performer's name (the real recording's walk).

## The cut for 0.1.0

`0.1.0` waits for the redesign, and there is no date or size limit: the cut follows what a first-time user must not stumble on, problems 1 to 6. So this recommends what must be in and what can follow, not whether. The decision is the product owner's.

Sizes: S a day or two, M up to a week, L up to two weeks, for one person with agents. They are rough, and they do not add up to a date: several parts can run side by side.

### 1. Recommended in 0.1.0

| Part | What | Problems | Size |
|---|---|---|---|
| 1 | **Words and navigation.** The vocabulary; Archive, Add, Activity, Settings; Subscriptions as a tab of Archive; Settings grouped by purpose. Old addresses redirect. | 6, 7 | L |
| 2 | **The shared parts.** Step flow, check result, recording steps, task row, problem alert. | all | M |
| 3 | **First run inside Home Assistant.** Welcome, library, Music Assistant (token checked in the step, the folder chosen by Boardtape), first recording, done. Settings > Setup to continue or rerun. | 1, 2 | L |
| 4 | **First run standalone.** The address checked before any form, administrator, library, media server (Music Assistant, or the generic webhook form with a recipe per server), first recording, done. | 1, 2, 10 | M |
| 5 | **Add.** The link field alone; the other tasks as rows; progress shown in place as the recording's steps; title, performer and date can be corrected before adding. | 4, 7, 12 | M |
| 6 | **A recording's page and the Archive list.** Status, chapters, files, media servers, in that order; one status that reflects the last file check and the last delivery; the chapter count in the list. | 3, 5 | M |
| 7 | **The chapters flow.** From Add chapters to done, with the bookmarklet's first-time steps, the plain statement when times are missing, the review, and the result. Includes pasting a list of times and titles. | 3, 4 | L |
| 8 | **Needs attention, and three repairs.** Media server refused or unreachable (with one button for everything it missed); download failed, by cause; files missing or changed. | 4, 5 | M to L |
| 9 | **Guards and gaps.** Move files asks first; a library can be deleted; Backups page; the Diagnostics verdict agrees with its sections. | 9, 11 | M |
| 10 | **Phone and accessibility.** One-row navigation that scrolls with the page; times are not keyboard stops; long lists show 20; the three sideways-scrolling states; the non-administrator page. | 8, 13 | S to M |
| 11 | **Mark the times while you listen.** | 3 | L, after a spike |
| 12 | **The words outside the UI.** The Home Assistant app's page and store text, the documentation site's tutorial and screenshots, the README, the changelog. | 10 | M |
| 13 | **A usability test with someone new,** and what it finds. | all | M |

Part 11 is in `0.1.0` by the product owner's direction during the spike. It is the only part that needs something Boardtape does not do today (send audio to the browser), so it starts with an engineering spike on how, and on what that does to memory use and the security review. It is built last; part 7 is complete without it, so if the spike finds a blocker the product owner can decide again without the rest waiting.

### 2. Can follow without leaving a gap

| Part | Why it can wait |
|---|---|
| Activity as one entry per recording | With Add and the first run showing progress in place, a first-time user does not need Activity. `0.1.0` gets the renamed columns and 20 at a time. |
| Changing a subscription | Delete and add again works, and the flow's review step makes a wrong choice less likely. |
| The subscription and import flows in full | Their review steps exist today and are good. `0.1.0` gives each a first line that says what it is and a last line that says what happened. |
| Media server presets (Jellyfin, Plex, Navidrome) | Each needs a test against the real server. The generic form with a recipe works. |
| Boardtape adding the folder in Music Assistant itself | Unknown whether Music Assistant's API allows it. |
| Repairs for the rarer causes | The same shape; added as they are met. |

Navigation changes once, in `0.1.0`. Nothing in this table moves a screen again.

### 3. Build order

Later parts depend on earlier ones; parts on one line can run side by side.

1. **Decide.** The change requests the product owner opens, decided; the ADR for guided flows inside Home Assistant if one is needed; the spike for part 11's audio route. Nothing else starts on a requirement that is still open.
2. Part 1 (words and navigation). Everything after it uses the new words and addresses, so it goes first and alone.
3. Part 2 (shared parts).
4. Parts 5 and 6 (Add; the recording's page and the list).
5. Parts 3 and 4 (the two first runs).
6. Parts 7 and 8 (chapters; Needs attention and repairs).
7. Parts 9 and 10 (guards and gaps; phone and accessibility).
8. Part 11 (mark the times), after its spike.
9. Part 13 (usability test), on a build with parts 1 to 10. Fixes.
10. Part 12 (the words outside the UI), once the screens are still.
11. The release candidate, and the release checks.

### 4. What the redesign does to the release checks already run

Checks were run on `0.1.0rc3` (1, 3, 6, 7 and the hosts check for SEC-5) and on `0.1.0rc4` (8). A new release candidate is a new image, so each check is run again on it; this says how much of each is new work.

| Check | Effect |
|---|---|
| 1. A real YouTube download | The download itself is unchanged. Run again through the new Add page; small. |
| 2. The bookmarklet in three browsers | Changes: the tracklist now arrives in the chapters flow, and the fallbacks are explained there. Run in full. |
| 3. A Music Assistant refresh and one templated webhook | The requests are unchanged. Set up through the new media server step; that step is what is being checked now. |
| 4. PERF-3 and PERF-4 | Unchanged for what exists. Part 11 sends audio to the browser, which has to be measured against PERF-4. |
| 5. Keyboard-only and screen-reader passes | Not run on the release candidates, and not run in this audit. Run in full on every screen and each guided flow. |
| 6. An install from the README alone | Changes: the first run is new, and so is the README. Run in full. |
| 7. An upgrade from `0.1.0a1` | An existing installation must not be shown the first run, must keep its genre, and its old addresses must redirect. Run in full, with those three points added. |
| 8. A fresh install of the Home Assistant app, phone and desktop, update, backup and restore | The redesign's main test. Run in full; the guided first run is the path. |
| SEC-5 hosts check | Unchanged for what exists. If part 11 adds a route, the check covers it. |
| Automated tests | The browser tests and most UI tests name today's screens and words. They are rewritten with each part, not after. |

Also outside the checks: the four screenshots on the documentation site and the three demo videos show today's UI and are made again.

## Usability test

A script for one new tester on a build of the redesign (part 13 of the cut). It is a moderated, think-aloud session of about an hour. One tester finds the large problems on the path; it measures nothing. Run it again with a second and a third person before trusting a pattern.

A cheaper round can be run now, on the [prototypes](#prototypes), with tasks 2, 5 and 6: it tests the order and the words of the first run, the chapters flow and a repair before any of it is built.

### Who to recruit

- Runs Home Assistant OS at home and uses Music Assistant at least weekly.
- Has installed at least one app from Home Assistant's store. Has not used Docker, a terminal or a `.env` file in the past year, and does not write software for a living.
- Listens to DJ sets, live concerts or radio sessions online at least monthly, so the goal is real to them.
- Has never seen Boardtape, its site, its videos or its documentation.
- Screen out: contributors, anyone who helped test a release candidate, and people who run their own media server by hand.
- Ask beforehand which device they use most for Home Assistant. If it is a phone, tasks 4, 6 and 8 run on the phone.

A second session with a Compose operator (runs Jellyfin, Plex or Navidrome in Docker) covers the standalone first run with the same tasks, starting at the README.

### What to prepare

- A Home Assistant OS instance the tester may change freely: theirs, after a full backup, or a prepared one that looks like a normal home setup, with Music Assistant installed and running, one thing it can play on, and a few albums in its library.
- The Boardtape repository not yet added. The tester starts at Home Assistant's store.
- Three links on a card, in plain words, each to a recording the project has the right to keep: (A) a set of 5 to 10 minutes that carries no chapters; (B) a link that will fail, for example a removed recording; (C) a playlist or channel with three or four short recordings.
- For recording A, "the song list a friend sent", twice: as a text message with one line per song, each with a time, and with one title misspelled on purpose; and as a second list with the titles only.
- A way for the facilitator to revoke Boardtape's token in Music Assistant between tasks 6 and 7 without the tester seeing.
- A phone signed in to the same Home Assistant.
- Screen and voice recording, with consent. A note-taker if possible. A clock.
- The documentation is allowed. Do not offer it. Note every time the tester opens it, what for, and whether it answered.
- Do not explain any of Boardtape's words. If asked what one means, ask back: "What would you expect it to mean?"

### Session plan

| Minutes | Part |
|---|---|
| 0 to 5 | Welcome. "We are testing the product, not you. Say what you are thinking. I may not answer questions until the end." How they listen to live sets today, and what they use Music Assistant for. |
| 5 to 8 | First impression (task 1). |
| 8 to 50 | Tasks 2 to 8. |
| 50 to 60 | Questions afterward. |

### Tasks

The wording avoids the UI's own words on purpose: no library, add, archive, activity, media server, saved, tracklist, chapter, subscription or bookmarklet.

**Task 1. What is this? (3 minutes)**
"A friend told you about something called Boardtape for Home Assistant. Here is its page in the store. Take a minute, then tell me what it does and whether you would put it on your system."

- *Watch for:* which words they repeat and which they skip; their reaction to any label about maturity; whether they open the Documentation tab.
- *Success:* they say, in their own words, that it saves live recordings so that Music Assistant can play them.

**Task 2. Get it running, with one live set in it. (15 minutes)**
"Put it on this Home Assistant, and get this live set (link A) to show up in Music Assistant."

- *Watch for:* a second press of Install; whether they start the guided setup or skip it, and why; whether the Library step's one statement is enough, or they open More options; at the Music Assistant step, whether they understand that two things happen there in one visit; the trip there and back, and what they carry; whether "Connected" and what follows it convinces them; at the first recording step, whether they wait, and what tells them it is done; whether they then find the recording in Music Assistant.
- *Success:* the recording is listed in Music Assistant, and the tester says so without being asked. Record separately: with or without the documentation, minutes taken, and each step at which they paused more than ten seconds.
- *Compare with:* the walk of today's UI on the development VM (four forms saved, two tasks in Music Assistant, nine Boardtape screens).

**Task 3. Play it. (3 minutes)**
"Now play it."

- *Watch for:* where they look first, in Boardtape or in Music Assistant; what they say about it being one long track.
- *Success:* audio from recording A plays from Music Assistant.

**Task 4. Give it its songs. (8 minutes)**
"It plays as one long piece. A friend sent you the list of songs with their times; it is this message. Make it so you can skip from song to song."

- *Watch for:* where they look for this (the last step of setup, the recording's page, Add); which of the four sources they choose, and whether each one's line told them what it needs; whether what was understood from the pasted text matches what they expect; whether the review tells them what will change; whether they know when it has taken effect, and whether they then look in Music Assistant.
- *Success:* Music Assistant shows several tracks for the recording, and the tester can skip to the third.

**Task 5. A list without times. (8 minutes; only on a build with marking times)**
"Here is another list for the same set, but your friend left out the times. Do what you can."

- *Watch for:* whether the headline about missing times is read, and understood; which of the three ways on they choose; in marking, whether "Starts here" is found without help, whether they nudge, and whether they notice the count of tracks left; whether they stop partway, and can say what happens to what they did.
- *Success:* at least five songs have a start time, set by listening, and the tester can say how to finish the rest later.

**Task 6. Fix a mistake. (4 minutes; phone allowed)**
"One song's name is spelled wrong. Fix it so that it shows correctly where you listen."

- *Watch for:* whether they try to fix it in Music Assistant first; whether they find the way in; whether saving is clear; whether they expect the change at once.
- *Success:* the title is corrected in Boardtape, and they can say when Music Assistant will show it.

**Task 7. Something goes wrong. (8 minutes)**
The facilitator has revoked the token. "A friend sent this other link (link B). Save it too." Then, when they are back on the Archive: "Is everything all right with your recordings?"

- *Watch for, B:* whether they notice the failure, where, and how fast; whether they can say why it failed and what they would do; which of the offered ways on they take.
- *Watch for, the token:* whether they see "Needs attention" unprompted; whether the first sentence of the repair tells them what is and is not affected; whether they can get a new token without help the second time; whether "catch up" makes sense to them.
- *Success:* they explain both failures in their own words without the facilitator's help, and Music Assistant is connected again.

**Task 8. Keeping up. (5 minutes; phone allowed)**
"This channel (link C) posts a new set every week. Arrange things so you never have to do this by hand again." Then: "Where would you go to stop it?"

- *Watch for:* whether they find following as a task of its own; whether "how far back" and "how often" are clear, with the numbers they mean; whether the review says what is added now.
- *Success:* the channel is being followed with settings they can describe, and they find where to stop it.

If time runs short, drop task 6, then task 5.

### What to record for each task

Finished alone, finished with the documentation, finished with a hint, or not finished; the time; the first place they looked; every word they stumbled on or asked about; every time they said "I think" or "I guess"; and anything they called by another name than the screen does. That name is a candidate for the screen.

### Questions afterward

1. In your own words, what does Boardtape do? What does it not do?
2. Which part was Boardtape's job and which was Music Assistant's? Draw it if that is easier.
3. Which words on the screens did you not understand, or have to guess? Then show a card with: library, recording, media server, tracklist, chapter, saved, delivered, site, step, needs attention. "Tell me what each one means here."
4. Where were you least sure that something had worked?
5. If a set did not appear in Music Assistant next week, where would you look first?
6. Was there a moment you would have given up if I had not been here? What would you have done instead?
7. What did you expect to be able to do that you could not?
8. Would you use this on your phone? For which parts?
9. Did you open the documentation? Did it answer what you went for?
10. How would you describe this to a friend who has Home Assistant?
11. On a scale of 1 to 5, how sure are you that your recordings are safe in it? What makes you say that?

## Work packages

A rough, ordered list. These are not issues yet: they become issues once the change requests they rest on are decided. A package's number is its place in the order; packages that share a number's first digit and are listed together can run side by side. "Part" refers to [the cut](#the-cut-for-010).

**0. Before any build**

| # | Package | Rests on | Size |
|---|---|---|---|
| 0.1 | The decisions in [For the product owner to decide](#for-the-product-owner-to-decide-in-order), and PRD-0001 revised by the product author for each change request accepted. | | |
| 0.2 | Spike: how audio reaches the signed-in person's browser for marking times. The route, range requests, memory use against PERF-4, and what the security review needs. | B3 | S |
| 0.3 | Spike: what Music Assistant's API allows. Adding a Local files source with a token; asking whether a recording is listed. | B9 | S |
| 0.4 | An ADR for guided flows and Home Assistant's written rules, if decision 3 calls for one; the six new components recorded in `DESIGN.md`. | A1 | S |

**1. The ground everything stands on**

| # | Package | Rests on | Size |
|---|---|---|---|
| 1.1 | The vocabulary, in every string the UI and the server show, with the remaining British spellings and "1 chapters". Tests follow the words. | A4, A3 | M |
| 1.2 | Navigation: Archive, Add, Activity, Settings; Subscriptions as a tab of Archive; Settings grouped; old addresses redirect. | A2 | M |
| 1.3 | The shared parts: step flow, check result, recording steps, task row, problem alert. | 0.4 | M |

**2. The two screens a recording passes through**

| # | Package | Rests on | Size |
|---|---|---|---|
| 2.1 | Add: the link field alone, the other tasks as rows, the preview with title, performer and date to correct, progress in place. | A5, A6, 1.3 | M |
| 2.2 | A recording's page and the Archive list: one status from the last file check and the last delivery; the chapter count; the page in its new order; the cover crop. | A9, 1.3 | M |

**3. The first runs**

| # | Package | Rests on | Size |
|---|---|---|---|
| 3.1 | Setup's state on the server (which steps are done, skipped, dismissed), and Settings > Setup. An installation that already has a library is never shown the first run. | A1, B7 | S to M |
| 3.2 | First run inside Home Assistant: welcome, library, Music Assistant (the token checked in the step, the folder chosen by Boardtape), first recording, done. | 3.1, 2.1, A11 | L |
| 3.3 | First run standalone: the address checked before any form and the log's address corrected, administrator, library, media server, sites when needed, first recording, done. | 3.1, 2.1 | M |
| 3.4 | Connecting a media server after setup: the same step, from Settings > Media servers. Delete no longer asks and then refuses. | 3.2 | S |

**4. Chapters and repairs**

| # | Package | Rests on | Size |
|---|---|---|---|
| 4.1 | The chapters flow: source, get, check, review, done; the bookmarklet's first-time steps; the plain statement when times are missing. | B1, A7, A8, 1.3 | L |
| 4.2 | Paste a list of times and titles. | B2, 4.1 | M |
| 4.3 | Needs attention on the Archive, and three repairs: media server refused or unreachable, with one button for what it missed; download failed, by cause; files missing or changed. | B4, 2.2 | M to L |

**5. Guards, gaps, phone**

| # | Package | Rests on | Size |
|---|---|---|---|
| 5.1 | Move files asks first, with a count and an example. | A13 | S |
| 5.2 | Delete a library, with the choice of what happens to its files. | B5, decision 8 | M |
| 5.3 | Settings > Backups; the Diagnostics verdict agrees with its sections. | B6 | S |
| 5.4 | Phone and accessibility: one-row navigation that scrolls with the page; times are not keyboard stops; lists show 20; the three states that scroll sideways; the non-administrator page styled. | A14 | S to M |
| 5.5 | Subscriptions and import: a first line that says what the task is and a last line that says what happened. Activity: the renamed columns, 20 at a time. | 1.1 | S |

**6. Marking times, the test, and the words outside**

| # | Package | Rests on | Size |
|---|---|---|---|
| 6.1 | Mark the times while you listen: the audio route and the player bar in the chapters flow. | 0.2, 4.1 | L |
| 6.2 | The usability test with someone new, on a build with packages 1 to 5, and its fixes. | | M |
| 6.3 | The words outside the UI, once the screens are still: the Home Assistant app's page and store text (with the app's next release), the documentation site's tutorial and screenshots, the README, the changelog, the three demo videos. | | M |
| 6.4 | The release candidate, and every manual release check on it ([effect on each](#4-what-the-redesign-does-to-the-release-checks-already-run)). | | |

The browser tests and the UI tests name today's screens and words. Each package rewrites the tests of what it changes; none is left for the end.

## Prototypes

Four static pages, built outside `web/` and not merged. They are on the branch [`spike/ux-redesign-prototypes`](https://github.com/Boardtape/boardtape/tree/spike/ux-redesign-prototypes), which shares no history with `main`. To open them, download that branch (Code, then Download ZIP), unpack it, and open `prototypes/index.html` in a browser. Nothing is installed and nothing is sent anywhere.

| Page | Shows | Proposal |
|---|---|---|
| `ha-first-run.html` | First run inside Home Assistant: welcome, library, Music Assistant, first recording, listen. | [Section 4](#4-first-run-inside-home-assistant) |
| `standalone-first-run.html` | First run standalone: reaching setup, administrator, library, media server, sites, first recording, done. | [Section 5](#5-first-run-standalone) |
| `chapters.html` | Giving a recording its chapters from each of four sources, with a tracklist that has no start times, and marking times against a simulated player. | [Section 6.1](#61-give-a-recording-its-chapters) |
| `repair.html` | Needs attention on the Archive, and two repairs: a refused Music Assistant token, and a failed download. | [Section 6.2](#62-fix-something-that-failed) |

What they are and are not:

- Every check, download and connection is simulated. A "Prototype options" panel at the top of each page chooses how each one turns out (token refused, Music Assistant not installed, the folder not found, the download failing) and switches between light and dark.
- They use the product's own tokens and fonts, copied from `web/src/theme` at `9d67b0b`: Home Assistant's look for the pages that run inside it, Boardtape's own for the standalone first run.
- All names, titles and numbers are invented.
- They show structure, order and words. Spacing and visual detail are not final.
- The fields shown for Jellyfin, Plex and Navidrome are placeholders, not instructions for those servers.
- The simulated player makes no sound and runs at forty times real speed.

Each flow was clicked through to its last step by script, in both schemes. Every step of each page was then opened at 1280 px and at 360 px: no script errors, no sideways scrolling, and the body centered on the page. They were not tested with a keyboard only, with a screen reader, or inside Home Assistant's frame.
