// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Archive's first steps (ARC-2, HA-3): with no library, with a library, and
// with a set and no player, standalone and inside the stand-in for Home
// Assistant (harness/home-assistant.ts). No step holds a screen back: each one
// opens at every step. All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { Frame, Page } from "@playwright/test";

import { PUBLISHED_WITHIN_MS, publishSet } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import type { Instance } from "../harness/instance";
import { lowContrast, smallTargets } from "../harness/measure";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

const EMPTY = "The archive is empty.";
const FILTERS = "Search and filter the performances";

type Where = "standalone" | "inside Home Assistant";

async function open(page: Page, where: Where, path: `/${string}`): Promise<Page | Frame> {
  if (where === "inside Home Assistant") return openInHomeAssistant(page, path, LIGHT);
  await page.goto(path);
  return page;
}

async function createLibrary(page: Page, instance: Instance): Promise<void> {
  const root = join(instance.dataDir, "empty-library");
  await mkdir(root);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Empty", config: { root } },
  });
  expect(storage.status(), await storage.text()).toBe(201);
  const { id } = (await storage.json()) as { id: number };
  const library = await page.request.post("/api/v1/libraries", {
    data: { name: "Synthetic Empty", storage_instance_id: id },
  });
  expect(library.status(), await library.text()).toBe(201);
}

// The steps' links in order, with no filters and no table, and nothing too
// small, too faint or wider than the window.
async function expectSteps(ui: Page | Frame, names: string[]): Promise<void> {
  await expect(ui.getByText(EMPTY)).toBeVisible();
  await expect(ui.getByRole("region", { name: "Performances" }).getByRole("listitem").getByRole("link")).toHaveText(names);
  await expect(ui.getByRole("search", { name: FILTERS })).toHaveCount(0);
  await expect(ui.getByRole("table")).toHaveCount(0);
  await expectFits(ui);
}

async function expectFits(ui: Page | Frame): Promise<void> {
  expect(await smallTargets(ui)).toEqual([]);
  expect(await lowContrast(ui)).toEqual([]);
  const sideways = await ui.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(sideways, "scrolls sideways").toBe(0);
}

async function expectEveryScreenOpens(page: Page, where: Where): Promise<void> {
  for (const [path, heading] of [
    ["/ingest", "Ingest"],
    ["/activity", "Activity"],
    ["/archive", "Archive"],
    ["/settings/players", "Settings"],
  ] as const) {
    const ui = await open(page, where, path);
    await expect(ui.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  }
}

for (const where of ["standalone", "inside Home Assistant"] as const) {
  test(`${where}, the empty Archive leads from a library to a recording`, async ({ page, instance, signedIn }) => {
    void signedIn;
    let ui = await open(page, where, "/archive");
    await expectSteps(ui, ["Create a library", "Add a recording", "Connect Music Assistant"]);
    await expectEveryScreenOpens(page, where);

    ui = await open(page, where, "/archive");
    await ui.getByRole("link", { name: "Create a library" }).click();
    await expect(ui.getByLabel("Folder")).toBeVisible();

    await createLibrary(page, instance);
    ui = await open(page, where, "/archive");
    await expectSteps(ui, ["Add a recording", "Connect Music Assistant"]);
    await expectEveryScreenOpens(page, where);

    ui = await open(page, where, "/archive");
    await ui.getByRole("link", { name: "Connect Music Assistant" }).click();
    await expect(ui.getByRole("heading", { level: 2, name: "Players" })).toBeVisible();
  });
}

test("an Archive with a set and no player says how to listen in Music Assistant", async ({ page, instance, signedIn }) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS * 2);
  await publishSet(page.request, instance);
  for (const where of ["standalone", "inside Home Assistant"] as const) {
    const ui = await open(page, where, "/archive");
    await expect(ui.getByRole("search", { name: FILTERS })).toBeVisible();
    await expect(ui.getByText(EMPTY)).toHaveCount(0);
    const line = ui.getByText("To listen in Music Assistant, connect it under Settings, Players.");
    await expect(line).toBeVisible();
    await expectFits(ui);
    await line.getByRole("link").click();
    await expect(ui.getByRole("heading", { level: 2, name: "Players" })).toBeVisible();
  }
});
