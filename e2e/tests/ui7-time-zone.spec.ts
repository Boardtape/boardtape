// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-7 as a browser draws it: a time is shown in the browser's zone, set here
// to one that is not the server's, with its datetime in UTC, and the zone is
// named in a hint on hover and on keyboard focus, which Escape hides (WCAG
// 1.4.13). The time is the audit log's, on the security section of Settings:
// a table, so the hint is seen not to be cut off by it. The component's own
// test, and each screen's, are in web/src (components/Time.test.tsx).

import { expect, test } from "../harness/fixtures";

const ZONE = "Asia/Tokyo";
const NAMED = "Japan Standard Time (Asia/Tokyo)";

test.use({ timezoneId: ZONE, locale: "en-GB" });

test("a time names its zone on hover and on focus, and Escape hides it", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings/security");
  const log = page.getByRole("table", { name: "Audit log, newest first" });
  const shown = log.locator(".time").first();
  await expect(shown).toBeVisible();

  const time = shown.locator("time");
  const utc = await time.getAttribute("datetime");
  expect(utc).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$/);
  // The text is the moment in the browser's zone, as the browser writes it.
  const expected = await page.evaluate(
    (at) => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" }).format(new Date(at)),
    utc!,
  );
  await expect(time).toHaveText(expected);
  // A screen reader reads the zone with the time.
  await expect(shown).toHaveText(`${expected}, ${NAMED}`);

  const hint = shown.locator(".time-zone-hint");
  await expect(hint).toBeHidden();

  await shown.hover();
  await expect(hint).toBeVisible();
  await expect(hint).toHaveText(NAMED);
  // In the top layer, below the time, and not cut off by the table.
  expect(await hint.evaluate((el) => el.matches(":popover-open"))).toBe(true);
  const [at, box] = [await shown.boundingBox(), await hint.boundingBox()];
  expect(box!.y).toBeGreaterThanOrEqual(at!.y + at!.height);
  expect(await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.className, { x: box!.x + 4, y: box!.y + 4 })).toBe(
    "time-zone-hint",
  );
  // The pointer can move onto the hint, and it stays (hoverable).
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2, { steps: 5 });
  await expect(hint).toBeVisible();
  // Escape hides it without moving the pointer (dismissible).
  await page.keyboard.press("Escape");
  await expect(hint).toBeHidden();
  await page.mouse.move(0, 0);

  // The keyboard reaches it: the time is a stop in the tab order.
  await shown.focus();
  await expect(shown).toBeFocused();
  await expect(hint).toBeVisible();
  await expect(hint).toHaveText(NAMED);
  await page.keyboard.press("Escape");
  await expect(hint).toBeHidden();
  await page.keyboard.press("Tab");
  await expect(shown).not.toBeFocused();
  await expect(hint).toBeHidden();
});
