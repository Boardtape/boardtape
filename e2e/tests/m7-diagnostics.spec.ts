// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The diagnostics report on the Settings screen, from the real server
// (PRD-0001 CFG-10, SEC-7): its checks, and the same report as text to copy.

import { expect, test } from "../harness/fixtures";

// What the page last gave the clipboard, for the engines whose clipboard a
// test cannot read: Playwright grants clipboard-read in Chromium only.
declare global {
  interface Window {
    copied?: string;
  }
}

test("the report shows the server's checks and copies as text", async ({ page, signedIn, browserName }) => {
  void signedIn;
  await page.addInitScript(() => {
    const write = navigator.clipboard.writeText.bind(navigator.clipboard);
    navigator.clipboard.writeText = async (text: string) => {
      await write(text);
      window.copied = text;
    };
  });
  await page.goto("/settings/diagnostics");
  // Asking yt-dlp for its version can take a while on its first start.
  const jobs = page.getByRole("table", { name: "Worker and scheduler" });
  await expect(jobs).toBeVisible({ timeout: 30_000 });
  await expect(jobs.getByRole("row", { name: /Worker/ })).toContainText("running");
  await expect(jobs.getByRole("row", { name: /Scheduler/ })).toContainText("running");
  const database = page.getByRole("table", { name: "Database" });
  await expect(database.getByRole("row", { name: /Migrations/ })).toContainText("OK");
  const plugins = page.getByRole("table", { name: "Plugin instances" });
  await expect(plugins.getByRole("row", { name: /YouTube/ })).toContainText("It has not been checked yet.");

  const text = page.getByLabel("The report as text");
  await expect(text).toHaveValue(/^Boardtape diagnostics, \d{4}-\d\d-\d\dT/);
  await expect(text).toHaveValue(/\nWorker and scheduler\n {2}ok {7}Worker +running\n/);
  if (browserName === "chromium") await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.getByRole("button", { name: "Copy as text" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Copied." })).toBeVisible();
  const report = await text.inputValue();
  expect(await page.evaluate(() => window.copied)).toBe(report);
  if (browserName === "chromium") expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(report);
});
