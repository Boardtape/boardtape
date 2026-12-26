// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Inside Home Assistant the screen switcher is the first thing on every
// screen, at every width, and who signed the user in stands after it (HA-7).

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";

test("inside Home Assistant, the screen switcher comes before the line about signing in", async ({ page, signedIn }) => {
  void signedIn;
  // Each side of the two widths at which the layout changes, 480 and 640.
  for (const width of [360, 480, 500, 640, 660, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    const frame = await openInHomeAssistant(page, "/archive", LIGHT);
    const switcher = frame.getByRole("navigation", { name: "Screens" });
    const note = frame.getByText("Signed in through Home Assistant");
    await expect(note).toBeVisible();
    const nav = (await switcher.boundingBox())!;
    const line = (await note.boundingBox())!;
    // Above the line, or before it in the same row.
    const first = nav.y + nav.height <= line.y || (nav.x + nav.width <= line.x && nav.y <= line.y);
    expect.soft(first, `at ${width}: switcher ${JSON.stringify(nav)}, line ${JSON.stringify(line)}`).toBe(true);
    const sideways = await frame.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect.soft(sideways, `at ${width}, scrolls sideways`).toBe(0);
  }
});
