// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-2 (PRD-0001) at the widths between a phone's and a desktop's, which the
// projects of playwright.config.ts leave out: a table that does not fit becomes
// cards, so no screen scrolls sideways, standalone or in the look it has inside
// Home Assistant. Activity's table, the widest, did from 673 to 1056 pixels
// (#575). All data is synthetic.

import type { Frame, Page } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { screens, settled, sideways } from "../harness/screens";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);

// On both sides of where tables become cards: 672 and 673 for most, 1056 and
// 1057 for Activity's, which has 16 pixels of page beside it left and right.
const WIDTHS = [360, 672, 673, 768, 820, 940, 1024, 1056, 1057, 1184];
// A library's name with nowhere to break, longer than its column in Activity.
const LIBRARY = "SyntheticUnbrokenLibraryNameLongerThanItsColumn";

const PLACES = ["standalone", "inside Home Assistant"] as const;

async function open(page: Page, where: (typeof PLACES)[number], path: `/${string}`): Promise<Page | Frame> {
  if (where === "inside Home Assistant") return openInHomeAssistant(page, path, LIGHT);
  await page.goto(path);
  return page;
}

const stacked = (ui: Page | Frame) =>
  ui.getByRole("table", { name: "Jobs, newest first" }).evaluate((table) => getComputedStyle(table).display !== "table");

test("no screen scrolls sideways at the widths between a phone and a desktop", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  for (const where of PLACES) {
    for (const [path, text] of screens(filled)) {
      const ui = await open(page, where, path);
      await settled(ui, text);
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 });
        expect.soft(await sideways(ui), `${path} ${where} at ${width} scrolls sideways`).toBe(0);
      }
    }
  }
});

test("Activity's jobs are cards until all their columns fit, with a long library name too", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const renamed = await page.request.patch(`/api/v1/libraries/${filled.libraryId}`, { data: { name: LIBRARY } });
  expect(renamed.status(), await renamed.text()).toBe(200);
  for (const where of PLACES) {
    const ui = await open(page, where, "/activity");
    await settled(ui, "Waits for");
    await expect(ui.getByRole("cell", { name: LIBRARY }).first()).toBeVisible();
    for (const width of WIDTHS) {
      await page.setViewportSize({ width, height: 900 });
      expect.soft(await sideways(ui), `${where} at ${width} scrolls sideways`).toBe(0);
      expect.soft(await stacked(ui), `${where} at ${width}: cards`).toBe(width <= 1056);
    }
  }
});
