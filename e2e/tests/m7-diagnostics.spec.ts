// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The diagnostics report on the Settings screen, from the real server
// (PRD-0001 CFG-10, SEC-7): its verdict, its checks, and the same report as
// text to copy, standalone and inside the stand-in for Home Assistant.

import type { Frame, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { lowContrast, smallTargets } from "../harness/measure";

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
  await page.getByRole("button", { name: "Copy the report" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Copied." })).toBeVisible();
  const report = await text.inputValue();
  expect(await page.evaluate(() => window.copied)).toBe(report);
  if (browserName === "chromium") expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(report);
});

test("the verdict, what is wrong and the copy button come before the tables", async ({ page, signedIn }) => {
  void signedIn;
  await page.emulateMedia({ reducedMotion: "reduce" });
  // A new installation has failures or not by the machine it runs on: a set
  // report, in the server's shape, with one of each.
  const check = (id: string, group: string, name: string, status: string, message: string | null, hint: string | null) => ({
    ...{ id, group, name, status, message, hint, value: null, counts: true },
  });
  const report = {
    generated_at: "2026-03-01T12:00:00Z",
    status: "fail",
    text: "Boardtape diagnostics, 2026-03-01T12:00:00Z\nResult: failed\n",
    checks: [
      check("version.python", "versions", "Python", "ok", null, null),
      check("tool.ffmpeg", "tools", "ffmpeg", "fail", "ffmpeg cannot be found or started.", "Set tools.ffmpeg."),
      check("library.1", "storage", "Synthetic Sets", "warning", "Its disk is nearly full.", "Free some space."),
      check("plugin.1", "plugins", "Synthetic Hook", "unknown", "It has not been checked yet.", "Check it in Settings, Plugins."),
    ],
  };
  for (const where of ["standalone", "inside Home Assistant"] as const) {
    let ui: Page | Frame = page;
    if (where === "inside Home Assistant") ui = await openInHomeAssistant(page, "/settings", LIGHT);
    await page.route("**/api/v1/system/diagnostics", (route) => route.fulfill({ json: report }));
    if (where === "standalone") await page.goto("/settings/diagnostics");
    else await ui.getByRole("link", { name: "Diagnostics" }).click();

    const verdict = ui.getByRole("heading", { name: "1 check failed, with 1 warning." });
    await expect(verdict).toBeVisible();
    await expect(ui.getByText("1 plugin instance has not been checked.")).toBeVisible();
    await expect(ui.getByRole("listitem").filter({ hasText: "Set tools.ffmpeg." })).toBeVisible();
    const top = async (of: ReturnType<Page["locator"]>) => (await of.boundingBox())!.y;
    const first = ui.getByRole("table").first();
    const copy = ui.getByRole("button", { name: "Copy the report" });
    expect(await top(copy)).toBeGreaterThan(await top(verdict));
    expect(await top(copy)).toBe(await top(ui.getByRole("button", { name: "Check again" })));
    expect(await top(ui.getByText("Free some space.").first())).toBeLessThan(await top(first));
    expect(await smallTargets(ui)).toEqual([]);
    expect(await lowContrast(ui)).toEqual([]);
    const sideways = await ui.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(sideways, "scrolls sideways").toBe(0);

    // Over plain HTTP, as at homeassistant.local, there is no clipboard API.
    // It is copied all the same, and the page stays where it is.
    await ui.evaluate(() => Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true }));
    const at = await top(verdict);
    await copy.click();
    await expect(ui.getByRole("status").filter({ hasText: "Copied." })).toBeVisible();
    await expect(copy).toBeFocused();
    expect(await top(verdict)).toBe(at);

    await ui.getByRole("link", { name: "Plugins", exact: true }).last().click();
    await expect(ui.getByRole("table", { name: /instances/i }).first()).toBeVisible();
    await page.unroute("**/api/v1/system/diagnostics");
  }
});
