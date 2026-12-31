<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0026: Inside Home Assistant, the UI takes Home Assistant's design

- **Status:** accepted (2026-12-19). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes what users see, which needs the change request [#193](https://github.com/Boardtape/boardtape/issues/193) against HA-7, and it widens what the UI reads from Home Assistant's page, a security boundary that [ADR-0023](0023-serving-inside-home-assistant.md) set. Superseded in part by [ADR-0033](0033-american-english.md) (2026-12-31): the acceptance's decision 2 and the spelling clause of point 6 below, on British spelling in the UI's text.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-7 and HA-13 (revision 13, from [#193](https://github.com/Boardtape/boardtape/issues/193)), with UI-3 and UI-6.
- **Supersedes:** the fourth use in [ADR-0023](0023-serving-inside-home-assistant.md) decision 25 (read `hass.themes.darkMode` "and keep its own accent"). The rest of decision 25 stands: one module names `window.top` and `window.parent`, and a test fails on any other.
- **Builds on:** [ADR-0025](0025-design-system.md), whose `--bt-*` token layer this decision swaps.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

On 2026-12-19 the product owner set the goal: when Boardtape is installed in Home Assistant, it sets all its own tokens aside, matches Home Assistant's design and guidelines exactly, and keeps matching as they change. #193 records what the sources say (Home Assistant frontend release `20261125.7`, and https://contributors.home-assistant.io/design/). In short:

- Home Assistant gives an Ingress app no theme. Its `home-assistant/properties` message carries the route, `narrow` and safe-area insets only.
- The app's frame is on Home Assistant's origin. Home Assistant's defaults are rules on its `<html>`, and `applyThemesOnElement` writes a user's theme, dark mode and colours inline on that element, so the computed variables there are the active theme.
- Home Assistant promises nothing about its variables: "Variables can be renamed or removed in any release". They are defined in `src/resources/theme/` of `home-assistant/frontend`. No package publishes them.
- Its typeface is Roboto, self-hosted from `roboto-fontface` 0.10.0. Those `@font-face` rules do not reach the frame.
- Music Assistant keeps its own design and does not follow Home Assistant's theme.

## Options

1. **Keep Boardtape's look, in Home Assistant's light or dark** (ADR-0023 as it stands). Safe, and not the goal.
2. **Hard-code Home Assistant's default colours.** Matches only the default theme, and drifts with every frontend release.
3. **Read Home Assistant's `hass` object** (`hass.themes`, `hass.selectedTheme`). It names the theme, but not its values, and it is internal state with access to far more than colours.
4. **Use Home Assistant's own web components** (`ha-*`, Web Awesome) in the frame. An exact match, at the cost of Lit and Web Awesome in the bundle (beyond UI-8's 300 kB), and components that are internal to Home Assistant's frontend and change without notice.
5. **Read a fixed list of Home Assistant's theme variables from its page, check each value, and map Boardtape's tokens onto them** (chosen). It follows any theme a user picks and changes with it, and a CI check names every variable that Home Assistant renames.

## Decision

Accepted on 2026-12-19 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #193](https://github.com/Boardtape/boardtape/issues/193#issuecomment-7870881821). The parts on this ADR:

> - HA-7: accepted, with "the components and patterns of Home Assistant's published design guidelines" read as Home Assistant's shapes, spacing and type on Boardtape's own components. Boardtape does not embed Home Assistant's web components (ADR-0026, option 4). Revisit if Home Assistant publishes its tokens or components as a package.
> - HA-13: accepted as proposed.
> - Decision 1, Music Assistant: as recommended. Inside Home Assistant, follow Home Assistant.
> - Decision 2, UI text: as recommended. British spelling everywhere.
> - Decision 3, confirmations: as recommended. Keep UI-6, using Home Assistant's dialog pattern.
> - Decision 4, contrast: UI-3 wins, and applies to touch targets too (44 px minimum). Where a pair in the user's theme falls below WCAG AA, Boardtape keeps that colour's hue and moves only its lightness, as far as AA needs. This replaces "use the nearest of its tokens that passes", which a custom theme may not have.
> - ADR-0026 is accepted, including its widening of ADR-0023 decision 25: the UI may read the listed theme variables from Home Assistant's page, values only and checked before use, with the Content Security Policy unchanged.
> - Before #196 merges, the UI is checked inside Home Assistant on the development VM, in light, dark and one custom theme.

1. **What is read.** `web/src/theme/home-assistant/variables.json` lists the variables the UI reads, each with its kind (colour, length, font, number), and names the Home Assistant frontend release they are checked against. The UI reads them from `getComputedStyle` on Home Assistant's `<html>`, and nothing else from Home Assistant's page beyond ADR-0023's other uses: not its `hass` object, storage, tokens or cookies.
2. **What is used.** A value is copied only if it is valid for its kind (`CSS.supports`) and contains nothing that could load a resource, refer to another variable or end a declaration (`url(`, `image`, `var(`, `attr(`, `env(`, a comment, `;`, `{`, `}`, `<`, `>`, `\`, `@` or `!`), and is at most 120 characters. The Content Security Policy is unchanged (ADR-0023 decision 11): values are set through the CSSOM, with `style.setProperty`, which it allows, and `img-src` and `font-src` stay `'self'`.
3. **Where it goes.** `theme.tsx` sets `data-host="home-assistant"` on the frame's `<html>` and copies each value there under Home Assistant's own name. `web/src/theme/home-assistant.css` maps every `--bt-*` token to a Home Assistant variable, with Boardtape's own value as the fallback for one that could not be read. Components keep using only `--bt-*` tokens (ADR-0025 decision 3); the shapes, type and spacing that differ between the two designs are tokens too (button, control, card and dialog radii, rule widths, label case and face, content width).
4. **When it is read.** Before the first paint; when a mutation observer sees Home Assistant rewrite its `<html>` style or its colour-scheme `<meta>`; when the page is shown again; and every 2 seconds while it is shown, as for dark mode today. A theme change applies without a reload.
5. **The typeface.** Boardtape serves Roboto from the same package and version as Home Assistant, `roboto-fontface` 0.10.0 (Apache-2.0), declared in `home-assistant.css`. A browser fetches it only inside Home Assistant.
6. **Where PRD-0001 and Home Assistant's guidelines differ, PRD-0001 wins**, as #193 decided: pointer targets stay at least 44 by 44 pixels (UI-3), destructive actions confirm (UI-6) in Home Assistant's dialog style, and the UI's text keeps British spelling. Text and focus pairs meet WCAG AA: where a theme's pair does not, the colour keeps its hue and chroma and moves only in OKLCH lightness, with CSS relative colour, as far as AA needs. Home Assistant's own defaults need it today: white on its primary blue measures 3.26:1, its error red on its light background 4.11:1, and its focus ring 2.76:1.
7. **Keeping up (HA-13).** CI's lint job checks out `home-assistant/frontend` at the listed release (`src/resources/theme` only) and runs `scripts/check_home_assistant_theme.py`, which fails when a listed variable is no longer defined there. Renovate opens a pull request for each new frontend release, so a rename shows up as a failing check on that pull request, before any Boardtape release ships with it. Whoever moves the release also opens the UI in the development VM's Home Assistant ([development VM](../development/home-assistant-dev-vm.md)) in light, dark and one custom theme.
8. **Music Assistant.** Inside Home Assistant the UI follows Home Assistant, not Music Assistant, whose frontend keeps its own design. Music Assistant's design concerns how published sets appear there, which PRD-0001's publication requirements already cover.

## Consequences

- Inside Home Assistant, Boardtape looks like part of it in any theme a user installs, and follows a change of theme at once.
- The UI depends on undocumented Home Assistant internals: where the variables are computed, and their names. If Home Assistant moves its theme off `<html>`, every value falls back to Boardtape's own and the UI still works; the release checks inside Home Assistant (PRD-0001 11.2) would show it.
- A value from Home Assistant's page now styles Boardtape's frame. Decision 2 limits it to plain values of a known kind; a script that could change those values on Home Assistant's page could already act as the user (ADR-0023's security notes), so this adds no new power.
- Roboto adds about 195 kB of font files, served only inside Home Assistant.
- Boardtape's components approximate Home Assistant's (pill buttons, 12-pixel cards, Roboto, its colours and spacing) with Boardtape's own HTML. They are not Home Assistant's components, so details such as ripples and exact heights can differ. Revisit if Home Assistant publishes its design tokens or components as a package, or a documented theme hook for Ingress apps.
