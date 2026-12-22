// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the empty Archive (ARC-2) and the Ingest screen's import section
// (ING-15) say about importing files already on disk. Outside Home Assistant
// they name `boardtape import-dir`; inside it there is no shell to run it in
// (HA-2), so they name Home Assistant's share folder, the app's import root, and
// the Ingest screen instead (issue 396). Home Assistant is a stand-in
// (harness/home-assistant.ts), not the real one.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { Frame, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import type { Instance } from "../harness/instance";

// The Ingest screen shows its import section only once there is a library.
async function createLibrary(page: Page, instance: Instance): Promise<void> {
  const root = join(instance.dataDir, "library");
  await mkdir(root);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root } },
  });
  const { id } = (await storage.json()) as { id: number };
  const library = await page.request.post("/api/v1/libraries", { data: { name: "Synthetic Sets", storage_instance_id: id } });
  expect(library.status(), await library.text()).toBe(201);
}

async function importSection(where: Page | Frame): Promise<string> {
  const section = where.getByRole("region", { name: "Import files from a folder" });
  await expect(section).toBeVisible();
  return (await section.textContent()) ?? "";
}

test("outside Home Assistant, the empty Archive and Ingest name boardtape import-dir", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await page.goto("/archive");
  const empty = page.locator(".archive-empty-import");
  await expect(empty).toContainText("boardtape import-dir");
  await expect(empty).not.toContainText("share folder");

  await createLibrary(page, instance);
  await page.goto("/ingest");
  expect(await importSection(page)).toContain("boardtape import-dir does the same from the command line.");
});

test("inside Home Assistant, the empty Archive and Ingest name the share folder and no command", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  let frame = await openInHomeAssistant(page, "/archive", LIGHT, { address: true });
  await expect(frame.getByText("The archive is empty.")).toBeVisible();
  const empty = frame.locator(".archive-empty-import");
  await expect(empty).toContainText("in Home Assistant's share folder, or a folder in it");
  await expect(empty).toContainText("Samba share app");
  await expect(empty).not.toContainText("import-dir");

  await createLibrary(page, instance);
  frame = await openInHomeAssistant(page, "/ingest", LIGHT, { address: true });
  const lead = await importSection(frame);
  expect(lead).toContain("Home Assistant's share folder");
  expect(lead).not.toContain("import-dir");
  expect(lead).not.toContain("command line");
});
