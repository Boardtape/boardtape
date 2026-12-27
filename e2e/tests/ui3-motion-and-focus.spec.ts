// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 (PRD-0001) in a real browser: with the reduced-motion preference
// nothing on a screen moves (no transition, no animation, no smooth
// scrolling), and live job updates in Activity leave the keyboard's focus
// where it was, and in view, in the list and on a job's page. The jobs are the
// development fake job. All data is synthetic.

import type { Page } from "@playwright/test";

import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV } });

const LIVE = "Live: changes appear as they happen.";

// Every element's transitions and animations that take time, and the page's
// scrolling if it is smooth, in words a failing test can show.
async function motion(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const seconds = (list: string) => list.split(",").map((t) => parseFloat(t) * (t.trim().endsWith("ms") ? 0.001 : 1));
    const moving: string[] = [];
    for (const el of [document.documentElement, ...document.querySelectorAll("body *")]) {
      const style = getComputedStyle(el);
      const what = `${el.tagName.toLowerCase()}${typeof el.className === "string" && el.className ? `.${el.className.trim().split(/\s+/).join(".")}` : ""}`;
      if (seconds(style.transitionDuration).some((s) => s > 0.001) && style.transitionProperty !== "none") {
        moving.push(`${what}: transition ${style.transitionProperty} ${style.transitionDuration}`);
      }
      if (style.animationName !== "none" && seconds(style.animationDuration).some((s) => s > 0.001)) {
        moving.push(`${what}: animation ${style.animationName} ${style.animationDuration}`);
      }
      if (style.scrollBehavior === "smooth") moving.push(`${what}: smooth scrolling`);
    }
    return [...new Set(moving)];
  });
}

test("with reduced motion nothing moves, and without it the controls still ease", async ({ page, fakeJobs }) => {
  const job = await fakeJobs.queue({ steps: 600, step_seconds: 1 });
  const screens: [string, string][] = [
    ["/archive", "Archive"],
    ["/ingest", "Ingest"],
    ["/activity", "Activity"],
    [`/activity/${job.id}`, `Job ${job.id}`],
    ["/settings/libraries", "Settings"],
    ["/settings/security", "Settings"],
  ];

  // The control: without the preference, a button's colours ease.
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto("/archive");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  expect((await motion(page)).some((line) => line.startsWith("button"))).toBe(true);

  await page.emulateMedia({ reducedMotion: "reduce" });
  const moving: string[] = [];
  for (const [path, heading] of screens) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    for (const line of await motion(page)) moving.push(`${path}: ${line}`);
  }
  expect(moving).toEqual([]);
});

test("live job updates leave the focus where it was, and in view", async ({ page, fakeJobs }) => {
  await page.setViewportSize({ width: 1024, height: 500 });
  // A list long enough to scroll, with a job that moves on every second.
  for (let i = 0; i < 12; i++) await fakeJobs.queue({ steps: 1, step_seconds: 0 });
  const running = await fakeJobs.queue({ steps: 600, step_seconds: 0.2 });

  await page.goto("/activity");
  await expect(page.getByText(LIVE)).toBeVisible();
  const row = page.getByRole("row").filter({ has: page.getByRole("link", { name: `Job ${running.id}`, exact: true }) });
  await expect(row.getByRole("cell").nth(6)).toHaveText(/^Progress\d+%$/);
  // The keyboard's focus on a link further down, scrolled to.
  const link = page.getByRole("link", { name: "Job 3", exact: true });
  await link.focus();
  await link.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "instant" }));
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);

  // The running job moves on, and a new job appears at the top.
  const progress = await row.getByRole("cell").nth(6).textContent();
  await expect.poll(async () => row.getByRole("cell").nth(6).textContent()).not.toBe(progress);
  const added = await fakeJobs.queue({ steps: 600, step_seconds: 0.2 });
  await expect(page.getByRole("link", { name: `Job ${added.id}`, exact: true })).toBeAttached();
  await expect(row.getByRole("cell").nth(6)).toHaveText(/^Progress\d+%$/);
  await expect(link).toBeFocused();
  await expect(link).toBeInViewport();

  // On the job's own page: the focus stays on what had it while the job moves on.
  await page.goto(`/activity/${running.id}`);
  const about = page.getByRole("region", { name: "About this job" });
  await expect(about).toContainText(/\d+%, \d+ of 600/);
  const cancel = page.getByRole("button", { name: "Cancel", exact: true });
  await cancel.focus();
  const shown = await about.textContent();
  await expect.poll(async () => about.textContent()).not.toBe(shown);
  await expect(cancel).toBeFocused();
  await expect(cancel).toBeInViewport();
});
