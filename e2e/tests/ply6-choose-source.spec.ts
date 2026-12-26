// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Connecting Music Assistant by following only the screen (PLY-6, CFG-11): the
// form names the steps, the list of library sources is in view once the player
// is created, and the list of players links to it until one is chosen.
// Standalone and inside the stand-in for Home Assistant. No Music Assistant
// answers here: its library sources are answered by the test, the rest by the
// real server. All data is synthetic.

import type { Frame, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { lowContrast, smallTargets } from "../harness/measure";

const source = (id: string, name: string) => ({
  id: `filesystem_local--${id}`,
  name,
  domain: "filesystem_local",
  available: true,
  content_type: "music",
  folders: ["Synthetic Artist One", "Synthetic Artist Two"],
  chosen: false,
});

async function expectFits(ui: Page | Frame): Promise<void> {
  expect(await smallTargets(ui)).toEqual([]);
  expect(await lowContrast(ui)).toEqual([]);
  const sideways = await ui.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(sideways, "scrolls sideways").toBe(0);
}

for (const where of ["standalone", "inside Home Assistant"] as const) {
  test(`${where}, the screen leads from a new Music Assistant player to its library source`, async ({ page, signedIn }) => {
    void signedIn;
    const open = async (path: `/${string}`): Promise<Page | Frame> => {
      let ui: Page | Frame = page;
      if (where === "inside Home Assistant") ui = await openInHomeAssistant(page, path, LIGHT);
      else await page.goto(path);
      // After the stand-in's own routes, which would answer first otherwise.
      await page.route("**/library-sources", (route) =>
        route.fulfill({ json: { items: [source("synthetic1", "My Own Music"), source("synthetic2", "Synthetic Sets")] } }),
      );
      return ui;
    };

    let ui = await open("/settings/players/new/music_assistant");
    await expect(ui.getByRole("listitem").filter({ hasText: "add a Local files source" })).toBeVisible();
    await expectFits(ui);
    await ui.getByLabel("Name", { exact: true }).fill("Synthetic Player");
    // Port 1 of this computer: nothing answers there.
    await ui.getByLabel("Address", { exact: true }).fill("http://127.0.0.1:1");
    await ui.getByLabel("Token", { exact: true }).fill("synthetic-token-0001");
    await ui.getByRole("button", { name: "Create" }).click();

    // The list follows the line that asks for a choice, one screen down at most.
    const said = ui.getByText("Added Synthetic Player. Now choose its library source");
    await expect(said).toBeVisible();
    const choice = ui.getByRole("radio", { name: "Synthetic Sets" });
    await expect(choice).toBeVisible();
    const apart = (await choice.boundingBox())!.y - (await said.boundingBox())!.y;
    expect(apart, "from the line to the source").toBeGreaterThan(0);
    expect(apart, "from the line to the source").toBeLessThan(page.viewportSize()!.height);
    await expect(ui.getByText("If none of these reads the folder Boardtape publishes to")).toBeVisible();
    await expectFits(ui);

    // Not chosen yet: the list of players says so, and leads back to it.
    ui = await open("/settings/players");
    const row = ui.getByRole("table", { name: "Players" }).getByRole("row", { name: /Synthetic Player/ });
    await expect(row).not.toContainText("Ready");
    await expectFits(ui);
    await row.getByRole("link", { name: "Choose a library source for Synthetic Player" }).click();
    await ui.getByRole("radio", { name: "Synthetic Sets" }).check();
    await ui.getByRole("button", { name: "Save", exact: true }).click();
    await expect(ui.getByText("Saved Synthetic Player.")).toBeVisible();

    ui = await open("/settings/players");
    await expect(ui.getByRole("row", { name: /Synthetic Player/ })).toContainText("Ready");
    await expect(ui.getByRole("link", { name: /Choose a library source/ })).toHaveCount(0);
  });
}
