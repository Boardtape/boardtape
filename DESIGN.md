---
name: "Boardtape"
description: "The Broadcast Rack & Liner Sheet, applied to Boardtape's web UI: the boardtape.org system with a dark palette, status colours and dense operating type; inside Home Assistant, Home Assistant's own design."
colors:
  dot-matrix-putty: "oklch(0.905 0.018 115)"
  bright-index-sheet: "oklch(0.945 0.012 114)"
  recessed-lcd-panel: "oklch(0.840 0.024 118)"
  graphite-olive-ink: "oklch(0.190 0.020 125)"
  secondary-body-ink: "oklch(0.390 0.020 125)"
  timecode-muted-ink: "oklch(0.450 0.018 125)"
  hairline-rule: "oklch(0.695 0.022 118)"
  broadcast-cobalt: "oklch(0.470 0.190 262)"
  pressed-cobalt: "oklch(0.395 0.185 262)"
  cobalt-ink: "oklch(0.975 0.006 115)"
  cobalt-cue-highlight: "oklch(0.845 0.045 256)"
  ready-green: "oklch(0.440 0.125 148)"
  caution-amber: "oklch(0.560 0.140 70)"
  fault-red: "oklch(0.500 0.180 28)"
  pressed-fault-red: "oklch(0.440 0.170 28)"
  matte-rack-bay: "oklch(0.160 0.015 125)"
  rack-sheet: "oklch(0.205 0.016 125)"
  terminal-well-deep: "oklch(0.115 0.012 125)"
  hardware-silkscreen-ink: "oklch(0.920 0.014 115)"
  hardware-secondary-ink: "oklch(0.820 0.015 118)"
  hardware-metadata-ink: "oklch(0.710 0.016 118)"
  hardware-rule: "oklch(0.420 0.016 125)"
  cobalt-on-hardware: "oklch(0.720 0.155 258)"
  lit-cobalt-on-hardware: "oklch(0.800 0.120 258)"
  cobalt-bay-selected: "oklch(0.320 0.090 262)"
  ready-led-hardware: "oklch(0.770 0.145 148)"
  caution-led-hardware: "oklch(0.800 0.140 80)"
  fault-led-hardware: "oklch(0.700 0.170 28)"
  lit-fault-on-hardware: "oklch(0.760 0.140 28)"
typography:
  page-title:
    fontFamily: "Overused Grotesk, ui-sans-serif, system-ui, -apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif"
    fontSize: "1.75rem"
    fontWeight: 800
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  section-title:
    fontFamily: "Overused Grotesk, ui-sans-serif, system-ui, -apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif"
    fontSize: "1.375rem"
    fontWeight: 800
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  subsection-title:
    fontFamily: "Overused Grotesk, ui-sans-serif, system-ui, -apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 700
    lineHeight: 1.2
  body:
    fontFamily: "Overused Grotesk, ui-sans-serif, system-ui, -apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
  table-cell:
    fontFamily: "Overused Grotesk, ui-sans-serif, system-ui, -apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
  figures:
    fontFamily: "Commit Mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, \"Liberation Mono\", monospace"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "\"tnum\" 1"
  stamp:
    fontFamily: "Commit Mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, \"Liberation Mono\", monospace"
    fontSize: "0.75rem"
    fontWeight: 700
    lineHeight: 1.5
    letterSpacing: "0.07em"
rounded:
  none: "0px"
spacing:
  space-1: "0.25rem"
  space-2: "0.5rem"
  space-3: "1rem"
  space-4: "1.5rem"
  space-5: "3rem"
components:
  button:
    backgroundColor: "{colors.bright-index-sheet}"
    textColor: "{colors.graphite-olive-ink}"
    rounded: "{rounded.none}"
    height: "2.75rem"
    padding: "0 1rem"
  button-hover:
    backgroundColor: "{colors.graphite-olive-ink}"
    textColor: "{colors.bright-index-sheet}"
  button-primary:
    backgroundColor: "{colors.broadcast-cobalt}"
    textColor: "{colors.cobalt-ink}"
    rounded: "{rounded.none}"
    height: "2.75rem"
  button-primary-hover:
    backgroundColor: "{colors.pressed-cobalt}"
    textColor: "{colors.cobalt-ink}"
  button-danger:
    backgroundColor: "{colors.fault-red}"
    textColor: "{colors.cobalt-ink}"
    rounded: "{rounded.none}"
    height: "2.75rem"
  button-danger-hover:
    backgroundColor: "{colors.pressed-fault-red}"
    textColor: "{colors.cobalt-ink}"
  input:
    backgroundColor: "{colors.bright-index-sheet}"
    textColor: "{colors.graphite-olive-ink}"
    rounded: "{rounded.none}"
    height: "2.75rem"
  data-table-head:
    backgroundColor: "{colors.recessed-lcd-panel}"
    textColor: "{colors.secondary-body-ink}"
    typography: "{typography.stamp}"
  status-badge:
    textColor: "{colors.graphite-olive-ink}"
    typography: "{typography.stamp}"
---

<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Design System: Boardtape

This is the design system of Boardtape's web UI (`web/`). It takes the boardtape.org system ("The Broadcast Rack & Liner Sheet", that site's `DESIGN.md`) as its brand, and adds what an operating tool needs and a marketing site does not: a dark palette, status colours, a denser type scale, and states for forms, tables and dialogs. [ADR-0025](docs/adr/0025-design-system.md) records that decision; [PRODUCT.md](PRODUCT.md) says who the UI is for.

Inside Home Assistant none of this applies: the UI takes Home Assistant's own design, under [Home Assistant mode](#home-assistant-mode) below ([ADR-0026](docs/adr/0026-following-home-assistant-design.md)).

The tokens live in three files, applied in this order:

| File | Holds |
|---|---|
| `web/src/theme/brand/site-tokens.css` | A copy of boardtape.org's tokens, pinned and checked by `scripts/sync_brand.py`, which adds a licence header and makes the font URLs relative. Never edit it here. |
| `web/src/theme/tokens.css` | The semantic `--bt-*` layer every component uses, in light and dark. |
| `web/src/theme/home-assistant.css` | The same `--bt-*` names mapped onto Home Assistant's variables, and the few component rules that differ there. |

## Overview

**Creative North Star: "The Broadcast Rack & Liner Sheet"**, as boardtape.org sets it, read in Operate mode: the screens are a working console rather than a poster. The putty liner sheet is the light theme; the matte rack bay, which the site uses for inverted bands, is the dark theme. Everything that makes the site's display type loud (fluid sizes, the hero scale) gives way to fixed rem steps, because a homelab operator scans tables, states and timecodes, and reads little prose.

The site's refusals hold: no pill buttons, no rounded cards, no shadows, no gradients, no glass. Depth comes from tonal steps (canvas, sheet, panel) and from 1px and 2px rules.

**Key Characteristics:**
- Square geometry everywhere (0px radius), with 2px ink frames around sheets and tables and 1px hairlines inside them.
- One accent, Broadcast Cobalt, for action, selection, focus and progress. Status has its own colours, always next to words.
- Overused Grotesk for words, Commit Mono for figures and stamps (uppercase table heads, field labels in fact lists, status words).
- The 16-segment LCD meter as the signature component, for job progress.
- Light and dark from one set of names: `light-dark()` picks the value, following the system or the user's choice (UI-1).

## Tagline

**Bring the show home.**

- **Exact spelling:** capital `B`, everything else lowercase, ending with a period. It stays the same inside a longer title, such as `Boardtape: Bring the show home.`.
- **Never stands alone:** wherever the tagline appears, a plain line close to it says that Boardtape is a free, open-source, self-hosted audio archiver for DJ sets, concerts, festival streams and radio sessions. Boardtape keeps audio recordings. It does not sell tickets, stream concerts or save video, and the tagline alone could suggest any of these.
- **History:** it replaced `"Own your live sets."` and its longer forms, `"Not a folder of nameless MP3s."` and `"Not nameless MP3s."`.

## Colors

Warm olive-grey neutrals, one saturated cobalt, and three status colours tuned to sit in the same OKLCH lightness bands.

### Primary
- **Broadcast Cobalt** (oklch(0.470 0.190 262), #154FC3): primary buttons, the active navigation bar, links on hover, ticked boxes, the bookmarklet's dashed frame, lit meter segments, the running status mark, focus rings, the brand mark. On dark, **Cobalt on Hardware** (oklch(0.720 0.155 258)).
- **Cobalt Cue Highlight** (oklch(0.845 0.045 256)): kept for a selected row or option, as `--bt-selected`. On dark, **Cobalt Bay Selected** (oklch(0.320 0.090 262)). No component uses it today.

### Status
- **Ready Green** (oklch(0.440 0.125 148)): succeeded, published. On dark, **Ready LED** (oklch(0.770 0.145 148)).
- **Caution Amber** (oklch(0.560 0.140 70)): needs attention, warnings, a stale live view. Marks and frames only, never text on the light canvas (3.61:1). On dark, **Caution LED** (oklch(0.800 0.140 80)).
- **Fault Red** (oklch(0.500 0.180 28)): failed, field errors, destructive buttons. On dark, **Fault LED** (oklch(0.700 0.170 28)).

### Neutral
- **Dot-matrix Putty** (canvas), **Bright Index Sheet** (sheets, inputs, buttons), **Recessed LCD Panel** (table heads, wells). On dark: **Matte Rack Bay**, **Rack Sheet**, **Terminal Well Deep**.
- **Graphite-olive Ink** (text, strong rules), **Secondary Body Ink**, **Timecode Muted Ink** (hints, notes, field labels in fact lists). On dark: **Hardware Silkscreen**, **Hardware Secondary**, **Hardware Metadata** ink.
- **Hairline Rule** (internal dividers only; decorative at 2.05:1). Control borders use the strong rule, which is the ink.

### Contrast

Measured from the OKLCH values (WCAG 2 ratios). Text needs 4.5:1, marks and borders 3:1 (UI-3).

| Pair | Light | Dark |
|---|---|---|
| Ink on canvas / sheet / panel | 13.92 / 15.71 / 11.33 | 15.34 / 14.14 / 16.12 |
| Ink on selected | 11.48 | 10.15 |
| Secondary ink on canvas | 7.22 | 11.14 |
| Muted ink on canvas / sheet / panel | 5.59 / 6.31 / 4.55 | 7.56 / 6.97 / 7.94 |
| Accent on canvas / sheet | 5.38 / 6.07 | 7.69 / 7.09 |
| Accent on panel / selected (mark) | 4.38 / 4.44 | 8.09 / 5.09 |
| Text on accent / pressed accent | 6.63 / 9.18 | 7.69 / 10.21 |
| Fault red on canvas / sheet | 4.98 / 5.62 | 6.74 / 6.21 |
| Text on fault red | 6.13 | 6.74 |
| Ready green on canvas (mark) | 5.55 | 9.87 |
| Caution amber on canvas / sheet (mark) | 3.61 / 4.08 | 10.23 / 9.43 |

**The One Cobalt Rule.** Cobalt means "this acts, or this is where you are". It is never decoration, and status never borrows it except for the running mark.

**The Words First Rule.** A colour never carries meaning alone: every status mark sits beside its word, every error frame beside its message, every meter beside its percentage.

## Typography

**Body font:** Overused Grotesk, a variable grotesque (300 to 900), self-hosted. **Figures and stamps:** Commit Mono, 400 and 700, with tabular numerals. Both are SIL OFL 1.1, and their licences ship with the UI from `web/public/licenses/fonts/`.

### Hierarchy
- **Page title** (800, 1.75rem, 1.2, -0.02em): one per screen, the `h1`.
- **Section title** (800, 1.375rem, 1.2): `h2`.
- **Subsection title** (700, 1.125rem, 1.2): `h3`.
- **Body** (400, 1rem, 1.5): prose and form text. Buttons, field labels and table captions are this size at 700.
- **Table cell** (400, 0.875rem, 1.5): table bodies; hints and notes also use 0.875rem.
- **Figures** (Commit Mono 400, 0.875rem, tabular): durations, timecodes, counts, progress. The `.tc` class and numeric table cells. Outside a table they take the size of the text around them.
- **Stamp** (Commit Mono 700, 0.75rem, uppercase, 0.07em): table heads, field labels in fact lists, status words. The line height is 1.5, and 1.2 in a status badge.

On a touch screen a field's text is at least 16px, in both designs and wherever the field stands: Safari on an iPhone zooms the page into a smaller one (`--bt-field-text-min`). The page's own zoom is never locked.

**The Fixed Steps Rule.** Operating screens use the fixed rem steps above, never the site's fluid display sizes.

## Layout

Content sits in one column up to 72rem wide, padded by 1rem at the sides. The masthead is sticky and full width, with a 2px strong rule below it. Spacing follows five steps (0.25, 0.5, 1, 1.5 and 3rem). Every target is at least 44 by 44 pixels (UI-3), links included: a link in running text, a table or a fact is padded out to that without moving the text, table rows are at least one target high, and links one under the other in a list go in a `link-list`. Everything fits from 360px wide (UI-2): the navigation wraps under the wordmark, filter options wrap, and a data table whose container is 40rem wide or less becomes a stack of cards with the column name beside each value. That is a container query on the table's own space, not on the window.

**The Wide Table Rule.** A table whose columns need more than 40rem is marked `wide` (`DataTable`), and becomes cards at 64rem of its container instead. Activity's, with eleven columns, is the only one.

## Elevation & Depth

No shadows. A sheet (a framed region, a preview, a table, a dialog) is lifted by tone, from canvas to sheet, and framed by a 2px ink rule. A well (a table head) sinks to the panel tone. A dialog's backdrop is Terminal Well Deep at 60% opacity.

## Shapes

Square corners everywhere (0px). Two rule weights: 1px hairlines inside a sheet, 2px rules around it. Status marks are squares, except the warning mark, a square turned 45 degrees, and the failure badge, which also gets a 1px frame. The brand mark is the site's pixel "B", drawn as a mask in the accent colour.

## Components

**Buttons.** The default is a sheet-coloured rectangle with a 2px ink border that inverts to ink on hover. The primary is solid cobalt and the destructive one solid fault red, each with a second tone on hover: darker in light (Pressed Cobalt, Pressed Fault Red), lighter in dark (Lit Cobalt on Hardware, Lit Fault on Hardware). All are at least 44px high. Disabled buttons drop to 0.55 opacity. Focus is a 2px outline in the focus colour, offset 2px.

**Inputs and selects.** A sheet-coloured field, 44px high, with a 1px strong border. A select's caret is a small solid triangle in the text's colour, as far from the edge as the text is. An invalid field takes a 2px fault-red border, and its message sits below in fault red after a small square mark. The error summary is a sheet with a full fault-red frame, announced when it appears: a title in fault red that says what went wrong, then whatever helps. Most often that is the message and a hint, and sometimes only the title. The chapter editor lists its invalid rows there, each a link to its field. It stands in a form that was refused, and wherever something could not be loaded or done.

**Navigation.** A wordmark (pixel mark, then "BOARDTAPE" in 800 uppercase), then the screen links. The current screen is bold, with a 3px cobalt bar on its lower edge. A screen with parts of its own, the Archive and Settings, has a second row of links in the same style below its title. In Settings they stand in groups, each under a small muted heading that says what a person comes to do.

**Data table.** A sheet in a 2px frame. The head is the panel tone in stamp type. Rows are divided by hairlines and numeric columns align to the end in figures type. When the table's container is 40rem wide or less, each row becomes a card.

**Status badge.** A mark and a stamp-type word. The tones are neutral (a hollow square), active (cobalt), success (green), warning (an amber diamond) and failure (a red square in a red frame). Under forced colours the mark keeps its shape in system colours.

**Confirm dialog.** A modal `<dialog>` sheet in a 2px frame. It names the action and its consequence, and puts the destructive button last.

**Notices.** The live view's line is muted text after a small square, which lights green when live. A stale or ended view becomes a sheet in an amber frame with a diamond. A job's failure and an archive problem are sheets in a fault-red or amber frame.

**Progress meter (signature).** Sixteen square segments in a row, unlit in the hairline colour and lit in cobalt, as the site's stepped LCD meter. Any progress lights at least one segment, and only a finished job lights all sixteen. It is hidden from assistive technology, because the percentage beside it says the same.

### Guided flows

Five parts that the guided flows and the screens around them share. No screen uses them yet: the first run, Add, a recording's page and the chapters flow are built from them. Their styles are in `web/src/components/guided.css`. Every state in them is a status badge, so a word always stands beside the mark.

**Step flow** (`StepFlow`, `Step`). One step at a time. The body is 720px wide (`--bt-flow-width`) and centered on the page on every step, with or without the list of steps, so it never moves sideways between them. The list hangs in the margin beside the body when the flow itself is 68rem wide or more, which standalone is a window of about 1120px and up. Inside Home Assistant its sidebar takes part of the window, so the list needs a wider one. Anywhere narrower, the list folds to one line above the body: "Step 2 of 4: Music Assistant". The open step is bold and marked *Now*, a finished one says *Done* and what it settled, and one that was passed over says *Skipped*.

A step is a page: its title is the `h1`. Below the title come its content, the result of its check, and its buttons in the order they are reached: **Back**, the one primary button, and at the far end the way past the step. The primary button reads **Next**, unless it first does what the step is for, such as **Create library**. It is then the same button that becomes **Next**, so the focus stays on it. **Next** is not offered while the step has not done what the next one needs. On **Next** and **Back** the page goes to its top and the focus to the new step's title, and a screen reader also hears which step it is. A step that has been open keeps everything entered in it.

**Check result** (`CheckResult`). One line in a sheet where the check was started: *Working* and what is being done, *Done* and the evidence, or *Failed* with the reason and the way on, in a fault-red frame. Below about 20rem the words go under the badge. Each result is announced as it comes, and the focus stays where it was.

**Recording steps** (`RecordingSteps`). A recording's progress as a list with hairlines between the steps. The name says what a step does ("Save to your library"), and the badge how far it is: *Waiting*, *Working*, *Done*, *Failed* or *Canceled*. A file that is in the library is *Saved*, and a media server is *Delivered* or *Not delivered* (UI-9). The component holds these words, so they are the same wherever it stands. Each step is announced as it ends, and its progress is not.

**Task row** (`TaskRows`). A sheet-colored row at least 4rem high that starts a task: its title, underlined as a link is, and one line on what it needs. The whole row is the target. It is a control, so its edge is a button's and not a sheet's, and on hover it sinks to the panel tone. A task with a page of its own is a link, and a choice inside a flow is a button.

**Problem alert** (`ProblemAlert`). A sheet with a *Needs attention* badge, what is wrong as an `h2`, what it affects, and the button that starts the repair. Its frame is fault red when the recording or the task did not come about, and amber when it did and something around it needs attention. It is not announced when the page opens: what goes wrong while the page is open is said by the check result or the recording steps.

Nothing in these parts moves. Only a button's and a row's colors ease on hover, and not with reduced motion.

## Home Assistant mode

When the UI is served through Home Assistant's Ingress, `theme.tsx` sets `data-host="home-assistant"` on `<html>` and copies a fixed list of Home Assistant's theme variables (`web/src/theme/home-assistant/variables.json`) from Home Assistant's page. `home-assistant.css` then maps the `--bt-*` tokens for colour, shape, type and space onto them. Where a variable cannot be read, a colour falls back to Boardtape's own, and a size, weight or typeface to Home Assistant's default. The screens and their components are the same; what tokens cannot say is a few rules in the same file (the label inside a field, the meter, the table's corners), and a compact screen switcher takes the masthead's place.

- **Colour:** Home Assistant's backgrounds, text, dividers, primary, error, warning and success, from whichever theme the user has chosen, light or dark. Where a theme's pair falls short of WCAG AA, the colour keeps its hue and chroma and moves only in lightness, as far as AA needs (UI-3 wins, ADR-0026 decision 6). That includes its secondary text colour, and a lighter step of it for a label inside a dark field.
- **Type:** Roboto (400, 500, 700), self-hosted from `roboto-fontface` 0.10.0 as Home Assistant does. Home Assistant's sizes and weights. Labels and figures are set in Roboto, because Home Assistant keeps monospace for code. Labels are not uppercased.
- **Buttons:** Home Assistant's neutral outlined button, with no fill. Its quiet border is moved in lightness, keeping its hue, until it is 3:1 against the page, since nothing else marks the button's edge. Its hover text is moved the same way, far enough for 4.5:1 against any hover fill from #b6b6b6 up in a light theme and up to #363636 in a dark one; when neither Home Assistant's dark mode nor its theme's background can be read, it is Home Assistant's primary text colour instead.
- **Shape:** 12px cards and tables, pill buttons and a 24px dialog. Cards and tables are framed in the 1px divider colour (`--bt-frame`), and the dialog has no frame. Status marks are round, except the warning's diamond and the failure's square, which has 2px corners.
- **Fields:** filled, 56px high, with 4px top corners and a 1px strong line along the bottom only, which gives the edge its 3:1. The label sits inside, above the value, and the hint below the field. A file field keeps its label above it.
- **Tables and tabs:** a 56px head, rows of at least 52px with their content in the middle, 14px text and 16px at each side of a cell (8px in a table of nine columns or more), and 56px tabs.
- **The meter** becomes a plain, continuous progress bar (a native `<progress>`), and the pixel mark is left out: Home Assistant shows the app's own icon in its sidebar.
- **What stays:** 44px targets, confirmation before every destructive action (UI-6), American English (ADR-0033), and the words beside every colour.

`scripts/check_home_assistant_theme.py` checks the variable list against the Home Assistant frontend release it names, in CI. Renovate moves that release.

## Do's and Don'ts

### Do:
- **Do** use only `--bt-*` tokens in components and screen styles. A raw colour, size or font in a component breaks Home Assistant mode.
- **Do** put a word next to every status colour, and a percentage next to every meter.
- **Do** use `--bt-accent-fill` and `--bt-fail-fill` under text, `--bt-accent-text` and `--bt-fail` for coloured text on the page, and `--bt-accent` for marks and rules.
- **Do** frame a region that stands apart (a preview, a failure, a problem) as a sheet with a full border.
- **Do** use the stamp style for table heads and fact labels, and figures type for every duration, timecode and count.

### Don't:
- **Don't** edit `site-tokens.css`. Change the site, then run `scripts/sync_brand.py --update`.
- **Don't** use a one-sided border bar, a shadow, a gradient or a rounded corner outside Home Assistant mode.
- **Don't** use caution amber for text on the light canvas.
- **Don't** set small text in cobalt on the panel or the selected colour, a hovered link included: in light it is 4.38:1 and 4.44:1, short of 4.5:1. Marks and rules, which need 3:1, may stand there.
- **Don't** set an inline style: it goes around the tokens and the stylesheets. The Content Security Policy blocks `<style>` elements and `style` attributes in HTML, but not React's `style` prop, which goes through the CSSOM, so it does not catch this for you. The one exception is a position measured in the page, which no stylesheet can hold: the time zone hint's `top` and `left` (`Time.tsx`).
- **Don't** load a font, image or stylesheet from anywhere but Boardtape's own origin (the Content Security Policy forbids it).
- **Don't** add a second accent colour.
