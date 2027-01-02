// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Every screen of a filled archive (harness/archive.ts), for a test that
// measures them all. Add a new screen here.

import type { Frame, Page } from "@playwright/test";

import type { FilledArchive } from "./archive";

export type Screen = [path: `/${string}`, settled: string];

// Each screen, and a text that is there once it has loaded.
export function screens({ libraryId, performanceId, waitingJobId, playerId }: FilledArchive): Screen[] {
  return [
    ["/add", "Or paste the tracklist"],
    [`/add/attach/${performanceId}`, "Or paste the tracklist"],
    // The bookmarklet's addresses, which lead to Add.
    ["/ingest", "Or paste the tracklist"],
    ["/ingest/bookmarklet", "Or paste the tracklist"],
    ["/activity", "Waits for"],
    [`/activity/${waitingJobId}`, "Waits for"],
    ["/archive", "Published"],
    ["/archive/subscriptions", "No subscriptions yet"],
    [`/archive/${performanceId}`, "Latest jobs"],
    [`/archive/${performanceId}/editor`, "Chapter plan"],
    ["/settings/libraries", "{performer}/{date}"],
    ["/settings/libraries/new", "For example"],
    [`/settings/libraries/${libraryId}`, "checked only when you ask"],
    ["/settings/players", "Choose a library source"],
    ["/settings/players/new/music_assistant", "Add Music Assistant"],
    [`/settings/players/${playerId}`, "library sources could not be listed"],
    ["/settings/diagnostics", "Copy the report"],
    ["/settings/sources", "PO-token sidecar address"],
    ["/settings/plugins", "Installed plugins"],
    ["/settings/bookmarklet", "Make bookmarklet"],
    ["/settings/security", "Audit log, newest first"],
    ["/settings/plugins/new/player/webhook", "Set up webhook"],
    ["/settings/plugins/new/source/youtube", "Set up youtube"],
  ];
}

export async function settled(where: Page | Frame, text: string): Promise<void> {
  await where.getByText(text).first().waitFor();
  await where.evaluate(() => document.fonts.ready.then(() => undefined));
}

// How many pixels wider than its window a page is: 0 unless it scrolls sideways.
export const sideways = (where: Page | Frame) =>
  where.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
