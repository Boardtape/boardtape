<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Product

<!-- impeccable:product-schema 1 -->

This file gives design tools (Impeccable, and agents using it) the product facts behind Boardtape's web UI. It summarises [PRD-0001](docs/prd/0001-phase1-v0.1.md) and the ADRs it cites; it adds no requirement. Where the two disagree, the PRD wins and this file is corrected. The product owner asked for this file to be drawn from PRD-0001 rather than from a fresh interview (2026-12-19).

## Platform

web

## Users

- **Home Assistant user, the launch audience.** Runs Home Assistant OS, often on a Raspberry Pi or a Home Assistant appliance, and very likely Music Assistant. Installs software from Home Assistant, not from a shell, and may never have used Docker. Opens Boardtape from the Home Assistant sidebar, on a phone as often as on a desktop, without a second sign-in. Their job: get a live set into Music Assistant, chaptered, and see when something went wrong.
- **Administrator, standalone.** Runs Boardtape on a NAS, a mini PC or a Raspberry Pi with Docker Compose or a native install. Comfortable with a `.env` file and a terminal, and already runs a media server. Their job: add sets without the terminal, trust that the library is never left half-written, and understand any failure without reading source code.
- **Local operator.** The same person at a shell: bootstraps, migrates, diagnoses and recovers from the command line. Not a UI user, but the UI's error text must agree with what the CLI says.

v0.1 has one human role. Friends and family who browse are Phase 2.

## Product Purpose

Boardtape archives live performances: DJ sets, concerts, festival streams and radio sessions. It downloads a recording, attaches a tracklist, and publishes one continuous `.m4a` with embedded chapters, a CUE sidecar, tags and artwork into a media library, then tells the media server to refresh. Playback stays in the media server.

Success for v0.1 (PRD-0001 section 3): a pasted URL becomes a published, chaptered file with no terminal use after setup; a 1001tracklists page becomes chapters in one bookmarklet click and one confirmation; subscriptions keep the library current unattended; every failure shows a cause, a hint and, where it applies, a retry. On Home Assistant OS, a user goes from installing the app to a set playing in Music Assistant without leaving Home Assistant.

## Positioning

A self-hosted, open-source archiver for live sets that treats the tracklist as first-class: the set stays one gapless file, and its tracklist becomes chapters and a CUE sheet that Music Assistant and other players read. It never streams or plays audio itself, and it never writes a partial file into the library.

## Operating Context

- **Four screens:** Archive (performances, the chapter editor and subscriptions), which the UI opens on, Add (by URL or tracklist), Activity (live jobs) and Settings, plus first-run setup and sign-in.
- **Inside Home Assistant:** served through Ingress in an `<iframe>` on Home Assistant's own origin, under a per-session path prefix, beside Home Assistant's sidebar and toolbar ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md)). The standalone masthead gives way to a compact screen switcher (HA-7).
- **Standalone:** a browser on the local network, usually behind a TLS reverse proxy when exposed further.
- **Neighbouring tools:** the 1001tracklists bookmarklet, Music Assistant, YouTube, the user's media server.
- **Usage scene:** short visits. Paste a URL, confirm, come back later to see it published or failed. Long sessions happen only in the chapter editor.

## Capabilities and Constraints

- React, TypeScript and Vite, served by the API process ([ADR-0001](docs/adr/0001-architecture.md)).
- Every screen works from 360 pixels wide upward; tables that do not fit become stacked cards; nothing scrolls sideways except logs and preformatted text (UI-2).
- Chrome, Firefox and Safari, the two latest majors, desktop and mobile (UI-4).
- At most 300 kB of JavaScript, compressed, on first load (UI-8).
- Content Security Policy with no `'unsafe-inline'` and no inline script or style (ADR-0023 decision 11).
- Each screen has its own URL; destructive actions confirm and say what happens to files; times show in the browser's zone (UI-5 to UI-7).
- No outside services: fonts and assets are served by Boardtape itself.
- English only in v0.1.
- Terminology: *performance* (one set or show), *recording*, *tracklist*, *chapter*, *library*, *publication*, *job*, *subscription*, *source*, *player*. Home Assistant's add-ons are *apps* since 2026.
- **Decided on 2026-12-19** (PRD-0001 revision 13): outside Home Assistant the UI uses the boardtape.org brand (UI-1, #192); inside Home Assistant it uses Home Assistant's design (HA-7, HA-13, #193). Inside Home Assistant, UI-3, UI-6 and British spelling still apply.

## Brand Commitments

- The name is **Boardtape**: one word, capital B only, never plural.
- The tagline is **Bring the show home.**, spelled exactly so: capital B, everything else lowercase, ending with a period, also inside a title such as `Boardtape: Bring the show home.`. It never stands alone: a plain line close to it says that Boardtape is a free, open-source, self-hosted audio archiver for DJ sets, concerts, festival streams and radio sessions. Boardtape does not sell tickets, stream concerts or save video. See the Tagline section of [DESIGN.md](DESIGN.md#tagline).
- Boardtape, the software, is an **archiver**, never "an archive". The **archive** is what it creates: the user's collection of recordings.
- The brand is defined by the [boardtape.org](https://github.com/Boardtape/boardtape.org) design system (its `DESIGN.md`): the 16 by 20 pixel "B" mark, Overused Grotesk and Commit Mono, Broadcast Cobalt on putty neutrals, square geometry and no shadows. The app's standalone UI derives from it; see this repository's `DESIGN.md`.
- Inside Home Assistant, Boardtape sets its own tokens aside and takes Home Assistant's design: its theme, typeface, shapes, spacing and type on Boardtape's own components, and it keeps matching as they change (HA-7, HA-13).
- Voice: plain, exact and calm. American English (ADR-0033). No emojis anywhere.

## Evidence on Hand

- Brand marks, lockups and the Home Assistant icon pack: `boardtape.org/public/assets/brand/`.
- No real user content may appear in the product, tests or mock-ups: use synthetic artist names, set titles and video IDs only (AGENTS.md).
- No testimonials, usage numbers or benchmarks exist; do not invent any.

## Product Principles

1. **The library is sacred.** The UI never suggests a file is published before it is, and says what will happen to files before any destructive action.
2. **Failures explain themselves.** Every error has a cause, a hint and a next step, in words the Home Assistant user understands without a terminal.
3. **Short visits.** The common path, paste and confirm, takes seconds; status is readable at a glance from a phone.
4. **Fit the host.** Inside Home Assistant, Boardtape behaves like part of Home Assistant; standalone, it is unmistakably Boardtape.
5. **Truthful about scope.** The UI shows what exists in v0.1 and nothing that is not built.

## Accessibility & Inclusion

WCAG 2.2 level AA (UI-3): every action operable by keyboard with a visible focus indicator; status never conveyed by colour alone; form errors tied to their fields and announced; live job updates never steal focus; motion respects the reduced-motion preference; pointer targets at least 44 by 44 CSS pixels.
