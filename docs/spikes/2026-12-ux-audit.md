<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: UX audit of the Home Assistant app and the web UI

- **Date:** 2026-12-25
- **Issue:** [#499](https://github.com/Boardtape/boardtape/issues/499), in [M8](../plans/phase1-implementation-plan.md#m8-hardening-and-release)
- **Informs:** [PRD-0001](../prd/0001-phase1-v0.1.md) UI-1, UI-2, UI-3, UI-6, HA-2, HA-7, SETUP-5, ACT-1, ACT-3, ARC-1, ARC-3, ARC-4, ARC-5, CFG-1 and CFG-11; [ADR-0025](../adr/0025-design-system.md) and [ADR-0026](../adr/0026-following-home-assistant-design.md)
- **Audited:** `main` at `cecee56` (nine commits after `v0.1.0rc2`; the server reports `0.1.0rc3.dev0`), and `Boardtape/home-assistant-app` at `78c0337`
- **Tool:** the Impeccable skill, version 4.13.16 (its detector has 63 rules)

This report changes no UI. Each defect has an issue of its own; the other changes are listed for the product owner to choose from.

## Questions

Issue #499 asks three things of each screen, inside Home Assistant first and standalone second:

1. **Information density.** What does the user need first, what can wait behind a disclosure or a detail page, and what can go? Where do more than a few choices compete?
2. **Intuitiveness.** Can someone new, who does not use a terminal, finish the main tasks without the documentation?
3. **Fit.** Inside Home Assistant, does Boardtape behave as a Home Assistant user expects? Outside it, does it follow established practice for an operating tool?

## Answers

**Density: too much, at one weight, everywhere.** No screen hides anything: none uses a disclosure, and a requirement that says a screen *shows* something has been built as "always, in full". On a phone inside Home Assistant, with nine synthetic sets, Activity is 25 screens long, the chapter editor 15, a performance's page 11 and Diagnostics 11. Every reviewed part failed four to six of the eight checks of cognitive load, apart from a job's page and the standalone first run. Nothing needs to go: each long screen has a short form that keeps every required item on the page, in view or one tap away.

**Intuitiveness: the tasks can be finished, but two of the six need the documentation.** Adding a set, correcting a chapter and subscribing work without it. *First open to first published set* works by following links, through one screen that misleads (FR-1). *Finding why a job failed* works only for a user who thinks to filter, since the list never says why (AC-2, AC-4). *Connecting Music Assistant* needs the documentation: the UI leaves out its first step, and never mentions Music Assistant until the user goes looking in Settings (ST-3, FR-5).

**Fit: the look fits; the words and the first run do not yet.** Inside Home Assistant the UI looks like part of it, in light and dark, and the checks in CI hold the contrast and the targets. What does not fit is vocabulary written for the Compose operator ("container", "sidecar", "import roots", "cron expression", `docker compose`), a first open that asks the user to find the first step, and three rows of tabs on a phone in Settings. Standalone, it follows the practice of an operating tool, with one exception: the masthead holds a fifth of a phone's screen (SH-1).

**Defects:** five, each with a Bug issue in M8: [#520](https://github.com/Boardtape/boardtape/issues/520) (AL-1), [#521](https://github.com/Boardtape/boardtape/issues/521) (IN-2), [#522](https://github.com/Boardtape/boardtape/issues/522) (ED-1), [#523](https://github.com/Boardtape/boardtape/issues/523) (SD-2) and, by the product owner's ruling, [#530](https://github.com/Boardtape/boardtape/issues/530) (ED-2). No finding is P0.

## The changes that would help most

In order. Each keeps every item its requirement lists, unless it is marked **PRD**.

1. **Activity says which set, and why it failed.** Names in place of "Performance 7" and "Library 1" (AC-3); the cause on a failed row (AC-2); "3 failed" above the list (AC-4); a card of two lines with the rest behind a disclosure (AC-1); and on a failed job's page the cause and Retry first (AC-5). This is the change nearest to the product's second principle, *failures explain themselves*.
2. **A performance's page in the order of its use.** Problems under the title, the actions together as buttons, the chapter plan and the files' table closed, the source and the jobs at the foot (PV-1 to PV-8): about three phone screens in place of eleven.
3. **A first run inside Home Assistant that leads.** The empty Archive names three steps: create the library, add a recording, connect Music Assistant (FR-1, AL-2, FR-3, FR-5), and the Music Assistant form names its own three (ST-3, ST-4).
4. **A chapter editor whose Save is always in reach.** A bar at the foot of the window with the count of changes, Save and what the save did (ED-2, ED-3), and one menu a row in place of three buttons (ED-4).
5. **Settings as a grouped index, with verdicts first.** Eight sections in three groups, each with a line that says what it is and how it stands (ST-1, ST-2); Diagnostics begins with its verdict and "Copy the report" (SD-13, SD-14, SD-15); Sources begins with "YouTube is ready" (SD-1); Plugins says most people never need it (SD-7).
6. **Lists on a phone that show the list.** The Archive's filters behind one disclosure and a card of four lines (AL-3, AL-4), and the same pattern for Activity's filters (AC-12).

All six rest on one decision that should be made first: **one disclosure pattern for each design** (TA-1), so that the screens do not each invent one.

## Proposed structures

A structure is an order, not a drawing. Each says what stays in view and what moves one tap away.

### Activity list

Within ACT-1:

1. The live notice, a count of failed jobs that sets the filter, and one Filter control.
2. A row: the operation and the set's title, as the link to the job; the status, with its note (the cause when it failed, "Waits for ...", the next attempt); the stage and progress only while it runs; one time.
3. Behind the row's disclosure: library, attempts, queued, started, last updated, the job's number.

**PRD**, a revision of ACT-1: one row for each recording ("*title*: publishing, step 6 of 7", or "Failed at Download: *cause*"), with its steps behind a disclosure, each linked to its job. Jobs with no recording (a subscription's check, a notification, a library's check) stay rows of their own. Nine sets are then nine rows, not 63.

### A job's page

1. Title: the operation and the set, with the status.
2. If it failed: "Why it failed" (message, hint, whether a retry can help), then Retry. If it waits: what for, then Cancel. If it runs: stage and progress, then Cancel.
3. The facts: target, library, attempts, times.
4. The log.
5. "Technical details", closed: the error code, the worker, the note on redaction.

### The Archive list

1. **Empty, nothing filtered:** see [First run inside Home Assistant](#first-run-inside-home-assistant). No filters, no table.
2. **Phone:** the search field; "Filters", closed, saying what is set; the caption with a count; cards (title; state; "performer · date · duration"; "library · added"); "Show more performances".
3. **Desktop:** as today, with the filters on one row and the columns Title, Performer, Performed, Duration, State, Library, Added (the date alone).

### Performance page

1. The title, with "Back to the Archive" above it.
2. "Needs your attention", when there is a problem, each with its repair or a link to where it is repaired.
3. A summary: the cover, the state with the count of problems, performer, date, duration, library.
4. The actions as buttons: **Edit the chapters**, Edit the details, Replace the artwork. The last two open their forms in place.
5. Tracklists, with "Make active" and a button "Attach a tracklist".
6. The chapter plan, closed, with its count. Rows left out of the plan stay in view.
7. Publication: a line for the files and one for each player; Check the files; Republish. The files' table is closed unless a file is not as published.
8. "History and source", closed: source, identifier, address, how it was added, the latest jobs, added, last changed.
9. Delete.

On a desktop the order is the same; the summary and the actions share a band, and the chapter plan may be open.

### Chapter editor page

1. The link back, the heading, and one sentence: "Saving keeps the original tracklist, makes your edit the active one and publishes the set again."
2. The rows, headed "22 rows: 22 chapters, 0 merged, 0 skipped".
   - Desktop row: number, timecode, artist, title (the widest), its place in the plan, a "More" menu. Four stops for the Tab key, not six.
   - Phone card: "15 · Chapter 15 from 39:27" with the menu at its right; timecode and artist on one line; the title at full width. About 190 pixels a card, not 356.
3. "Add a row".
4. The chapter plan's table, closed unless a row is merged or skipped.
5. A bar fixed to the foot of the window: the count of changes and of errors, "Save and publish again", "Discard changes", and what the save did.

### Ingest

1. With two or more libraries: one choice for the screen, remembered. With one, the line "Library: *name*", as today.
2. **Add from an address:** the address and Preview. In the preview, one primary action; Subscribe is secondary and opens the schedules and "How far back", with the cron expression and the title filter each behind a disclosure.
3. **Attach a tracklist**, in view when the screen opens (ING-1): "For: *performance*" when one is chosen, a link to the bookmarklet, the file and the paste box; after a read, the summary, the buttons, then the rows.
4. **Import files from a folder**, closed.

### First run inside Home Assistant

No wizard and no gate: the empty Archive carries the steps.

1. **The Archive with no library**, headed "Set up Boardtape":
   1. "Create a library", a primary button to a form of Name and Folder, with `/media/boardtape` filled in and "More options" for Layout and Genre.
   2. "Add a recording", a link to Ingest, muted until there is a library.
   3. "Connect Music Assistant", a link to Settings, Players, marked as optional.

   The filters are hidden, and "Already have recordings? Import them" opens the text on importing.
2. **After the library is created:** Ingest, with "Created *name*." as its status.
3. **The Archive with a library and no player:** the list, and one line for step 3 that can be dismissed.

ARC-2's offer of Ingest and its explanation of importing both stay on the page. HA-3 already speaks of "the first-library step" inside Home Assistant, and ADR-0023 decision 17 rules out only the setup token and its routes, so this reads as within the accepted requirements. A step that blocks the screens until it is done would be new: SETUP-5 is for outside Home Assistant. The product owner [confirmed that reading](#what-the-product-owner-chose).

### Settings navigation

`settings`, with nothing after it, becomes an index; today it shows Libraries. Inside Home Assistant that is the pattern of its own Settings: rows with a title and a line, each opening a page with a link back.

1. **Where sets go**
   - Libraries: "Folders Boardtape publishes to", and "2 libraries".
   - Players: "Tells Music Assistant or your media server to rescan", and its state, as a warning when no library source is chosen.
2. **Where sets come from**
   - Sources: "YouTube and its sign-in".
   - Subscriptions: "Playlists and channels checked on a schedule".
   - Bookmarklet: "Send a 1001tracklists tracklist to Boardtape".
3. **System**
   - Security, Plugins, Diagnostics.

At 360 pixels the index is the page, and a section shows one link back in place of two rows of tabs. From about 900 pixels the same list stands beside the section. Every section of CFG-1 keeps its name, its page and its address (UI-5).

### Sources, Plugins, Security and Diagnostics

- **Sources:** "YouTube", a verdict and one sentence, and Enabled; "Update yt-dlp now" with its reason above it; then, closed, "What it downloads with" (CFG-8's six parts, open when one is not well), "Cookies" (CFG-9's notice in full) and "Advanced".
- **Plugins:** a sentence that most people never need the page; "What is set up", grouped as Sources, Libraries and Players, with one status a row, "Check all" and Edit; then, closed, "What can be added".
- **Security inside Home Assistant:** "Home Assistant signs you in."; "Opening Boardtape without Home Assistant: off" with what it is for; API keys, closed when there are none; the audit log, closed, one line an entry.
- **Diagnostics:** the verdict, when it was made, "Check again" and "Copy the report"; problems and warnings, each with its hint; the six groups, closed, each with a count; boot-time settings, closed.

## Method

1. **The instance.** A real `boardtape serve` at the audited commit, started by the browser tests' harness, with the UI built from `web/`. It was filled through the API with synthetic data only: two libraries, a stand-in source with ten recordings of 22 to 74 minutes (one of them unavailable), seven published sets (one with a tracklist of 22 rows, one with a title of 150 characters), a Music Assistant player whose server does not answer, and running, waiting, failed and warned jobs. A second instance was empty, and a third was fresh, for the setup wizard and sign-in.
2. **The captures.** 314 pictures of the drawn pages, each at its full length: every screen inside the harness's stand-in for Home Assistant in its default light and dark themes, and standalone in light and dark, at 1280 and at 360 pixels. They cover the four screens, a job's page in three states, a performance's page, the chapter editor, Settings' eight sections and its forms, the empty screens, the wizard, sign-in, and these states on the way: a preview, a known recording, a channel, the subscribe form, the fewer-chapters question, an unreadable tracklist, a bad address, the delete dialog, the details form, a search that matches nothing and a form's errors. Each capture was measured for its height, words, buttons, links and fields. The capture script and the pictures are not in the repository.
3. **`critique`,** eight times, each by a reviewer that saw only its own part, the captures, the source, `PRODUCT.md`, `DESIGN.md` and Impeccable's rubric: Ingest; Activity; the Archive list and the shell; a performance's page; the chapter editor; Settings in two halves; and first run with the app's own pages. Each scored Nielsen's ten heuristics from 0 to 4, ran the eight checks of cognitive load, and walked the tasks as the users of `PRODUCT.md` and as Impeccable's first-timer, distracted phone user, accessibility-dependent user and power user. The `distill`, `layout`, `clarify` and `onboard` playbooks were read as lenses, and applied to nothing.
4. **The detector,** by a ninth reviewer that saw no critique: `impeccable detect` over `web/src` and `web/index.html`, with and without the project's configuration, and a search of the source for what it does not look for.
5. **`audit`,** once over `web/`: the detector's result, the captures' measurements, the build's sizes and the running UI.
6. **In the running UI:** the stops for the Tab key on Activity, the empty table at 360 pixels, and whether Impeccable's overlay loads.
7. **On a real Home Assistant:** the installed app on the development VM, as [below](#on-a-real-home-assistant).
8. **Checking.** Every finding a reviewer made was read again against the source before it went into this report, and each defect was confirmed there or in the running UI. The findings' severities and kinds are this report's, not always the reviewer's.

What differs from the skill's own procedure: its reports were not saved under `.impeccable/` and nothing was sent to an Impeccable account (none is signed in); and its closing questions to the user are replaced by [the choices below](#for-the-product-owner-to-choose).

## Scores

Heuristics are out of 40: 36 and over is excellent, 28 to 35 good, 20 to 27 acceptable, 12 to 19 poor. Cognitive load counts the failed checks of eight: none or one is low, two or three moderate, four or more high.

| Part | Heuristics | Cognitive load | Weakest heuristics |
|---|---|---|---|
| Ingest | 24 | 6 | Words, consistency, recall, efficiency, minimalism, help (2 each) |
| Activity, the list | 17 | 6 | Words, recall, efficiency, minimalism, recovery, help (1 each) |
| Activity, a job's page | 24 | 3 | Help (1) |
| The Archive list | 22 | 4 | Minimalism (1) |
| The shell | 24 | 1 | Words, consistency, efficiency, minimalism, recovery, help (2 each) |
| A performance's page | 21 | 6 | Efficiency, minimalism (1 each) |
| The chapter editor | 23 | 6 | Efficiency, minimalism (1 each) |
| First run, inside Home Assistant | 22 | 4 | Help (1) |
| First run, standalone | 27 | 2 | Words, efficiency, help (2 each) |
| Settings' navigation | 24 | 6 | Help (1) |
| Libraries, Players, Subscriptions, Bookmarklet | 24 | 6 | Words, consistency, recall, efficiency, minimalism, help (2 each) |
| Sources | 20 | 6 | Words, minimalism (1 each) |
| Plugins | 20 | 6 | Words, minimalism (1 each) |
| Security | 25 | 6 | Words, recall, efficiency, minimalism, help (2 each) |
| Diagnostics | 18 of 36 | 6 | Words, minimalism (1 each); error prevention does not apply to a page that changes nothing |

Settings' two halves were each given one count of cognitive load. The technical audit scored 17 of 20: see [Technical audit](#technical-audit).

Lengths on a phone inside Home Assistant, in screens of 780 pixels, with the audited data: Activity 25.1; the chapter editor 15.4; a performance's page 10.9; Diagnostics 10.6; Security 5.6; Sources 4.4; Plugins 4.4; the Archive 3.3; a player's page 2.8; a library's page 2.5; a failed job 2.2; Ingest 1.7.

What works, and should be kept through any change:

- Confirmations say exactly what happens to files, and the focus starts on Cancel (UI-6).
- Errors are specific, on their field, with the server's hint, and the editor's are the best of them: "This is earlier than row 12, at 31:00."
- With one library nothing asks for one, and inside Home Assistant the first library's folder is filled in.
- The live notice in Activity says what is known and never shows a dropped connection as a failure.
- Nothing scrolls sideways at 360 pixels, long titles and paths wrap in full, and the state is always a word beside its colour.
- Security inside Home Assistant leaves out what does not apply there.

## What was not checked

- **Most of a real Home Assistant.** The [walk on the development VM](#on-a-real-home-assistant) read the screens of an installed app that was already set up, and changed nothing. Not seen there, therefore: the first open after an install, the first library's form with its folder filled in, "Found Music Assistant in this Home Assistant", adding a recording from YouTube, a failed job, and Sources with the sidecar stopped. The installed app was `0.1.0rc2`, nine commits older than the audited `main`.
- **A phone.** 360 pixels is a narrow desktop window. The keypad of ED-1, touch, the companion app and whether a bookmarklet can be installed on a phone at all (ST-12) were not tried.
- **Firefox and Safari.** The captures are Chromium's.
- **A screen reader.** Roles and names were read in the source.
- **States with no capture,** judged from the source: loading; the unavailable and signed-out pages; a performance in the trash, with files missing or changed, a path conflict or storage that cannot be reached; a subscription in the list; the own port turned on; a failing diagnostics check; a job of the pipeline that failed for a set; the scan of an import folder; Ingest's "Added" and "Subscribed".
- **Home Assistant themes other than its default** light and dark, which the browser tests cover for contrast.
- **Contrast and target sizes** were not measured again: the browser tests measure both on every screen, and passed at the audited commit in CI.
- **Recordings of real length and real sources.** The recordings are generated tones, and the source is the tests' stand-in, so YouTube's own messages were not seen.
- **How fast long lists draw** on a slow phone.
- **The detector's rules for a drawn page,** and its overlay: see [Technical audit](#technical-audit).

## On a real Home Assistant

The development VM: Home Assistant 2026.12.2 with the Boardtape app at `0.1.0rc2` and Music Assistant, in Chromium, dark theme, at the pane's width and at 375 pixels. The app was already set up, with one library, a Music Assistant player and two sets; one of the sets is not synthetic, so no picture was kept and it is not named here. Every screen was read, and nothing was saved, added or sent.

What it confirmed:

- **The fit.** Under Home Assistant's own toolbar (40 pixels) Boardtape reads as part of it. Nothing scrolls sideways at 375 pixels.
- **SH-2 and ST-1.** On a phone "Signed in through Home Assistant" is the first line, above the switcher, and Settings has three rows of tabs; the section's own heading starts about 360 pixels down a screen of 812.
- **SD-2,** in part: with the sidecar running and marked OK at `http://127.0.0.1:4416`, the address field still says "In the Compose stack: http://pot:4416".
- **SD-13.** "Every check passed" stands above three plugin instances marked "Not known", on an installation that has published two sets and notified Music Assistant.
- **SD-11.** Security opens with the own port's password form while the port is off.
- **SD-12, AC-3.** The audit log says "Plugin instance 3" and "Library 1"; Activity says "Performance 2" and "Library 1", and has 22 rows for two sets.
- **SD-15.** The boot-time settings are more than 20 rows, among them `development.fake_jobs`.
- **ST-3,** from the other side: with the "Local files" source for Boardtape's folder already added in Music Assistant, the list of library sources is clear, and names the folders in each. A user without that source would see a list that lacks it and no word on adding it.

What it added:

- **ED-13:** leaving the editor through Home Assistant loses unsaved rows without a question. It was tried by sending Home Assistant's own router to another panel, as its sidebar does, not by a tap on the sidebar.
- The editor showed a tracklist from a CUE sheet with its times read as hours ("00:30:00" for 0:30) and an error on a row nobody had edited. That is the defect fixed on `main` in #494, after `0.1.0rc2`; it is not a finding of this audit.

Not seen: see [What was not checked](#what-was-not-checked).

## For the product owner to choose

Each improvement can be taken before `0.1.0`, later, or not at all. The grouping is a suggestion.

**Small, and worth taking before `0.1.0`:** changes of words, links and order within a screen, with no new structure.

- Activity: AC-2, AC-3, AC-4 (the count), AC-6, AC-9, AC-10.
- A performance's page: PV-2, PV-3, PV-4, PV-9, PV-13.
- First run: FR-1, FR-2, FR-4, FR-5, FR-6, FR-8, and the app's pages HP-1 to HP-4.
- Ingest: IN-1, IN-4, IN-5, IN-6, IN-8, IN-9, IN-10, IN-12, IN-14, IN-16.
- Settings: ST-3, ST-4, ST-5, ST-6, ST-8, ST-13, SD-1, SD-11, SD-13, SD-14.
- The chapter editor: ED-2, ED-10. The shell: SH-2.

**Larger, and still within the accepted requirements:** new structure, which needs the disclosure pattern of TA-1 first.

- AC-1 (the card), AC-5, AC-11, AC-12; AL-2, AL-3, AL-4; PV-1, PV-5 to PV-8, PV-10; ED-3, ED-4, ED-5, ED-6, ED-8, ED-9; FR-3; IN-3, IN-7, IN-11, IN-15; ST-1, ST-7, ST-9, ST-12; SD-3, SD-7, SD-12, SD-15, SD-16; SH-1; TA-2.

**These change what users can observe beyond an accepted requirement, and need a PRD revision or a ruling first:**

| Finding | What would change | Touches |
|---|---|---|
| AC-1, in full | One row in Activity for each recording, not for each job | ACT-1 |
| AC-4, in full | Failed jobs kept above the rest | ACT-1, "newest first" |
| SH-4 | "Ingest" becomes "Add" | PD-2 |
| ST-2 | Another word for "player" | PLY-1 and the PRD's terms |
| SH-3 | "Signed in through Home Assistant" leaves the shell | ADR-0023 decision 17 |
| ED-11, ED-13 | The editor keeps a draft in the browser, which is also the one remedy for leaving through Home Assistant's sidebar | SET-5; what is stored in the browser |
| FR-7 | The wizard ends on Ingest | SETUP-5 and browser check S1 |
| ST-10 | Moving a library's files asks first | UI-6's reading of "destructive" |
| SD-9 | A plugin's schema says which field depends on which | The SDK |
| AC-7, AL-6, IN-5 | A job carries its address, a list its total, a preview its channel's name | The API |

**Everything else** is P3 or P2 polish, for whenever its screen is next changed.

### What the product owner chose

On 2026-12-25, in [a comment on the pull request](https://github.com/Boardtape/boardtape/pull/524#issuecomment-8079186280):

- **ED-2 is a defect:** "A failed save that is reported out of sight of the Save button breaks 'failures explain themselves'." It is [#530](https://github.com/Boardtape/boardtape/issues/530).
- **For `0.1.0`,** as issues in M8:

  | Findings | Issue |
  |---|---|
  | AC-2, AC-3, and AC-4's count alone | [#531](https://github.com/Boardtape/boardtape/issues/531) |
  | FR-1, AL-2, FR-5 | [#533](https://github.com/Boardtape/boardtape/issues/533) |
  | ST-3, ST-4, ST-5 | [#534](https://github.com/Boardtape/boardtape/issues/534) |
  | SD-13, as far as it needs no change to CFG-10, and SD-14 | [#535](https://github.com/Boardtape/boardtape/issues/535) |
  | SH-2 | [#536](https://github.com/Boardtape/boardtape/issues/536) |

- **Everything else waits until after `0.1.0`,** the structural changes among them, and TA-1 comes before any of those.
- **First run inside Home Assistant:** the reading above is confirmed, "provided nothing blocks the screens until a step is done".
- **PRD revisions:** a change request for ACT-1 now, [#537](https://github.com/Boardtape/boardtape/issues/537); none yet for the other nine, ED-13 among them.
- **ED-1** ([#522](https://github.com/Boardtape/boardtape/issues/522)): the owner will try the field on a phone.

## Rejected findings

What the skill or a reviewer advised, and why it is not recommended.

| Advice | Why not |
|---|---|
| Tabs for Ingest's three forms, or closing the tracklist area | ING-1: the address field, the file drop and the paste box are in view when the screen opens |
| Add on paste, with no preview | ING-1, ING-3 |
| Hide a read tracklist's rows behind a disclosure | ING-8: every row is shown |
| Drop columns from Activity's list | ACT-1 lists them; they move behind a disclosure |
| Hide the error code, since codes are not for users | ACT-3 requires it, and the troubleshooting page is ordered by it |
| Times as "3 hours ago" alone | UI-7: the time and its zone |
| Leave the chapter plan off a performance's page, since the editor shows it | ARC-3 |
| Leave out the source identifier, each file's status or the latest jobs | ARC-3 |
| Show "Needs attention" as the state when only a notification failed | PLY-2: a failed notification never changes the publication's state |
| One overflow menu for a performance's actions | It hides ARC-4's actions in a tool of short visits |
| Undo in place of the delete confirmation | UI-6 |
| Validate the editor's fields on leaving them, not while typing | SET-5 |
| Icons alone for the editor's row actions | They fail a first-time user; a menu with words reduces as much |
| A view mode and an edit mode in the editor | SET-4: the rows are editable fields |
| An audio scrubber in the editor | PRD-0001 accepts that v0.1 has no audio preview |
| A setup wizard or an account step inside Home Assistant | ADR-0023 decision 17, HA-8 |
| Show or resend the setup token in the UI | SETUP-2 |
| A sample set in the empty Archive | No requirement asks for it; new scope |
| A product tour | Not the manner of an operating tool, nor of Home Assistant's panels |
| Hide Library, Duration or Added on a phone's card | ARC-1 |
| Cut long titles to one line | ARC-6: the full value is shown |
| A bottom tab bar or icons for the four screens inside Home Assistant | HA-7: "a compact screen switcher"; four words fit at 360 pixels |
| Open on Ingest while the Archive is empty | Browser check S1: a new user reaches the empty Archive |
| Merge Sources and Subscriptions, or move Subscriptions out of Settings | CFG-1 |
| Take the template out of the library's form | PUB-6 |
| Drop "the path inside the container" | LIB-3 |
| Leave boot-time settings out inside Home Assistant | CFG-2 |
| Shorten the cookie notice | CFG-9: shown in full |
| Take the tools' versions out of Diagnostics, since Sources has them | CFG-8 and CFG-10 each require them |
| The detector's three "overused font" hits on Roboto | ADR-0026 decision 5: Home Assistant's own typeface; already set aside in `web/.impeccable/config.json` |
| A look of Boardtape's own inside Home Assistant | ADR-0026. No reviewer advised it. |

Also set aside: a reviewer's reading of the own port's "set your username and password first" as a defect. It is a wrong word in one case, and is part of SD-11.

## Requirements that look wrong

For the product owner. Each needs a change request before anything is built against it.

- **ACT-1** asks for a row for each job, with ten items. Since one recording became seven jobs, that makes the list hard to read on a phone, and it names no cause of failure. It could allow a row for each recording and ask for the cause in the list.
- **CFG-10 with CLI-7.** The overall result leaves out a plugin whose health is "not known", so "Every check passed" is true by the rule and reads as false above five rows that say "Not known". Either a result such as "passed; 5 not checked", or a check of each instance when the server starts.
- **PD-2** fixes "Ingest" as a screen's name for users who do not use the word.
- **ARC-2** asks the empty Archive to explain `import-dir`. Inside Home Assistant there is no shell, and the text that stands in for it puts a paragraph for the experienced on a new user's first screen. "Says that files can be imported, and where" would allow one line.
- **ING-2** asks for the canonical address in every case; for most addresses it repeats what was pasted.
- **CFG-1** names Plugins beside Sources and Players, which builds SD-7's repetition into the navigation, and puts Subscriptions, which are worked with, among settings.
- **The word "player"** (PLY-1 and after) means a speaker in Music Assistant.
- **ADR-0023 decision 17** puts "Signed in through Home Assistant" in the shell, on every screen.

## Findings

Every finding has an identifier, a severity and a kind.

- **Severity:** P0 stops a task; P1 causes real difficulty, and should be fixed before release; P2 is an annoyance with a way round; P3 is polish.
- **Design:** *both*, *Home Assistant* or *standalone*. Structure and wording are the same in both, so most findings are *both*.
- **Kind:** a **defect** breaks an accepted requirement or documented behaviour, or stops a task, and has a Bug issue. An **improvement** does not. An improvement marked **PRD** changes what users can observe beyond an accepted requirement, so it needs a PRD revision first.
- **Evidence** names the source file and line at the audited commit, under `web/src/` unless it says otherwise. The captures behind each finding are described in [Method](#method).

### Ingest

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| IN-1 | P1 | both | With two or more libraries, none is chosen or remembered: every visit starts at "Choose a library", and Preview without one only shows a message. The draft that holds the choice is removed whenever the address is empty. `routes/ingest/draft.ts:45`, `IngestScreen.tsx:187-192`, `lib/LibraryPicker.tsx:56` | Remember the library used last, in the browser, and choose it. | LIB-4 says nothing of two or more | improvement |
| IN-2 | P1 | both | "Choose the library to add it to." is a paragraph of its own. It is not tied to the select (no `aria-describedby`, no `aria-invalid`) and the select does not take the focus. `IngestScreen.tsx:187`, `:275-279`; `lib/LibraryPicker.tsx` has no error | Give the picker an error, wired as `FormField` wires one, and focus the select. | UI-3: "form errors are tied to their fields" | **defect**, [#521](https://github.com/Boardtape/boardtape/issues/521) |
| IN-3 | P2 | both | Three library pickers that do not know of each other: the address form, "Library for the tracklist" and the folder import each ask. `IngestScreen.tsx:268`, `TracklistForm.tsx:449-455`, `ImportForm.tsx:41` | One library choice for the screen, shared by all three. | LIB-4 | improvement |
| IN-4 | P2 | both | Opened from a performance's "Attach a tracklist", the screen looks the same as plain Ingest. The performance is named only once a tracklist has been read, and the page opens at "Add from an address". `TracklistForm.tsx:131-133`, `:528-553` | Say "For: *title*" under "Attach a tracklist" at once, and open the page there. | ARC-4, ING-9 | improvement |
| IN-5 | P2 | both | The subscribe form is headed "Subscribe to *library*", which reads as the thing subscribed to. The channel or playlist is not named. `SubscribeForm.tsx:163-166` | "Subscribe: new recordings go to *library*". Naming the channel needs it in the preview's data. | ING-4, SUB-1 | improvement |
| IN-6 | P2 | both | With the subscribe form open there are two primary buttons: "Add 1 recording to ..." above, "Subscribe" below. `IngestScreen.tsx:432`, `SubscribeForm.tsx:262` | While the form is open, the Add button is not primary. | ING-4 | improvement |
| IN-7 | P2 | both | The subscribe form shows ten radio buttons in three groups at equal weight, among them "On a cron expression" and a title filter: about 1,100 pixels on a phone. `SubscribeForm.tsx:169-241` | Keep the three schedules and "How far back" open. Put the cron expression behind "Custom schedule" and the title filter behind a disclosure that says "Add every new item". | SUB-1, SUB-2, SUB-7: all stay offered | improvement |
| IN-8 | P2 | both | Nothing says that a channel or playlist can be subscribed to until one has been previewed. The hint is "The address of a recording, a playlist or a channel." `IngestScreen.tsx:259` | "A recording, or a playlist or channel to add once or subscribe to." | ING-4 | improvement |
| IN-9 | P2 | both | An address no source recognises is refused twice, in the same words: under the field and in the line below it. The hint lists plugin identifiers: "fake (item, playlist, channel); youtube (...)". `IngestScreen.tsx:185-186`, `:345-350` | Say it once, as the field's error, with the sources' names. | ING-2 | improvement |
| IN-10 | P2 | both | For a recording already in the library the preview says "Already, as *link*", and the primary button still reads "Add to *library*". `IngestScreen.tsx:432-433`, `:449-456` | Make "Open it in the Archive" the primary action. | ING-3, ING-12 | improvement |
| IN-11 | P2 | both | A read tracklist's rows are cards of seven lines on a phone, empty "No." and "Warnings" included, and the buttons that confirm come after all of them: for 22 rows, several screens down. `TracklistForm.tsx:756-777`, `:801-807` | Above the rows: "22 rows: 22 chapters, 0 merged, 0 skipped", the performance and the buttons. Leave empty cells out of a card. | ING-8: every row stays shown | improvement |
| IN-12 | P2 | both | "Clear my choice" and "Choose another performance" stand one above the other and do nearly the same. `TracklistForm.tsx:866-879` | One button, "Change the performance". | ING-9 | improvement |
| IN-13 | P2 | both | The file field always reads "No file chosen", because it is emptied after each read. `TracklistForm.tsx:481` | Show the name of the file that was read. | ING-1 | improvement |
| IN-14 | P2 | both | "A tracklist from the Boardtape bookmarklet" does not link to where the bookmarklet is made. `TracklistForm.tsx:435-438` | Add "Make the bookmarklet in Settings". | HA-11 | improvement |
| IN-15 | P2 | both | "Import files from a folder" is always open, though it is used once or never. Its text speaks of "yt-dlp", "import roots" and "the Samba share app". `ImportForm.tsx:112-130` | Close it under its heading. Call the button "Look in the share folder" inside Home Assistant. | ING-15 (Should) | improvement |
| IN-16 | P2 | both | With no library, the screen says "There is no library to add recordings to yet." and gives a plain link "Create a library". It does not say what a library is. Settings calls the same step "Create the first library". `IngestScreen.tsx:241`, `:320-330` | "Boardtape needs a library, the folder it publishes to, before it can add a recording." with a primary button "Create the first library". | CFG-11 | improvement |
| IN-17 | P3 | both | Words: "Canonical address" repeats what was pasted; "*name* (fake) recognises ..." shows a plugin's identifier; "At most 2 MiB"; *set*, *performance* and *recording* for one thing in one flow. `IngestScreen.tsx:357-363`, `TracklistForm.tsx:471` | "Saved as:", the source's name alone, "2 MB", and one noun for one thing. | ING-2 | improvement |
| IN-18 | P3 | both | In the successful preview, "Succeeded · The preview is ready. · The preview in Activity" and a "Library" row repeat what the button says. `IngestScreen.tsx:398-401`, `:485` | Show the status line only while the preview runs or when it failed. | ING-3 | improvement |

### Activity

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| AC-1 | P1 | both | One recording makes seven rows (Add recording, Preview address, Download, Read audio, Plan files, Make files, Publish). On a phone each is a card of eleven lines, about 380 pixels high, so the first page of 50 jobs is about 19,000 pixels: 24 phone screens, and 3.4 screens for one set. `routes/activity/ActivityScreen.tsx:206-223`, `calls.ts:24` | Within ACT-1: two lines a card (operation and the set's title; status, with stage and progress only while it runs), and the library, attempts and three times behind a disclosure on the row. The fuller change is one row for each recording, with its steps behind a disclosure; that changes ACT-1. See [the proposed structure](#activity-list). | ACT-1, UI-2 | improvement; one row for each recording is **PRD** |
| AC-2 | P1 | both | A failed row does not say why. The list's data already holds the error (`jobs.ts:202`), and only the word "Failed" is drawn. Three failed rows with no target differ only in their operation. `ActivityScreen.tsx:186-204` | Under a failed status, the error's message on one line, and whether a retry can help. | ACT-1, product principle 2 | improvement |
| AC-3 | P1 | both | The target reads "Performance 7" and the library "Library 1", in the list, the library filter and a job's page. Both have names everywhere else. A comment says libraries have no names until M4; they have had them since. `jobs.ts:209-223`, `ActivityScreen.tsx:119-120`, `:172` | Show the performance's title and the library's name, and the number only when the performance is gone. | ACT-1 | improvement |
| AC-4 | P1 | both | Failures do not stand out. The list opens on every status, a failure is one word in the fifth of eleven columns, and it scrolls away under later successes: in the audited archive a failed notification was the 47th row. `jobs.ts:91`, `ActivityScreen.tsx:42` | Above the list, "3 failed" as a link that sets the filter. A group of failed jobs kept above the rest would change "newest first". | ACT-1, ACT-2 | improvement; a pinned group is **PRD** |
| AC-5 | P1 | both | For a failed job on a phone, eleven facts come first. "Why it failed" starts at about 895 pixels and Retry at about 1,220, on a screen of 780. `JobView.tsx:186-254` | For a failed job: status, "Why it failed", Retry, then the facts. See [the proposed structure](#a-jobs-page). | ACT-3, ACT-6 | improvement |
| AC-6 | P2 | both | A job's page is headed "Job 54". The operation and the set are among the facts below. `ActivityScreen.tsx:53` | "Download: *set's title*", with the job's number beside it. | ACT-3 | improvement |
| AC-7 | P2 | both | A failed "Preview address" has no target and does not show the address that was pasted, so hours later the user cannot tell which address failed. `api/schema.d.ts:2707-2760` | Show the address on the job, which needs it in the job's data. | ACT-1, ACT-3 | improvement |
| AC-8 | P2 | both | Stage is the server's own word: "probe", "render", "plan", "metadata". For a pipeline's job it repeats the operation in jargon ("Make files", "render"). `jobs.ts:179-182`, `ActivityScreen.tsx:212` | Name the stages in words, and show one only while a job runs or where it differs from the operation. | ACT-1 | improvement |
| AC-9 | P2 | both | A failed job shows a full meter and "100%, 2 of 2". `format.tsx:18-27` | Draw the meter only while the job runs. | ACT-1 | improvement |
| AC-10 | P2 | both | Retry is an ordinary button directly under "A retry is unlikely to help until the cause is dealt with." A hint that names "Settings, Sources" is text, not a link, and nothing links to the troubleshooting page. `JobView.tsx:248`, `:330-338` | "Retry anyway" when a retry is unlikely to help; link the hint's place, and "What this code means" to the troubleshooting page. | ACT-3, ACT-6 | improvement |
| AC-11 | P2 | both | Every time is a stop for the Tab key and is written to the second, with its date. A page of 50 jobs has 244 stops, 149 of them times (measured in the running UI). On a desktop each time wraps to two lines, and most rows show the same second three times. `components/Time.tsx:86`, `lib/time.ts:7`, `ActivityScreen.tsx:220-222` | In a list, one time in a short form, with the other two behind the row's disclosure. See also [TA-2](#technical-audit). | ACT-1, UI-7 | improvement |
| AC-12 | P2 | both | Six status checkboxes, a hint and a select take about 250 pixels above the first job on a phone. "Cancelling" is a passing state. `ActivityScreen.tsx:142-182` | On a phone, one "Filter" disclosure that says what is set; or "All, In progress, Failed" with the six behind "More". | ACT-2 | improvement |
| AC-13 | P3 | both | "Worker: *host*:47152" and the sentence on redaction above every log mean nothing to the launch user. `JobView.tsx:215`, `:258-261` | Move both to "Technical details", with the error code. | ACT-3: the code stays on the page | improvement |

### The Archive list

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| AL-1 | P1 | both | At 360 pixels the message of an empty table is squeezed into the label column, about 100 pixels wide: "The archive is empty." and its two paragraphs run to 28 lines, and Activity's sentence is split over three cells. In a stacked table `.data-table td { display: grid }` outranks `.data-table-empty { display: block }`. It is the first screen a new user sees on a phone, and it affects every table's empty state. Measured in the running UI: the cell is a grid of 102 and 182 pixels. `styles.css:532-534`, `:552`; `components/DataTable.tsx:46` | Give the empty cell the table's full width in a stacked table. | UI-2, ARC-2, ACT-2 | **defect**, [#520](https://github.com/Boardtape/boardtape/issues/520) |
| AL-2 | P1 | both | A new install opens on search, six state checkboxes and a sort, over nothing. The one next step is a link in muted text inside a table cell, under seven column heads on a desktop. `routes/archive/ArchiveScreen.tsx:126-145`, `:181-205` | While the archive is empty and nothing is filtered: no filters and no table. See [First run](#first-run-inside-home-assistant). | ARC-2: Ingest is still offered and importing still explained | improvement |
| AL-3 | P1 | both | On a phone the filters push the list off the first screen. Inside Home Assistant the first card starts at about 575 pixels of 780; standalone at about 750. `ArchiveScreen.tsx:234-285`, `archive.css:13` | Below 40rem, keep the search field, and put State, Library and Sort behind one "Filters" disclosure that says what is set. | ARC-1: every filter stays | improvement |
| AL-4 | P1 | both | A phone card is seven lines of label and value at equal weight, 240 to 390 pixels high, with "Title" printed beside the title and the state fifth. Seven sets are 2,539 pixels; a page of 50 is about 14,000. `ArchiveScreen.tsx:307-319`, `styles.css:532-550` | The title as the card's heading; then the state; then "performer · date · duration"; then, muted, "library · added". | ARC-1: all six items stay | improvement |
| AL-5 | P2 | both | Six unticked boxes mean "all but Deleted", which only the hint "None chosen shows every state but Deleted." says. Three of the six are passing states. `ArchiveScreen.tsx:246-261` | "Shows everything except deleted performances unless you choose states." Put Needs attention, Published and Deleted first. | ARC-1 | improvement |
| AL-6 | P2 | both | Nothing says how many performances there are, or how many match. `ArchiveScreen.tsx:150-162` | A count in the caption. A total needs the list's answer to carry one. | ARC-1 | improvement |
| AL-7 | P2 | both | The columns "Date" and "Added" stand side by side; the sort calls them "Date performed" and "Date added". "Added" shows seconds, so both wrap to two lines on a desktop. `ArchiveScreen.tsx:40-42`, `:314`, `:318` | "Performed" for the first. In a list, the date alone, with the full time in the hint the time already has. | ARC-1, UI-7 | improvement |
| AL-8 | P3 | standalone | At 1280 pixels "Sort by" wraps alone to a second row of filters. `archive.css:13`, `:21-22` | Let the search field shrink. | none | improvement |

### A performance's page

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| PV-1 | P1 | both | On a phone the page is 8,497 pixels, 10.9 screens, with ten sections and five tables. The first screen holds the title, a link back, "Edit the details" and five facts. A problem starts at screen 1.6, the way to the chapter editor at 2.7, Publication at 7.3 and Delete at 10.5. `routes/archive/PerformanceView.tsx:102-112` | Reorder as [the proposed structure](#performance-page): without a problem, about three screens. | ARC-3: everything stays | improvement |
| PV-2 | P1 | both | "Needs your attention" comes third, after Details and the artwork form. The first status the user sees is a green "Published". `PerformanceView.tsx:103-106` | Put it directly under the title. Beside "Published", say "1 thing needs your attention", linked to it. | ARC-5; PLY-2 keeps the state Published | improvement |
| PV-3 | P1 | both | "Notification failed" gives its next step in words only: "Check the player's settings, then send it a test notification." Both are on another screen, and neither is linked. The failed job is not linked either. `PerformanceRepairs.tsx:290-291`, `performances.ts:170-176` | Link "the player's settings" to the player in Settings, and the failed job in Activity. | ARC-5: "each with its own next step" | improvement |
| PV-4 | P1 | both | The way to the chapter editor, the page's most likely edit, is an underlined phrase in a sentence of 27 words under the Tracklists table. "Attach a tracklist" is another. Every other action is a button. `PerformanceView.tsx:388-396` | "Edit the chapters" as a button among the page's actions, and again at the chapter plan. "Attach a tracklist" as a button under the tracklists. | ARC-4 | improvement |
| PV-5 | P2 | both | The chapter plan, which cannot be edited here, is 22 cards of four lines on a phone: about 3,250 pixels, 38% of the page, before everything below it. `PerformanceView.tsx:419-425` | A closed disclosure, "Chapter plan: 22 chapters from the active tracklist", and on a phone one line a chapter. Rows left out of the plan stay in view. | ARC-3: on the page, one tap away | improvement |
| PV-6 | P2 | both | The artwork's upload is always open: a label, a hint of 30 words, a file field and "Use this image", the page's only filled button, which is disabled. `PerformanceEdits.tsx:271-304` | The cover beside the facts, with one button, "Replace the artwork", that opens the form, as "Edit the details" does. | PUB-3, ARC-4 | improvement |
| PV-7 | P2 | both | Details are eight facts at equal weight. Title repeats the heading, and "Added" and "Last changed" show seconds. With the form open the title shows three times. `PerformanceView.tsx:151-206` | Under the heading: state, performer, date, duration, library. Added and Last changed go with the source. Hide the facts the open form edits. | ARC-3 | improvement |
| PV-8 | P2 | both | A publication that has not been checked says so seven times. Each file's card repeats a path of about 130 characters, of which only the ending differs. `PerformanceView.tsx:447-460`, `:490-492` | First a line: "3 files, not checked yet", and each player's result. The files' table behind a disclosure that opens when a file is not as published. The folder once, then the file names. | ARC-3: each file's path, status and time, one tap away | improvement |
| PV-9 | P2 | both | After "Check the files": "Open this page again once it has finished to see what it found." `PerformanceRepairs.tsx:104-108` | Read the page's data again when the job ends. | ARC-4 | improvement |
| PV-10 | P2 | both | "fake (item)" prints the source's kind in brackets. "Source identifier", "How it came", "Length" (a second duration) and six jobs have the weight of the title. `PerformanceView.tsx:266-289`, `:517-535` | One closed disclosure at the foot, "History and source". "Added by" for "How it came". | ARC-3: one tap away | improvement |
| PV-11 | P2 | both | The hint of "Edit the details" is 62 words in one paragraph, on three rules. `PerformanceEdits.tsx:144-149` | "Saving publishes the set again; its files move if the path changes." The rule on empty fields goes under those fields. | PUB-5 | improvement |
| PV-12 | P3 | both | "Delete this performance" looks like "Check the files". Only the dialog's button is red. `PerformanceTrash.tsx:153` | Keep it last, outlined in the design's own danger colour. | UI-6 is met | improvement |
| PV-13 | P3 | both | A performance that does not exist puts "Back to the Archive" before the sentence that says what happened; the not-found page has them the other way round. `PerformanceView.tsx:120`, `shell/NotFound.tsx:13-16` | The explanation, then the link. | UI-5 | improvement |

### The chapter editor

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| ED-1 | P1 | both | The timecode field has `inputMode="decimal"`. A phone then shows a keypad of digits and a decimal mark, on iOS with no colon, so `H:MM:SS` and `MM:SS` cannot be typed into a new or emptied field: only seconds can. Read from the source and from how the keypad is documented; not tried on a phone. `routes/archive/editor/ChapterEditor.tsx:389`, hint at `:483` | The full keyboard, or accept a full stop or a space between the parts and say so. | SET-4: "Timecodes accept `H:MM:SS`, `MM:SS` and seconds" | **defect**, [#522](https://github.com/Boardtape/boardtape/issues/522) |
| ED-2 | P1 | both | What a save did is shown above the rows; the button is below the plan, about 11,000 pixels lower on a phone and 3,300 on a desktop. Nothing scrolls. After a save that worked, the editor is made again, the focus is lost, and the foot shows a disabled button and nothing else. A save that failed looks, from the button, as if nothing happened. Both messages are announced to a screen reader. `ChapterEditor.tsx:500-522`, `:569-583`, `:168` | Say it beside the Save button, and keep the focus there. | SET-5, SET-7, product principle 2 | **defect**, by the owner's ruling, [#530](https://github.com/Boardtape/boardtape/issues/530) |
| ED-3 | P1 | both | Save and Discard are only at the foot: 12,000 pixels down inside Home Assistant on a phone, 15 screens. To correct row 3 the user scrolls past 19 cards and the 22 cards of the plan. `ChapterEditor.tsx:569-583`; `editor.css` has nothing sticky | A bar fixed to the foot of the window: "2 rows changed", Save, Discard, and the count of errors. | SET-5, UI-2 | improvement |
| ED-4 | P1 | both | Each row always carries Move up, Move down and Delete: 66 buttons, half the stops for the Tab key. A moved row keeps its timecode, so in a timed tracklist a move at once makes "This is earlier than row N". Delete is 4 pixels from Move down, takes effect at once and cannot be undone. `ChapterEditor.tsx:424-459`, `:311-317`; `editor.css:28` | One "More" menu a row (Move up, Move down, Add a row below, Delete), and after a delete, "Row 7 deleted. Undo". | SET-4: all four stay; UI-3 | improvement |
| ED-5 | P2 | both | With nothing merged or skipped, the plan's table repeats the 22 rows above it, whose starts already stand in "In the plan": half the page on a desktop, about 3,700 pixels on a phone. `ChapterEditor.tsx:542-567` | A line, "22 chapters, 0 merged, 0 skipped", and the table behind a disclosure that is open when a row is merged or skipped. | SET-6: the plan stays beside each row | improvement |
| ED-6 | P2 | both | The editor is not a form: Enter in a field does nothing. Tab passes three buttons on every row, about 130 stops before Save. `ChapterEditor.tsx:465-601` | A form, so that Enter saves; the menu of ED-4 leaves four stops a row. | SET-4, UI-3 | improvement |
| ED-7 | P2 | both | One mistyped time marks the rows after it, not itself: 51:00 for 31:00 on row 12 marks rows 13 to 19 "earlier than row 12" and leaves row 12 clean. `routes/archive/editor/rows.ts:115-121` | Say on the edited row "Rows 13 to 19 are now earlier than this one", and list it first. | SET-5 | improvement |
| ED-8 | P2 | both | Nothing marks the row that has the focus, or a row that was changed. On a phone "Row 15" is one of six equal lines, and is off the screen when its Title has the focus. `styles.css:525-539` | The card's heading "15 · Chapter 15 from 39:27", a frame on the row in use, and "Edited" on a changed row. | UI-3 | improvement |
| ED-9 | P2 | both | Titles are cut in the field: "Synthetic Tune 4 (Synthetic Remi" on a desktop. On a phone the labels' column takes 35% of the width. `editor.css:19-21`, `styles.css:534` | Give the title the width the buttons free; on a phone, small labels above fields of full width. | UI-2 | improvement |
| ED-10 | P2 | both | Nothing says, before the click, that saving publishes the set again. "Saving keeps it, and makes your edit the active tracklist" leaves "it" unclear. `ChapterEditor.tsx:468-471`, `:577` | "Saving keeps the original tracklist, makes your edit the active one and publishes the set again." Button: "Save and publish again". | SET-7 | improvement |
| ED-11 | P2 | both | Edits are held in memory only. A phone that drops the tab loses a long session, and the dialog on leaving offers only Leave and Stay. `ChapterEditor.tsx:95`, `router/router.tsx:241-251` | Keep a draft in the browser for each tracklist and offer to restore it. | SET-5 | improvement; **PRD** (new behaviour) |
| ED-12 | P3 | both | The rows say Timecode and Artist; the plan says Starts at and Performer. While it loads, the page is "Edit chapters of performance 12". `ChapterEditor.tsx:142`, `:525`, `:604-609` | One word for one thing; "Edit chapters" while it loads. | none | improvement |
| ED-13 | P2 | Home Assistant | Leaving the editor through Home Assistant itself loses unsaved rows without a question. The "Leave without saving?" dialog covers Boardtape's own links, and the browser's warning covers a closed or reloaded tab; Home Assistant's sidebar removes the app's frame, and neither is asked. Seen on the real Home Assistant: a changed title was gone on return. A page in a frame cannot stop its parent, so no dialog can fix it. `router/router.tsx:241-251` | The draft of ED-11 is the remedy. | SET-5 says nothing of leaving | improvement; **PRD**, with ED-11 |

### First run and empty screens

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| FR-1 | P1 | both | The first screen says "publishes it to your library" when there is no library, and sends the user to Ingest, which then says there is none. The screen has already read the libraries. `routes/archive/ArchiveScreen.tsx:121`, `:168-203` | With no library: "Start by creating a library: the folder Boardtape publishes to", and a primary button. See [the proposed structure](#first-run-inside-home-assistant). | ARC-2, LIB-1, HA-3 | improvement |
| FR-2 | P2 | both | Half of the first message is about importing files "named `Title [id].m4a` as yt-dlp names them", with the Samba share app. A new user has no such files. `ArchiveScreen.tsx:191-202` | One line, "Already have recordings? Import them", that opens the rest. | ARC-2: importing is still explained | improvement |
| FR-3 | P2 | Home Assistant | Inside Home Assistant the first library's form has Name, Folder, Layout (a template of `{performer}` tokens), Genre and "Players it tells". The standalone wizard asks for Name and Folder. The users least at ease with it get the longer form. `routes/settings/libraries/LibrariesSection.tsx:89-110`, `LibraryForm.tsx:138-165` | For the first library: Name and Folder, with Layout and Genre behind "More options", at their defaults. | LIB-1: the fields remain; HA-3 | improvement |
| FR-4 | P2 | both | In the first library's form, "There is no player yet. Add one under Players." is a link that leaves a form half filled. `LibraryForm.tsx:161-165` | For the first library, "You can connect Music Assistant after this.", with no link. | LIB-1 | improvement |
| FR-5 | P2 | Home Assistant | After the first set is published, nothing on Ingest or in the Archive speaks of Music Assistant or of players. What the launch user came for is reached only through the documentation. `routes/ingest/IngestScreen.tsx`, `routes/archive/ArchiveScreen.tsx` (neither names a player) | While there is no player, one line in the Archive and in Ingest's "Added": "To listen in Music Assistant, connect it under Settings, Players." | CFG-11, HA-2 | improvement |
| FR-6 | P2 | standalone | "The setup token is in the server's log" does not say what to look for, or how. The README does. `routes/setup/SetupPage.tsx:106-108` | Under the field: "Look for the line 'Boardtape setup token:' in the log. With Docker: `docker compose logs boardtape`." | SETUP-2: the token itself stays out of the UI | improvement |
| FR-7 | P2 | standalone | After the wizard's library, the user lands in the empty Archive, which points to Ingest. `routes/setup/FirstLibraryPage.tsx:79`, `:128` | After "Create the library", go to Ingest; keep the Archive for "Skip for now". | SETUP-5; S1 expects the empty Archive, so its check changes too | improvement |
| FR-8 | P2 | standalone | A refused sign-in says "Check both and try again." and nothing of a forgotten password. `routes/sign-in/SignInPage.tsx:68-71` | One muted line that names the documented way back in. | AUTH-1 | improvement |
| FR-9 | P3 | standalone | The wizard does not say that it has two steps. `SetupPage.tsx:105`, `FirstLibraryPage.tsx:145` | "Step 1 of 2" and "Step 2 of 2". | SETUP-5 | improvement |

### The app's own pages in Home Assistant

These are in `Boardtape/home-assistant-app`, under `boardtape/`. [#517](https://github.com/Boardtape/boardtape/issues/517) already covers what the Documentation tab leaves out or gets wrong.

| ID | Sev. | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|
| HP-1 | P2 | The Documentation tab's order is not the task's. "Listen in Music Assistant" (`DOCS.md:28`) comes before "Add a recording" (`:42`), so the user connects a player before there is anything to play. The fourth thing a new user reads is about `ffmpeg` running out of memory (`:12`). | After Install, five lines of "First steps": open Boardtape, create the library, add a recording, connect Music Assistant, play. Move "Add a recording" above "Listen", and the note on memory to Help. | DOC-1 | improvement |
| HP-2 | P2 | The documentation sends a new user to Settings, Libraries, "Create the first library" (`DOCS.md:26`). The UI sends them from the Archive to Ingest and then to "Create a library". Both work, and they differ. | Change the UI as FR-1, then make the documentation say the same. | DOC-1 | improvement |
| HP-3 | P2 | The store's page (`README.md:5`) says what the Documentation tab holds, and not what to do after Install: start it, show it in the sidebar, open it. | Add that sentence. | DOC-1 | improvement |
| HP-4 | P3 | Both options on the Configuration tab concern the own port, which few need, and nothing says so. "API clients" and "host port" assume the documentation. `translations/en.yaml:5-16` | Begin the first description "Most people leave this off." | HA-10 | improvement |

### The shell around every screen

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| SH-1 | P1 | standalone | On a phone the masthead stays at the top and wraps to three rows (the wordmark; Theme and Sign out; the four screens): about 153 of 780 pixels, on every screen. Theme and Sign out, the two rarest actions, stand above the navigation. `styles.css:200-202`, `:282-289` | Below 40rem, let it scroll away, and move Theme and Sign out to Settings or behind one menu. | UI-1: the theme choice stays | improvement |
| SH-2 | P2 | Home Assistant | On a phone "Signed in through Home Assistant" is the first line of every screen, above the switcher. In the source it follows the navigation, and the switcher's own rule gives it padding below; the masthead's rule `.screen-nav { order: 3 }` is not limited to the masthead and moves the switcher's navigation after it. `styles.css:284`, `:304-308`; `shell/Shell.tsx:78-81` | Limit the rule to `.masthead .screen-nav`. | HA-7 | improvement |
| SH-3 | P2 | Home Assistant | The same line takes 36 pixels of every phone screen and offers nothing to do. A Home Assistant user expects no second sign-in. `shell/Shell.tsx:80` | Say it once, in Settings, Security. [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 17 has the UI show it "in place of Sign out", so this is for that ADR's deciders. | ADR-0023 decision 17 | improvement; needs a ruling on the ADR |
| SH-4 | P2 | both | "Ingest" is a word of data engineering. The empty Archive already has to explain it: "Add a recording on the Ingest screen". `router/routes.ts:12-17` | "Add". PD-2 fixes the four names. | PD-2 | improvement; **PRD** |
| SH-5 | P3 | both | A page that fails says "the browser's console says more", which helps nobody on a phone, and offers only "Reload the page", which fails again. `shell/ErrorBoundary.tsx:48-54` | Add "Go to the Archive", and "If it keeps happening, report it with the page's address." | none | improvement |

### Settings: its navigation, Libraries, Players, Subscriptions and Bookmarklet

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| ST-1 | P1 | both | At 360 pixels the eight sections wrap into two rows of four tabs, under the screen switcher, which looks the same: three rows of tabs, 168 pixels inside Home Assistant, and a section's content starts at about 340 of 780. `routes/settings/settings.css:14-35`, `theme/home-assistant.css:166` | A grouped index, as [the proposed structure](#settings-navigation). | CFG-1, UI-2, UI-5: all kept | improvement |
| ST-2 | P2 | both | Eight bare nouns. "Players" are speakers in Music Assistant, and here a player is what tells a media server to rescan. "Plugins" overlaps it. "Sources" reads as "where my sets come from", which is nearer to Subscriptions. `router/routes.ts:111-120`, `routes/settings/players/PlayersSection.tsx:124` | One line of description for each section in the index. Another word for "player" would be the fuller change. | CFG-1, PLY-1 | improvement; the new word is **PRD** |
| ST-3 | P1 | both | To connect Music Assistant, the first step in the documentation, adding a "Local files" source for Boardtape's folder in Music Assistant, is in the UI only when Music Assistant has no file source at all. A user who has one for their music sees a list without Boardtape's folder and nothing that says to add it. `routes/settings/players/LibrarySourcePicker.tsx:100-106` | Head the form with the three steps (add the source in Music Assistant, make a token, choose the source here), and always say how to add the source, under the list. | PLY-6, CFG-11 | improvement |
| ST-4 | P1 | both | After "Create", the page says "Added Music Assistant. Now choose its library source below, and save it." The list of sources is about 1,270 pixels lower on a phone, after Name, Address, Token, "Clear the saved Token" and Time limit. `PlayersSection.tsx:116-117`, `PlayerForm.tsx:84-86` | While no source is chosen, show the list first, under that line. | PLY-6 | improvement |
| ST-5 | P2 | both | In the list of players a green "Ready" stands beside an amber "No library source: Nothing is rescanned until one is chosen". Neither says where to choose one; the way is "Edit". `PlayersSection.tsx:226-237` | Make the warning a link, "Choose a library source", and leave "Ready" out while it shows. | CFG-11 | improvement |
| ST-6 | P2 | both | The token's hint on a new player ends "Required. No value is saved.", which reads as "your token will not be saved". `routes/settings/forms/ConfigFields.tsx:86-87` | Leave the sentence out when adding. | none | improvement |
| ST-7 | P2 | both | "Time limit in seconds", "Enabled" and "Boardtape connects to its WebSocket API at /ws" have the weight of the token, the one field the user must fill once Music Assistant is found. `PlayerForm.tsx:73-81` | When it is found: the token and the libraries, with the rest behind "Connection details". | PLY-6 | improvement |
| ST-8 | P2 | Home Assistant | The documentation says of the offered folder "Keep it: it is the only folder in the media folder that Boardtape can write". The form does not, and puts three paragraphs about containers and a marker file round it. `routes/settings/libraries/LibraryForm.tsx:382-395` | Inside Home Assistant, begin with that sentence. | HA-3, LIB-3 | improvement |
| ST-9 | P2 | both | Layout, a template in braces, has the weight of Name, and its preview prints three long paths that differ in their ending: six lines on a phone. `routes/settings/libraries/LayoutField.tsx:64-100` | Show the result ("Files will be named ...m4a, with a .cue and a .jpg beside it") and put the template behind "Change how files are named". | PUB-6: the preview stays before saving | improvement |
| ST-10 | P2 | both | "Move files to new layout" can be pressed when the layout never changed, and moves every published file without asking. `routes/settings/libraries/LibraryFiles.tsx:30-35`, `:62-71` | Ask first, with the number of files and what happens to them. Whether a move is "destructive" under UI-6 is the owner's to say. | UI-6 (arguable) | improvement |
| ST-11 | P2 | both | Each section adds its things another way: Libraries a link under the table, Players a heading and a list, Subscriptions a sentence with a link to Ingest. `routes/settings/subscriptions/SubscriptionsSection.tsx:189-192` | One pattern: a link that looks like a button, after the list. | SUB-1 | improvement |
| ST-12 | P1 | both | On a phone the bookmarklet's instructions are for a desktop (drag to the bookmarks bar, Ctrl+Shift+B). "Without dragging", the one way that works on a phone, is the fourth. Nothing says the bookmark belongs in the browser that opens 1001tracklists. `routes/settings/bookmarklet/BookmarkletSection.tsx:229-245` | Show first the way for the device in use, and the others behind "Other browsers". | none | improvement |
| ST-13 | P2 | both | Pressing "Send to Boardtape", which looks like a button, answers "Drag it to the bookmarks bar..." in a line about 500 pixels lower, off the screen. `BookmarkletSection.tsx:203-206`, `:257-259` | Put the answer under the link. | UI-3 | improvement |
| ST-14 | P3 | both | "Libraries" is a tab, a heading and a table's caption within 130 pixels. The list of libraries gives Layout and Genre the weight of the name. `routes/settings/SettingsScreen.tsx:59-61`, `libraries/LibrariesSection.tsx:171`, `:240-241` | Keep the caption for screen readers only; list name, folder, players and state. | none | improvement |

### Settings: Sources, Plugins, Security and Diagnostics

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| SD-1 | P1 | both | Sources gives no verdict. A source that is ready shows no badge, so the user reads six parts (yt-dlp, Deno, the challenge solver, the PO-token plugin, the PO-token sidecar, cookies) to learn whether YouTube works. `routes/settings/sources/SourcesSection.tsx:132-133` | Under "YouTube", one badge and one sentence: "YouTube is ready", or the part that is not. The six parts behind "What it downloads with", open when one is not well. | CFG-8: all stay on the page | improvement |
| SD-2 | P2 | Home Assistant | Inside Home Assistant the sidecar's field says "In the Compose stack: http://pot:4416", and when the sidecar does not answer the hint is 'In the Compose stack, start it with "docker compose --profile youtube up -d"'. There the sidecar runs inside the app and the user has no shell. The field's sentence was then seen in the installed app, with the sidecar running; the hint for a sidecar that does not answer was seen in the stand-in and read in the source. `packages/server/src/boardtape/builtin/source_youtube/__init__.py:302`, `sidecar.py:77` | Inside Home Assistant: "Restart the Boardtape app", and no Compose sentence. | HA-2: "Nothing requires Docker Compose, a shell"; CFG-11 | **defect**, [#523](https://github.com/Boardtape/boardtape/issues/523) |
| SD-3 | P1 | both | The YouTube form has ten fields at equal weight: its name, the sidecar's address, three for a proxy, a verbose log, extra yt-dlp options, the cookie notice, the cookies file and Enabled. On an ordinary day the launch user needs none. `routes/settings/forms/InstanceForm.tsx:150-169` | Keep Enabled and the cookies. The rest behind "Advanced". | CFG-3: all stay editable | improvement |
| SD-4 | P2 | both | YouTube's form exists twice. In Sources the cookies file is locked until the notice is ticked; from Plugins (Edit, Add another) the generic form has it open, in another order. `routes/settings/plugins/PluginsSection.tsx:143`, `:180`; `sources/SourcesSection.tsx:135-137` | Send "Edit" for a YouTube source to Sources. | CFG-9: the server still refuses | improvement |
| SD-5 | P2 | both | Three different checks have nearly one name: "Check again" (the parts), "Check now" (health), "Check again" (the report). Diagnostics says "Check it in Settings, Plugins." as text. `SourcesSection.tsx:199`, `PluginsSection.tsx:283`, `diagnostics/Report.tsx:121` | Show the health result and "Check now" in Sources, and make the hint a link. | CFG-5 | improvement |
| SD-6 | P1 | both | Plugins speaks in the program's words: "A plugin is set up by adding an instance of it", "Plugin instances", "Kind", "Setlist" (the product says *tracklist*), and identifiers as names: `music_assistant`, `1001tracklists`, and two rows both named `youtube`. `PluginsSection.tsx:54`, `:142`, `:200-204`, `:329` | "What is set up" and "What can be added"; a name with the identifier muted; "Tracklist importer". | CFG-4: name, kind, version and state stay | improvement |
| SD-7 | P1 | both | Plugins lists again what Libraries, Sources and Players hold: each library as "Storage, local", Music Assistant as a player, YouTube as a source. A new user cannot tell where to edit, and "Add another" under `local` goes round Libraries. `PluginsSection.tsx:206-212`, `:359` | Begin: "Most people never need this page. Libraries, Sources and Players set these up for you." Group the rows by kind and link each to its own section. | CFG-1, CFG-4 | improvement |
| SD-8 | P2 | both | Each row has a green "Ready" beside "Not checked yet", and nothing checks them all. A fresh install therefore reads "Not known" five times in Diagnostics. `PluginsSection.tsx:271-286`, `:305-306` | One status a row, and "Check all". | CFG-5 | improvement |
| SD-9 | P2 | both | The webhook's form always shows Method, Headers and Body, which apply to "Template mode only". `routes/settings/forms/ConfigFields.tsx:18-22` | Hide a field that depends on another's value; the plugin's schema must say so. | CFG-3 | improvement; new work in the SDK |
| SD-10 | P1 | Home Assistant | The own port is explained to someone who knows networks: "serves every screen and the API under `/boardtape/`", "API clients", and when it is on, "the port of this computer that the app's network settings in Home Assistant give for it ... or a name in `server.allowed_hosts`". `routes/settings/security/OwnPort.tsx:71-76`, `:118-122` | "Opening Boardtape without Home Assistant: off. You need this only for the bookmarklet in a browser that is not signed in to Home Assistant, or for scripts." When on, the address as text to copy. | HA-10 | improvement |
| SD-11 | P2 | Home Assistant | While the own port is off, the first control in Security is a form of three password fields with a primary button, for a thing that is off. It also says "You can set your username and password first" when both are already set. `OwnPort.tsx:108-113`; `SecuritySection.tsx:55`, `:378-384` | Close the form behind "Change its password" while the port is off, and say "first" only when there is no password. Close API keys when there are none. | AUTH-5, AUTH-7 | improvement |
| SD-12 | P2 | both | The audit log names things by number ("Plugin instance 5", "Library 2", "User 1") and takes 170 to 300 pixels an entry on a phone: ten entries are more than half the page. `routes/settings/security/audit.ts:52-90`, `SecuritySection.tsx:556-571` | One line an entry: when, who, and "Created the library Synthetic Radio Shows". Details behind a disclosure on the row, and the log behind one. | AUTH-9: still in Settings, newest first, paged | improvement |
| SD-13 | P1 | both | Diagnostics' verdict is a small badge under a third-level heading and a muted paragraph. It says "Every check passed" above five rows marked "Not known: It has not been checked yet". When a check fails, its row is not lifted out of the 48. `diagnostics/Report.tsx:117-136`; `packages/server/src/boardtape/diagnostics/report.py:138-141` | Begin with one sentence at a heading's weight: "Everything is working", or "1 problem: ..." with its hint; then "5 things have not been checked", with "Check all". Problems and warnings before the tables. See [requirements that look wrong](#requirements-that-look-wrong). | CFG-10, CFG-11 | improvement |
| SD-14 | P1 | both | "Copy as text" comes after all six tables, about 5.5 phone screens down. A bug report is the main reason a new user is sent here. `Report.tsx:137`, `:187-189` | "Copy the report" beside "Check again", under the verdict, and the text behind "Show the text". | CFG-10 | improvement |
| SD-15 | P1 | Home Assistant | Boot-time settings are half the page: 22 cards, about 4,000 pixels on a phone, of names such as `server.forwarded_allow_ips` and `BOARDTAPE__SERVER__FORWARDED_ALLOW_IPS`, under a note that they "cannot be changed from Home Assistant". `diagnostics/BootSettings.tsx:44-49`, `:77-101` | Closed by default in both designs; inside Home Assistant, without the environment variable's line. | CFG-2: still shown, read-only | improvement |
| SD-16 | P2 | both | Diagnostics' six tables have equal weight. Versions, tools and the database are for reference, and the tools repeat Sources. `Report.tsx:125-136` | Close each group under its caption with a count ("Tools: 6 OK"), and open one that has a warning or a failure. | CFG-10 | improvement |
| SD-17 | P3 | both | On a phone a variable's name breaks inside a word ("BOARDTAPE__SERVER__HOS", "T"). On a desktop each table's caption touches the table above. `BootSettings.tsx:84`, `diagnostics/diagnostics.css:13-14` | Break at underscores; space above a caption. | UI-2 | improvement |

## Technical audit

Impeccable's `audit`, once over `web/`. It scores five things from 0 to 4.

| # | Dimension | Score | Finding |
|---|---|---|---|
| 1 | Accessibility | 3 | IN-2 and the keyboard cost of TA-2. Targets, contrast and focus are already checked in CI. |
| 2 | Performance | 3 | First load is 145 kB of JavaScript, compressed, against UI-8's 300 kB. One transition, no animation. How fast a list of 50 cards draws on a phone was not measured. |
| 3 | Theming | 4 | No colour outside `theme/`, no `!important`, no inline style. Light, dark and Home Assistant's themes come from one set of names. |
| 4 | Responsive design | 3 | Nothing scrolls sideways in any of the 314 captures at 360 and 1280 pixels. AL-1 is the one broken layout; the rest is length, which the findings above cover. |
| 5 | Implementation integrity | 4 | The detector found nothing in 196 files with the project's configuration. Without it, three hits, all Roboto, which ADR-0026 requires. |
| | **Total** | **17 of 20** | Good |

| ID | Sev. | Design | What is wrong, and the evidence | Recommendation | Requirement | Kind |
|---|---|---|---|---|---|---|
| TA-1 | P2 | both | No screen uses a disclosure: the captures hold no `<details>` element, so every screen shows all it has at one weight. This is the cause the density findings share. | Agree one disclosure pattern for each design before the screens are changed, so that they do not each make their own. | UI-3: it must work by keyboard | improvement |
| TA-2 | P2 | both | Every time is a focusable `<span tabIndex={0}>` with no role, so that the keyboard can open the hint that names its time zone. Activity's first page has 244 stops for the Tab key, of which 149 are times (measured). The zone is already in hidden text for a screen reader. `components/Time.tsx:86`, `:106-111` | Take the times out of the Tab order in tables, and name the zone once for the table, in its caption or a column's head. | UI-7: the zone stays named; UI-3 | improvement |
| TA-3 | P3 | both | `[tabindex="-1"]:focus { outline: none }` is meant for headings and `<main>`, which a script focuses. It also matches the fieldset of the library sources, which takes the focus after a refusal and then shows no ring. Read in the source; not tried. `styles.css:37`, `routes/settings/players/LibrarySourcePicker.tsx:74` | Leave the fieldset out of that rule. | UI-3 | improvement |

What the detector could not do: its rules that need a drawn page (contrast, small text, line length, heading order) did not run, since it read source files only, and its overlay could not be loaded into the running UI. The Content Security Policy refused the script (`script-src-elem`), as [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 11 intends. The policy was left as it is.
