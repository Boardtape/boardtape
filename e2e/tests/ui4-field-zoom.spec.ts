// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-4 on a phone: Safari on an iPhone zooms the page into a field whose text is
// under 16 pixels when the field takes the focus, and leaves it zoomed. No engine
// here does that, so this measures the cause: on a touch screen no field of any
// screen has smaller text, standalone and inside Home Assistant, whose own text
// is 14 pixels. Nor may the page stop a person from zooming it (UI-3).

import { fillArchive, PUBLISHED_WITHIN_MS } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { zoomedFields } from "../harness/measure";
import { screens, settled, sideways } from "../harness/screens";
import { installStandInSource } from "../harness/stand-in-source";

// A touch screen, which the browser reports as a coarse pointer.
test.use({ hasTouch: true, instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);

test("on a touch screen, no field is small enough for an iPhone to zoom into it", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const zoomed: Record<string, string[]> = {};
  for (const [path, text] of screens(filled)) {
    await page.goto(path);
    await settled(page, text);
    expect.soft(await sideways(page), `${path} scrolls sideways`).toBe(0);
    const found = await zoomedFields(page);
    if (found.length > 0) zoomed[path] = found;
  }
  expect.soft(zoomed, "standalone").toEqual({});

  const inside: Record<string, string[]> = {};
  for (const [path, text] of screens(filled)) {
    const frame = await openInHomeAssistant(page, path, LIGHT);
    await settled(frame, text);
    expect.soft(await sideways(frame), `${path} inside Home Assistant scrolls sideways`).toBe(0);
    const found = await zoomedFields(frame);
    if (found.length > 0) inside[path] = found;
  }
  expect.soft(inside, "inside Home Assistant").toEqual({});

  // Signed out: the sign-in page.
  await page.context().clearCookies();
  await page.goto("/archive");
  await expect(page.getByLabel("Username")).toBeVisible();
  expect.soft(await zoomedFields(page), "the sign-in page").toEqual([]);

  // Zooming by hand stays possible.
  await expect(page.locator('meta[name="viewport"]')).not.toHaveAttribute("content", /user-scalable|maximum-scale/);
});
