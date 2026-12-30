// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 (PRD-0001) in a real browser: when the control that has the keyboard's
// focus goes away, the focus is not left on the page as a whole. A section's
// heading takes it, so a screen reader's user keeps their place and the next
// Tab goes on from there; and a button that is doing what it was pressed for
// keeps the focus. Each control is pressed with the keyboard, as someone who
// uses no pointer does. The jobs are the development fake job, and the set
// comes from the stand-in source (harness/stand-in-source.ts). All data is
// synthetic.

import type { Locator, Page } from "@playwright/test";

import { publishSet } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });

// What has the focus, in words a failing test can show.
async function focused(page: Page): Promise<string> {
  return page.evaluate(() => {
    const el = document.activeElement;
    return el ? `${el.tagName.toLowerCase()}: ${(el.textContent ?? "").trim().slice(0, 60)}` : "nothing";
  });
}

async function press(control: Locator) {
  // A button that waits for the screen's data is disabled until it has come, and takes no focus.
  await expect(control).toBeEnabled();
  await control.focus();
  await expect(control).toBeFocused();
  await control.press("Enter");
}

test("a new key's panel and a revoked key's row hand the focus to the heading above them", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings/security");
  const heading = page.getByRole("heading", { level: 3, name: "API keys" });
  const keys = page.getByRole("table", { name: "API keys, newest first" });
  await expect(keys).toContainText("No API keys.");

  await page.getByLabel("Name of a new key").fill("Synthetic script");
  await press(page.getByRole("button", { name: "Create key" }));
  const panel = page.getByRole("region", { name: "Copy the new key Synthetic script now" });
  await expect(panel.getByRole("heading")).toBeFocused();

  // The panel goes away with the button that was pressed in it.
  await press(panel.getByRole("button", { name: "I have copied it" }));
  await expect(panel).toHaveCount(0);
  await expect(heading, await focused(page)).toBeFocused();

  // The dialog would give the focus back to the row's button, which is gone with the row.
  await press(page.getByRole("button", { name: "Revoke Synthetic script" }));
  const dialog = page.getByRole("dialog", { name: "Revoke Synthetic script?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await press(dialog.getByRole("button", { name: "Revoke key" }));
  await expect(keys).toContainText("No API keys.");
  await expect(heading, await focused(page)).toBeFocused();
});

test("a job's Cancel and Retry hand the focus to the heading above them when they go away", async ({ page, fakeJobs }) => {
  const job = await fakeJobs.queue({ steps: 600, step_seconds: 1 });
  await page.goto(`/activity/${job.id}`);
  const heading = page.getByRole("heading", { level: 2, name: "Actions" });
  const actions = page.getByRole("region", { name: "Actions" });

  await press(actions.getByRole("button", { name: "Cancel" }));
  const dialog = page.getByRole("dialog", { name: "Cancel this job?" });
  await expect(dialog.getByRole("button", { name: "Keep the job" })).toBeFocused();
  await press(dialog.getByRole("button", { name: "Cancel the job" }));
  await expect(actions).toContainText("Cancel is not available.");
  await expect(heading, await focused(page)).toBeFocused();

  // Cancelled, it can be retried; Retry goes away once the job is queued again.
  const retry = actions.getByRole("button", { name: "Retry" });
  await expect(retry).toBeVisible();
  await press(retry);
  await expect(actions).toContainText("The job is queued again.");
  await expect(actions).toContainText("Retry is not available.");
  await expect(heading, await focused(page)).toBeFocused();
});

test("the details form gives the focus back to the button that opened it", async ({ page, instance, signedIn }) => {
  void signedIn;
  const { performanceId } = await publishSet(page.request, instance);
  await page.goto(`/archive/${performanceId}`);
  const edit = page.getByRole("button", { name: "Edit the details" });

  await press(edit);
  await expect(page.getByLabel("Title")).toBeFocused();
  await press(page.getByRole("button", { name: "Cancel" }));
  await expect(edit, await focused(page)).toBeFocused();

  await press(edit);
  await page.getByLabel("Title").fill("Synthetic Sunrise Set");
  await press(page.getByRole("button", { name: "Save the details" }));
  await expect(page.getByText("The details are saved.")).toBeVisible();
  await expect(edit, await focused(page)).toBeFocused();
});

test("Preview keeps the focus while the source is asked, and the preview's arrival is said", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await publishSet(page.request, instance);
  await page.goto("/ingest");
  await page.getByLabel("Address", { exact: true }).fill(STAND_IN.closingSet.url);
  const button = page.getByRole("button", { name: "Preview", exact: true });
  await press(button);
  const preview = page.getByRole("region", { name: "Preview" });
  // What a screen reader is told, in a live region that was there before the preview came.
  await expect(preview.getByRole("status").filter({ hasText: "The preview is ready" })).toHaveText(
    `The preview is ready: ${STAND_IN.closingSet.title}.`,
  );
  await expect(button, await focused(page)).toBeFocused();
});
