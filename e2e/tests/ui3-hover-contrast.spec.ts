// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 with the pointer over a button (#480): a hovered button's text still
// meets WCAG AA against its hover fill, standalone in light and dark, and
// inside Home Assistant in its default light and dark themes and in themes
// whose secondary text does not. The other contrast checks measure each screen
// as it loads, with no button hovered. Home Assistant is a stand-in
// (harness/home-assistant.ts), not the real one.

import type { Frame, Page } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS, type FilledArchive } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import {
  DARK,
  DIM_SECONDARY_DARK,
  LIGHT,
  openInHomeAssistant,
  PALE_SECONDARY_LIGHT,
} from "../harness/home-assistant";
import { lowHoverContrast } from "../harness/measure";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
// The archive waits up to PUBLISHED_WITHIN_MS for its set, then a minute for
// the screens.
test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);

// Screens with many buttons: a set's page, the list of plugin instances, and a
// player's page with its form.
function screens({ performanceId, playerId }: FilledArchive): [path: `/${string}`, settled: string][] {
  return [
    [`/archive/${performanceId}`, "Latest jobs"],
    ["/settings/plugins", "Installed plugins"],
    [`/settings/players/${playerId}`, "library sources could not be listed"],
  ];
}

async function settled(where: Page | Frame, text: string): Promise<void> {
  await where.getByText(text).first().waitFor();
  await where.evaluate(() => document.fonts.ready.then(() => undefined));
}

test("a hovered button's text meets WCAG AA, standalone and inside Home Assistant", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const low: Record<string, string[]> = {};
  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    for (const [path, text] of screens(filled)) {
      await page.goto(path);
      await settled(page, text);
      const found = await lowHoverContrast(page);
      if (found.length > 0) low[`standalone ${scheme} ${path}`] = found;
    }
  }
  for (const [name, theme] of [
    ["default light", LIGHT],
    ["default dark", DARK],
    ["pale secondary text", PALE_SECONDARY_LIGHT],
    ["dim secondary text", DIM_SECONDARY_DARK],
  ] as const) {
    for (const [path, text] of screens(filled)) {
      const frame = await openInHomeAssistant(page, path, theme);
      await settled(frame, text);
      const found = await lowHoverContrast(frame);
      if (found.length > 0) low[`${path}, ${name}`] = found;
    }
  }
  expect(low).toEqual({});
});
