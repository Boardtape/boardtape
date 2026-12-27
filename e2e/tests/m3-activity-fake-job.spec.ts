// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Milestone M3's exit, through the real UI and a real `boardtape serve`: "A
// fake job can be queued, watched live in Activity, cancelled, failed and
// retried, and survives a restart." (ACT-1 to ACT-7). The fake job is the
// development one (development.fake_jobs, off by default, turned on for this
// file only): it counts through steps and fails on request, and touches no
// library. Jobs are queued through the API, as the browser's own session; the
// rest is what the screen shows, with no reload unless the test says so.

import { expect, FAKE_JOBS_ENV, test, type QueuedJob } from "../harness/fixtures";
import type { Page } from "@playwright/test";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV } });

function row(page: Page, job: QueuedJob) {
  return page.getByRole("row").filter({ has: page.getByRole("link", { name: `Job ${job.id}`, exact: true }) });
}

const LIVE = "Live: changes appear as they happen.";

// A mark on the page's window: still there later means the page was not reloaded.
async function markPage(page: Page) {
  await page.evaluate(() => Object.assign(window, { e2eMark: "not reloaded" }));
}

async function stillTheSamePage(page: Page) {
  expect(await page.evaluate(() => (window as unknown as { e2eMark?: string }).e2eMark)).toBe("not reloaded");
}

test("a fake job is queued, watched live, cancelled, failed and retried", async ({ page, fakeJobs }) => {
  await page.goto("/activity");
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
  await expect(page.getByText(LIVE)).toBeVisible();
  await expect(page.getByText("No jobs yet.")).toBeVisible();
  await markPage(page);

  // Queued: it appears, starts and moves on, live.
  const long = await fakeJobs.queue({ steps: 600, step_seconds: 0.1 });
  const longRow = row(page, long);
  await expect(longRow).toContainText("Fake job (development)");
  await expect(longRow).toContainText("Running");
  // The percentage alone: the counts are on the job's page (#575).
  await expect(longRow.getByRole("cell").nth(6)).toHaveText(/^Progress\d+%$/);
  const firstProgress = await longRow.getByRole("cell").nth(6).textContent();
  await expect.poll(async () => longRow.getByRole("cell").nth(6).textContent()).not.toBe(firstProgress);
  await stillTheSamePage(page);

  // Cancelled, from its own view, after confirming.
  await longRow.getByRole("link", { name: `Job ${long.id}` }).click();
  await expect(page).toHaveURL(new RegExp(`/activity/${long.id}$`));
  await expect(page.getByRole("heading", { level: 1, name: `Job ${long.id}` })).toBeVisible();
  await expect(page.getByText("Retry is not available. The job has not finished.")).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Cancel this job?" });
  await expect(dialog).toContainText("Nothing in your libraries changes.");
  await dialog.getByRole("button", { name: "Cancel the job" }).click();
  const about = page.getByRole("region", { name: "About this job" });
  await expect(about).toContainText("Cancelled");
  await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
  await expect(page.getByText("Cancel is not available. The job was cancelled.")).toBeVisible();
  await stillTheSamePage(page);

  // Failed, on request, with a warning: the list shows it live, and its view
  // says why, and that a retry is unlikely to help.
  await page.getByRole("link", { name: "All activity" }).click();
  const failing = await fakeJobs.queue({ steps: 3, step_seconds: 0.2, fail_runs: 1, warn: true });
  const failingRow = row(page, failing);
  await expect(failingRow).toContainText("Failed");
  await expect(row(page, long)).toContainText("Cancelled");
  await failingRow.getByRole("link", { name: `Job ${failing.id}` }).click();
  const failure = page.getByRole("region", { name: "Why it failed" });
  await expect(failure).toContainText("The fake job failed on run 1, as it was asked to.");
  await expect(failure).toContainText("development.fake_failure");
  await expect(failure).toContainText("A retry is unlikely to help");
  const log = page.getByRole("region", { name: "Log" });
  await expect(log).toContainText("1 warning.");
  const lines = log.getByRole("listitem");
  await expect(lines.filter({ hasText: "The fake job logged a warning, as it was asked to." })).toContainText("warning");
  await expect(lines.filter({ hasText: "development.fake_failure" })).toContainText("error");

  // Retried: queued again, it runs, and this time it succeeds.
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(about).toContainText("Succeeded");
  await expect(page.getByRole("region", { name: "Why it failed" })).toHaveCount(0);
  await expect(page.getByText("Retry is not available. The job succeeded.")).toBeVisible();
  await stillTheSamePage(page);
  expect((await fakeJobs.get(failing.id)).status).toBe("succeeded");
});

test("jobs survive a restart, and the screen reconnects on its own", async ({ page, instance, fakeJobs }) => {
  test.setTimeout(120_000);
  await page.goto("/activity");
  await expect(page.getByText(LIVE)).toBeVisible();

  const succeeded = await fakeJobs.queue({ steps: 1, step_seconds: 0 });
  const failed = await fakeJobs.queue({ steps: 1, step_seconds: 0, fail_runs: 1 });
  const cancelled = await fakeJobs.queue({ steps: 600, step_seconds: 0.1 });
  await expect(row(page, cancelled)).toContainText("Running");
  const cancel = await page.request.post(`/api/v1/jobs/${cancelled.id}/cancel`);
  expect(cancel.status()).toBe(200);
  await expect(row(page, succeeded)).toContainText("Succeeded");
  await expect(row(page, failed)).toContainText("Failed");
  await expect(row(page, cancelled)).toContainText("Cancelled");
  // Running when the server stops: longer than the worker's 5 s grace, so it
  // is put back in the queue, not failed, and runs again after the restart.
  const interrupted = await fakeJobs.queue({ steps: 70, step_seconds: 0.1 });
  await expect(row(page, interrupted)).toContainText("Running");
  await markPage(page);

  // The server stops: the stream drops, and the screen says what it shows may
  // be out of date, keeping the last known state (ACT-5).
  const restarted = instance.restart();
  await expect(page.getByText("This view may be out of date.")).toBeVisible({ timeout: 15_000 });
  await expect(row(page, succeeded)).toContainText("Succeeded");
  await expect(row(page, interrupted)).toContainText("Running");
  await restarted;

  // It comes back, and the screen reconnects with no reload and fetches a
  // fresh snapshot: every finished job as it was, and the interrupted one runs
  // again to the end.
  await expect(page.getByText(LIVE)).toBeVisible({ timeout: 40_000 });
  await stillTheSamePage(page);
  await expect(row(page, succeeded)).toContainText("Succeeded");
  await expect(row(page, failed)).toContainText("Failed");
  await expect(row(page, cancelled)).toContainText("Cancelled");
  await expect(row(page, interrupted)).toContainText("Succeeded", { timeout: 30_000 });
  await expect(page.getByRole("row")).toHaveCount(5); // the header and four jobs, each once

  // And after a reload.
  await page.reload();
  await expect(page.getByText(LIVE)).toBeVisible();
  for (const [job, status] of [
    [succeeded, "Succeeded"],
    [failed, "Failed"],
    [cancelled, "Cancelled"],
    [interrupted, "Succeeded"],
  ] as const) {
    await expect(row(page, job)).toContainText(status);
  }
  expect((await fakeJobs.get(interrupted.id)).attempts).toBe(1);
});
