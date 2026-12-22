// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// ARC-6 and UI-2 (PRD-0001) in a real layout: a long title, and the long path
// in the library it gives, wrap at 360 pixels with the whole value shown, and
// nothing scrolls sideways; timecodes use tabular numerals. All data is
// synthetic.

import type { Page } from "@playwright/test";

import { publishSet, PUBLISHED_WITHIN_MS } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { libraryFiles } from "../harness/library-files";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

// A word longer than a phone is wide, among ordinary ones.
const WORD = "SyntheticUnbrokenTitleWordLongerThanAnyPhoneIsWide";
const TITLE = `Synthetic ${"Very Long ".repeat(8)}${WORD} Closing Set`;

// What the element shows: all of its text, on more than one line, every line
// inside the window and none cut at a block's edge, and no part of the page
// past the window. The lines are the text's own boxes, which an inline link
// has too.
async function wrapped(page: Page, selector: string, text: string) {
  const shown = page.locator(selector, { hasText: text }).first();
  await expect(shown).toBeVisible();
  const box = await shown.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const rects = [...range.getClientRects()].filter((r) => r.width > 0);
    const block = getComputedStyle(el).display !== "inline";
    return {
      clipped: block && el.scrollWidth > el.clientWidth + 1,
      lines: new Set(rects.map((r) => Math.round(r.top))).size,
      left: Math.min(...rects.map((r) => r.left)),
      right: Math.max(...rects.map((r) => r.right)),
    };
  });
  expect(box.clipped, `${selector} is cut at its edge`).toBe(false);
  expect(box.lines, `${selector} wraps`).toBeGreaterThan(1);
  expect(box.left).toBeGreaterThanOrEqual(0);
  expect(box.right).toBeLessThanOrEqual(page.viewportSize()!.width);
  const sideways = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(sideways, "the page scrolls sideways").toBeLessThanOrEqual(0);
}

test("a long title and its long path wrap at 360 pixels, shown in full (ARC-6)", async ({ page, instance, signedIn }) => {
  void signedIn;
  test.setTimeout(2 * PUBLISHED_WITHIN_MS + 30_000);
  const { performanceId, folder } = await publishSet(page.request, instance);
  const edited = await page.request.patch(`/api/v1/performances/${performanceId}`, { data: { title: TITLE } });
  expect(edited.status(), await edited.text()).toBe(200);
  let path = "";
  await expect
    .poll(
      async () => {
        path = Object.keys(await libraryFiles(folder)).find((f) => f.endsWith(".m4a") && f.includes(WORD)) ?? "";
        return path;
      },
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .not.toBe("");

  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto("/archive");
  await wrapped(page, ".archive-list td a", TITLE);

  await page.goto(`/archive/${performanceId}`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TITLE);
  await wrapped(page, "h1", TITLE);
  await wrapped(page, ".archive-path", path);

  // Timecodes use tabular numerals: the chapter plan's start times, in the font
  // Boardtape serves for them.
  const starts = page.getByRole("region", { name: "Chapter plan" }).locator("td.tc");
  await expect(starts).not.toHaveCount(0);
  for (const start of await starts.all()) {
    const numerals = await start.evaluate((el) => getComputedStyle(el).fontVariantNumeric);
    expect(numerals).toContain("tabular-nums");
  }
});
