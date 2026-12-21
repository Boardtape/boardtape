// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's sections (PRD-0001 CFG-1, UI-5): each has an address
// that the real server answers, so a reload or a shared link returns to it.

import { expect, test } from "../harness/fixtures";

test("a section of Settings is reached from the navigation, and a reload returns to it", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings");
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  await sections.getByRole("link", { name: "Subscriptions" }).click();
  await expect(page).toHaveURL(/\/settings\/subscriptions$/);

  for (const again of [() => page.reload(), () => page.goto("/settings/subscriptions")]) {
    await again();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "Subscriptions" })).toBeVisible();
    await expect(sections.getByRole("link", { name: "Subscriptions" })).toHaveAttribute("aria-current", "page");
  }

  await page.goto("/settings/no-such-section");
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
});
