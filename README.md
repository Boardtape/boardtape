<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Prototypes for the UX and UI redesign spike

This branch holds four clickable prototypes and nothing else. It is not product code, shares no history with `main`, and is not meant to be merged. The prototypes belong to the spike report `docs/spikes/2026-12-ux-redesign.md` on `main` ([issue 632](https://github.com/Boardtape/boardtape/issues/632)), which says what they propose and why.

## Open them

Download this branch (Code, then Download ZIP), unpack it, and open `prototypes/index.html` in a browser. Nothing is installed and nothing is sent anywhere.

Some previews do not load a page's local script. For those, run `python3 -I build-single.py` in `prototypes/`: it writes one self-contained file per prototype to `prototypes/single/`.

| Page | Shows |
|---|---|
| `ha-first-run.html` | First run inside Home Assistant: library, Music Assistant, first recording, listen. |
| `standalone-first-run.html` | First run standalone: reaching setup, administrator, library, media server, first recording. |
| `chapters.html` | Giving a recording its chapters, including a tracklist that has no start times. |
| `repair.html` | Needs attention, and fixing something that failed. |

## What they are and are not

- Static pages. Every check, download and connection is simulated. The **Prototype options** panel at the top of each page chooses how each one turns out, and switches between light and dark.
- All names, titles and numbers are invented.
- They show structure, order and words. Spacing and visual detail are not final.
- Several things shown do not exist in Boardtape: the guided first run, pasting a list of times, marking times while listening, the "Needs attention" list, and a choice of media server by name. The report lists each as a candidate change request.
- The fields shown for Jellyfin, Plex and Navidrome are placeholders, not instructions for those servers.

## Licences

The prototypes are AGPL-3.0-or-later, as Boardtape is. The fonts in `prototypes/fonts/` are copies of the ones Boardtape's UI ships: Overused Grotesk and Commit Mono (OFL-1.1) and Roboto (Apache-2.0). `REUSE.toml` and `prototypes/fonts/ATTRIBUTION.txt` give the details.
