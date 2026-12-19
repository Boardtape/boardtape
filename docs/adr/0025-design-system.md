<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0025: The web UI's design system comes from boardtape.org

- **Status:** accepted (2026-12-19). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes what users see, which needs the change request [#192](https://github.com/Boardtape/boardtape/issues/192) against UI-1, and it adds a dependency under a new licence (SIL Open Font Licence 1.1).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) UI-1 (revision 13, from [#192](https://github.com/Boardtape/boardtape/issues/192)), with UI-2, UI-3 and UI-8.
- **Supersedes:** the sentence of [ADR-0001](0001-architecture.md) that says the design tokens in `web/src/theme/` carry the brand (*Swiss-minimal, high-contrast, typographic, with a single board-tape accent*). The rest of ADR-0001 stands.
- **Related:** [ADR-0026](0026-following-home-assistant-design.md), which decides how the UI looks inside Home Assistant.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

The web UI's tokens (ink and paper, a tape-yellow accent, Helvetica) predate the brand that [boardtape.org](https://github.com/Boardtape/boardtape.org) publishes. The site's design system is recorded in its `DESIGN.md` (Boardtape/boardtape.org#4): Broadcast Cobalt on putty neutrals, square geometry with no shadows, Overused Grotesk and Commit Mono, and the 16 by 20 pixel mark. The site and the app disagree on every visible token, and the Home Assistant icon pack is already Cobalt. The product owner asked on 2026-12-19 for the app to ship on the site's brand, with the fonts served by Boardtape itself, and for a copy of the site's tokens to be kept here and checked against a pinned commit of the site.

The site's system is made for a marketing page. It is light only, its type sizes are fluid display sizes, and it has one status colour. The app needs light and dark (UI-1), dense screens that work from 360 pixels (UI-2), status colours for four job states that are never the only cue (UI-3), and pointer targets of 44 pixels (UI-3).

## Options

1. **Keep the app's own tokens.** No work, and two brands at launch.
2. **Rewrite the site's values into the app by hand.** Simple, and drifts silently the first time the site changes.
3. **Import the site's files at build time from GitHub.** Always current, but the build reaches the network and the app's look changes without a review in this repository.
4. **A pinned copy, checked in CI, under an app layer of semantic tokens** (chosen). The site stays the source of truth; a change reaches the app only through a reviewed pull request that moves the pin.

## Decision

Accepted on 2026-12-19 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #192](https://github.com/Boardtape/boardtape/issues/192#issuecomment-7870870155):

> Decision (2026-12-19): accepted as recommended, option A.
>
> - UI-1 is reworded as proposed: outside Home Assistant the UI uses the boardtape.org design system, in light and dark, with Broadcast Cobalt as its one accent, chapter markers included.
> - ADR-0025 is accepted. It supersedes ADR-0001's sentence on the design tokens.
> - I approve the new licence: Overused Grotesk and Commit Mono under the SIL Open Font Licence 1.1, served by Boardtape itself, with their licences shipped beside them.
> - The copy of the site's tokens is pinned to a commit of Boardtape/boardtape.org and checked in CI. Changes to the brand are made on the site first, then synced.

1. **The copy.** `scripts/sync_brand.py` copies from Boardtape/boardtape.org, at one commit, the site's `public/assets/css/tokens.css` (as `web/src/theme/brand/site-tokens.css`), its two font families and their attribution (`web/src/theme/brand/fonts/`), the pixel mark (`brand/boardtape-mark.svg`) and the app tile (`web/public/favicon.svg`). `web/src/theme/brand/source.json` records the repository, the commit and each upstream file's sha256. Nothing in the copy is edited, except that `site-tokens.css` gains a licence and provenance header and its root-absolute font URLs become relative, because the UI is served under a path prefix inside Home Assistant (ADR-0023 decision 7). The script records both changes in a reversible form.
2. **The checks.** CI's lint job runs `sync_brand.py`, which needs no network and fails when a copied file differs from its recorded hash. It then checks out the site at the pinned commit and runs `sync_brand.py --check-site`, which fails when the site's files at that commit differ from the record. Together they prove the copy is the site at the pin. Moving the pin is `sync_brand.py --update <a clean checkout of the site>`, in a pull request.
3. **One semantic layer.** `web/src/theme/tokens.css` defines the only tokens the UI's styles use, the `--bt-*` names (surfaces, inks, rules, accent, selection, focus, four status colours, shape, type, space, target size, motion). Standalone, they resolve to the site's tokens in light, and in dark to a palette of the app's own made from the site's hardware-bay colours. No component names a site token or a raw colour. This layer is what ADR-0026 swaps inside Home Assistant.
4. **What the app adds to the brand,** recorded in this repository's `DESIGN.md`: the dark palette; status colours for warning and failure beside the site's green, used for marks, borders and failure text, never as the only cue; a fixed rem type scale at about 1.2 in place of the site's fluid sizes; and component rules for an app (controls in the sans face, the mono face for timecodes, counts, logs, table heads and status labels).
5. **Contrast is a property of the tokens.** Every text and background pair the app layer defines is at least 4.5:1, and every status mark and control boundary at least 3:1, in light and dark. `DESIGN.md` lists the ratios.
6. **Fonts are served by Boardtape,** never by an outside service. They are WOFF2 files bundled by Vite, so they do not count against UI-8's JavaScript budget. Their licence and attribution ship with the UI at `licenses/fonts/`, and `REUSE.toml`, `LICENSES/OFL-1.1.txt` and `THIRD_PARTY_LICENSES.md` record them.

## Consequences

- The app and the site show one brand. A change to the site's tokens reaches the app only when someone moves the pin and reviews the result.
- The UI gains about 223 kB of font files, loaded once and cached. First paint uses the fallback faces until they arrive (`font-display: swap`, set by the site).
- The SIL Open Font Licence 1.1 joins the repository's licences. The fonts must stay unmodified to keep their names; the copy never changes them.
- A component that needs a new colour adds a `--bt-*` token with a light and a dark value that meet decision 5, and, for ADR-0026, a Home Assistant value.
- Revisit when the site publishes a dark palette of its own (then the app's dark values should come from the copy too), or if the site moves its files.
