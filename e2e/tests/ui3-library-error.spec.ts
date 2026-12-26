// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 and LIB-4 in a browser: with two libraries and none chosen, Preview on
// Ingest says so on the library's own field, which takes the focus and is in the
// window, standalone and inside a stand-in for Home Assistant (#521). Nothing is
// fetched: the address is recognised offline, and the preview is never asked for.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { Frame, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";

async function createLibraries(page: Page, dataDir: string): Promise<void> {
  for (const name of ["Synthetic Sets", "Synthetic Broadcasts"]) {
    const root = join(dataDir, name);
    await mkdir(root);
    const storage = await page.request.post("/api/v1/plugins/instances", {
      data: { kind: "storage", plugin: "local", name, config: { root } },
    });
    const { id } = (await storage.json()) as { id: number };
    const library = await page.request.post("/api/v1/libraries", { data: { name, storage_instance_id: id } });
    expect(library.status(), await library.text()).toBe(201);
  }
}

async function expectAskedOnTheField(where: Page | Frame): Promise<void> {
  const library = where.getByLabel("Library", { exact: true });
  await where.getByLabel("Address", { exact: true }).fill("https://www.youtube.com/watch?v=BTsynth0521");
  await expect(library).toHaveAccessibleDescription("");
  await where.getByRole("button", { name: "Preview" }).click();
  await expect(library).toBeFocused();
  await expect(library).toBeInViewport({ ratio: 1 });
  await expect(library).toHaveAccessibleDescription("Error: Choose the library to add it to.");
  await expect(library).toHaveAttribute("aria-invalid", "true");
  await library.selectOption("Synthetic Broadcasts");
  await expect(library).not.toHaveAttribute("aria-invalid");
}

test("Preview without a library says so on the library's field, and goes there", async ({ page, instance, signedIn }) => {
  void signedIn;
  await createLibraries(page, instance.dataDir);
  await page.goto("/ingest");
  await expectAskedOnTheField(page);
  await page.evaluate(() => sessionStorage.clear());
  await expectAskedOnTheField(await openInHomeAssistant(page, "/ingest", LIGHT));
});
