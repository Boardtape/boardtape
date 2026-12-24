// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 with the pointer over a button (#480): a hovered button's text still
// meets WCAG AA against its hover fill, standalone in light and dark, and
// inside Home Assistant: in its default light and dark themes, in themes whose
// secondary text does not, in themes whose hover fill is further from the
// default one, and when Home Assistant's dark mode cannot be read and the
// system's scheme is the other one. The other contrast checks measure each
// screen as it loads, with no button hovered. Home Assistant is a stand-in
// (harness/home-assistant.ts), not the real one.

import type { Frame, Page } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS, type FilledArchive } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import {
  DARK,
  DIM_SECONDARY_DARK,
  type HomeAssistantTheme,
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

// Hover fills darker in a light theme, and lighter in a dark one, than Home
// Assistant's defaults (#e6e6e6 and #202020), near the ends of the range that
// home-assistant.css is sized for (#b6b6b6 and #363636).
const DARKER_FILL_LIGHT: HomeAssistantTheme = {
  dark: false,
  variables: { ...LIGHT.variables, "--ha-color-fill-neutral-quiet-hover": "#bdbdbd" },
};
const LIGHTER_FILL_DARK: HomeAssistantTheme = {
  dark: true,
  variables: { ...DARK.variables, "--ha-color-fill-neutral-quiet-hover": "#333333" },
};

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
  for (const [name, theme, system] of [
    ["default light", LIGHT, "light"],
    ["default dark", DARK, "dark"],
    ["pale secondary text", PALE_SECONDARY_LIGHT, "light"],
    ["dim secondary text", DIM_SECONDARY_DARK, "dark"],
    ["a darker hover fill", DARKER_FILL_LIGHT, "light"],
    ["a lighter dark hover fill", LIGHTER_FILL_DARK, "dark"],
    ["light, its dark mode unread, a dark system", { ...LIGHT, dark: null }, "dark"],
    ["dark, its dark mode unread, a light system", { ...DARK, dark: null }, "light"],
  ] as const) {
    await page.emulateMedia({ colorScheme: system });
    for (const [path, text] of screens(filled)) {
      const frame = await openInHomeAssistant(page, path, theme);
      await settled(frame, text);
      const found = await lowHoverContrast(frame);
      if (found.length > 0) low[`${path}, ${name}`] = found;
    }
  }
  expect(low).toEqual({});
});
