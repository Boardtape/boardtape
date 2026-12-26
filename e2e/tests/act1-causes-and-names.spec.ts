// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Activity says what failed and why without opening a job (ACT-1, ACT-2): a
// failed row has its cause, targets and libraries have their names, and the
// failed jobs are counted above the list. On the real server, standalone and
// inside the stand-in for Home Assistant. All data is synthetic.

import type { Frame, Page } from "@playwright/test";

import { PUBLISHED_WITHIN_MS, publishSet } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { lowContrast, smallTargets } from "../harness/measure";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });

const CAUSE = "The fake job failed on run 1, as it was asked to.";

async function expectFits(ui: Page | Frame): Promise<void> {
  expect(await smallTargets(ui)).toEqual([]);
  expect(await lowContrast(ui)).toEqual([]);
  const sideways = await ui.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(sideways, "scrolls sideways").toBe(0);
}

test("Activity shows causes, names and the count of failed jobs", async ({ page, instance, signedIn, fakeJobs }) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS * 2);
  // A button's colours are measured as they end, not on their way there.
  await page.emulateMedia({ reducedMotion: "reduce" });
  await publishSet(page.request, instance);
  const failing = await fakeJobs.queue({ steps: 1, step_seconds: 0, fail_runs: 1 });
  await expect.poll(async () => (await fakeJobs.get(failing.id)).status).toBe("failed");
  // Later work, so that the failure is not the first row.
  const later = await fakeJobs.queue({ steps: 1, step_seconds: 0 });

  for (const where of ["standalone", "inside Home Assistant"] as const) {
    let ui: Page | Frame = page;
    if (where === "inside Home Assistant") ui = await openInHomeAssistant(page, "/activity", LIGHT);
    else await page.goto("/activity");

    const jobs = ui.getByRole("table", { name: "Jobs, newest first" });
    const row = (name: string) => jobs.getByRole("row").filter({ hasText: name });
    await expect(row(`Job ${failing.id}`)).toContainText(CAUSE);
    await expect(row(`Job ${failing.id}`)).toContainText("A retry is unlikely to help until the cause is dealt with.");
    const publish = row("Publish").first();
    await expect(publish.getByRole("link", { name: STAND_IN.closingSet.title })).toBeVisible();
    await expect(publish).toContainText("Synthetic Sets");
    await expect(ui.getByLabel("Library").getByRole("option", { name: "Synthetic Sets" })).toHaveCount(1);
    await expect(jobs.getByRole("row").nth(1)).toContainText(`Job ${later.id}`);
    await expectFits(ui);

    await ui.getByRole("button", { name: "1 failed" }).click();
    await expect(jobs.getByRole("row")).toHaveCount(2);
    await expect(row(`Job ${failing.id}`)).toContainText(CAUSE);
    await expect(ui.getByRole("checkbox", { name: "Failed" })).toBeChecked();
    await expectFits(ui);
    await ui.getByRole("button", { name: "1 failed" }).click();

    await publish.getByRole("link", { name: /^Job / }).click();
    const about = ui.getByRole("region", { name: "About this job" });
    await expect(about.getByRole("link", { name: STAND_IN.closingSet.title })).toBeVisible();
    await expect(about).toContainText("Synthetic Sets");
  }
});
