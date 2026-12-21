// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The plugins' section of Settings, on the real server (PRD-0001 CFG-3 to
// CFG-6): a third-party plugin that fails to load stops nothing and says why,
// and a plugin is set up, checked and changed with the form made from its own
// settings. The player's address is the test's own receiver on 127.0.0.1, and its
// health check sends nothing there.

import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { expect, test } from "../harness/fixtures";

const SECRET = "synthetic secret 0123456789";

// A package in the plugin install directory whose module is not there.
async function installBrokenPlugin(dataDir: string): Promise<void> {
  const dist = join(dataDir, "plugins", "synthetic_broken-1.2.3.dist-info");
  await mkdir(dist, { recursive: true, mode: 0o700 });
  await writeFile(join(dist, "METADATA"), "Metadata-Version: 2.1\nName: synthetic-broken\nVersion: 1.2.3\n");
  await writeFile(join(dist, "entry_points.txt"), "[boardtape.players]\nsynthetic_broken = synthetic_missing:Player\n");
}

test.use({ instanceOptions: { prepare: installBrokenPlugin } });

test("a plugin that fails to load is listed with why, and a player is set up, checked and changed", async ({
  page,
  signedIn,
  webhookReceiver,
}) => {
  void signedIn;
  await page.goto("/settings/plugins");
  const plugins = page.getByRole("table", { name: "Installed plugins" });
  const broken = plugins.getByRole("row", { name: /synthetic_broken/ });
  await expect(broken).toContainText("Failed to load");
  await expect(broken).toContainText("No module named 'synthetic_missing'");
  await expect(broken).toContainText("1.2.3");
  await expect(plugins.getByRole("row", { name: /webhook/ })).toContainText("Not configured");
  await expect(plugins.getByRole("row", { name: /1001tracklists/ })).toContainText("Works without being set up");

  await plugins.getByRole("link", { name: "Set up webhook" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  await page.getByLabel("Address").fill("not an address");
  await page.getByLabel("Secret", { exact: true }).fill(SECRET);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByLabel("Address")).toHaveAccessibleDescription(/must be an absolute http or https URL/);
  await expect(page.getByLabel("Address")).toBeFocused();

  await page.getByLabel("Address").fill(webhookReceiver.url);
  await page.getByRole("button", { name: "Create" }).click();
  const instances = page.getByRole("table", { name: "Plugin instances" });
  const receiver = instances.getByRole("row", { name: /Synthetic Receiver/ });
  await expect(receiver).toContainText("Ready");
  await expect(receiver).toContainText("Not checked yet");
  await receiver.getByRole("button", { name: "Check Synthetic Receiver now" }).click();
  await expect(receiver.locator("time")).toBeVisible();
  await expect(plugins.getByRole("row", { name: /webhook/ })).toContainText("Ready");

  // Its own address, after a reload: the settings are there, the secret is not.
  await receiver.getByRole("link", { name: "Edit Synthetic Receiver" }).click();
  await expect(page).toHaveURL(/\/settings\/plugins\/[0-9]+$/);
  await page.reload();
  await expect(page.getByLabel("Address")).toHaveValue(webhookReceiver.url);
  await expect(page.getByLabel("Secret", { exact: true })).toHaveValue("");
  await expect(page.getByLabel("Secret", { exact: true })).toHaveAccessibleDescription(/A value is saved, and is never shown/);
  expect(await page.content()).not.toContain(SECRET);
  await page.getByLabel("Name", { exact: true }).fill("Renamed Receiver");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved Renamed Receiver.")).toBeVisible();
  await expect(page.getByRole("heading", { level: 3, name: "Renamed Receiver" })).toBeVisible();
});
