// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The players' section of Settings, on the real server (PRD-0001 CFG-1,
// CFG-11, PLY-7): a player is added to the only library, is sent a test
// notification that a receiver accepts, and, given an address where nothing
// answers, says so in place. Everything listens on 127.0.0.1. Music Assistant's
// own flow needs a Music Assistant, so it is in the component tests.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import { expect, test } from "../harness/fixtures";
import { WEBHOOK_SECRET } from "../harness/webhook-receiver";

test("a player is added to a library, tested, and says why a test did not arrive", async ({
  page,
  instance,
  signedIn,
  webhookReceiver,
}) => {
  void signedIn;
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root: folder } },
  });
  const { id: storageId } = (await storage.json()) as { id: number };
  const made = await page.request.post("/api/v1/libraries", {
    data: { name: "Synthetic Sets", storage_instance_id: storageId },
  });
  expect(made.status(), await made.text()).toBe(201);
  const { id: libraryId } = (await made.json()) as { id: number };

  await page.goto("/settings/players");
  await page.getByRole("link", { name: "Add Webhook" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  await page.getByLabel("Address").fill(webhookReceiver.url);
  await page.getByLabel("Secret", { exact: true }).fill(WEBHOOK_SECRET);
  await expect(page.getByRole("checkbox", { name: "Synthetic Sets" })).toBeChecked();
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/settings\/players\/[0-9]+$/);
  await expect(page.getByText("Added Synthetic Receiver.")).toBeVisible();
  const playerId = Number(new URL(page.url()).pathname.split("/").at(-1));
  const library = (await (await page.request.get(`/api/v1/libraries/${libraryId}`)).json()) as object;
  expect(library).toMatchObject({ player_instance_ids: [playerId] });

  // From the list: the receiver checks the signature, and accepts it.
  await page.getByRole("link", { name: "All players" }).click();
  const row = page.getByRole("table", { name: "Players" }).getByRole("row", { name: /Synthetic Receiver/ });
  await expect(row).toContainText("Synthetic Sets");
  await row.getByRole("button", { name: "Send test notification to Synthetic Receiver" }).click();
  await expect(row.getByRole("status")).toContainText(/^Delivered/);
  expect(webhookReceiver.accepted).toHaveLength(1);
  expect(webhookReceiver.rejected).toEqual([]);

  // Nothing listens there any more.
  await webhookReceiver.close();
  await row.getByRole("link", { name: "Edit Synthetic Receiver" }).click();
  await page.getByRole("button", { name: "Send test notification to Synthetic Receiver" }).click();
  const result = page.getByRole("status").filter({ hasText: "Not delivered" });
  await expect(result).toContainText(new URL(webhookReceiver.url).host);
  expect(await page.content()).not.toContain(WEBHOOK_SECRET);
});
