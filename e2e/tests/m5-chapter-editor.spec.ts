// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The chapter editor (work package 5.7, SET-4 to SET-7, ARC-4), through the
// real UI against a real server: from a performance's page the operator opens
// the editor on its active tracklist, sees a timecode past the end of the
// recording marked on its row and the save refused, corrects it, checks the
// chapter plan the server gives, and saves. The edit becomes the active
// tracklist, the original is kept, and the republish rewrites the CUE file
// with the edit.
//
// The performance comes from the stand-in source (harness/stand-in-source.ts),
// added by its tracklist: a bookmarklet export handed to Ingest's tracklist
// route with the recording's address, which adds the recording (ING-9). So
// nothing reaches the network. All data is synthetic.

import { mkdir, readdir, readFile } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

// The pipeline downloads, probes, renders and publishes: more than a page's wait.
const PUBLISHED_WITHIN_MS = 45_000;

async function created(request: APIRequestContext, path: string, data: unknown): Promise<{ id: number }> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as { id: number };
}

async function cueBelow(root: string): Promise<string | null> {
  const entries = await readdir(root, { recursive: true, withFileTypes: true });
  const cue = entries.find((e) => e.isFile() && e.name.endsWith(".cue") && !e.name.startsWith("."));
  return cue ? readFile(join(cue.parentPath, cue.name), "utf-8") : null;
}

// A bookmarklet export of the closing set's tracklist: two timed rows.
const EXPORT = {
  schema: "superset.tracklist/1",
  youtube_id: "BTsynth0007",
  set_title: STAND_IN.closingSet.title,
  dj: "Synthetic DJ",
  tracks: [
    { number: "1", timestamp: "0:00", artist: "Synthetic One", title: "First Tune" },
    { number: "2", timestamp: "0:04", artist: "Synthetic Two", title: "Second Tune" },
  ],
};

// A library with the closing set in it, added and published by its tracklist:
// a JSON document as `data`, or a file's bytes in base64 as `content`.
async function published(
  request: APIRequestContext,
  dataDir: string,
  tracklist: { data: unknown } | { content: string; filename: string },
): Promise<{ folder: string; performanceId: number }> {
  const folder = join(dataDir, "library");
  await mkdir(folder);
  const storage = await created(request, "/api/v1/plugins/instances", {
    kind: "storage",
    plugin: "local",
    name: "Synthetic Sets",
    config: { root: folder },
  });
  const library = await created(request, "/api/v1/libraries", {
    name: "Synthetic Sets",
    storage_instance_id: storage.id,
  });
  await created(request, "/api/v1/plugins/instances", {
    kind: "source",
    plugin: STAND_IN.plugin,
    name: "Synthetic Source",
  });

  // The tracklist, with its recording's address: the import adds the recording.
  const submitted = await request.post(`/api/v1/libraries/${library.id}/ingest/tracklists`, {
    data: { ...tracklist, url: STAND_IN.closingSet.url },
  });
  expect(submitted.status(), await submitted.text()).toBe(202);
  const importJob = ((await submitted.json()) as { job: { id: number } }).job.id;
  await expect
    .poll(
      async () => ((await (await request.get(`/api/v1/jobs/${importJob}`)).json()) as { status: string }).status,
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe("succeeded");
  const listed = (await (await request.get("/api/v1/performances")).json()) as { items: { id: number }[] };
  expect(listed.items).toHaveLength(1);
  const performanceId = listed.items[0].id;
  await expect
    .poll(async () => cueBelow(folder), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toContain('TITLE "Second Tune"');
  return { folder, performanceId };
}

test("the operator edits the active tracklist from the performance's page, and the edit is published", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(2 * PUBLISHED_WITHIN_MS + 30_000);

  const { folder, performanceId } = await published(page.request, instance.dataDir, { data: EXPORT });

  // ARC-4: from the performance's page, into the editor.
  await page.goto(`/archive/${performanceId}`);
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title })).toBeVisible();
  await page.getByRole("link", { name: "Edit the chapters" }).click();
  await expect(page.getByRole("heading", { level: 1, name: `Edit chapters: ${STAND_IN.closingSet.title}` })).toBeVisible();
  // SET-4: the rows of timecode, artist and title.
  await expect(page.getByLabel("Timecode of row 2")).toHaveValue("0:04");
  await expect(page.getByLabel("Title of row 2")).toHaveValue("Second Tune");

  // SET-5: past the end of the nine-second recording, marked on its row; saving refused.
  await page.getByLabel("Title of row 2").fill("Second Tune (edited)");

  // Leaving asks first: by a link, and by the browser's Back and Forward. Stay keeps the edit.
  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  const editor = page.url();
  const kept = async () => {
    await expect(question).toBeVisible();
    await question.getByRole("button", { name: "Stay" }).click();
    await expect(question).toBeHidden();
    await expect(page).toHaveURL(editor);
    await expect(page.getByLabel("Title of row 2")).toHaveValue("Second Tune (edited)");
  };
  await page.getByRole("link", { name: "Back to the performance" }).click();
  await kept();
  // Closing the question gives the focus back to the link (UI-3).
  await expect(page.getByRole("link", { name: "Back to the performance" })).toBeFocused();
  await page.goBack();
  await kept();
  // Leave goes, and the edit is gone; Forward returns to the editor, with a new one to keep.
  await page.goBack();
  await question.getByRole("button", { name: "Leave" }).click();
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title, exact: true })).toBeFocused();
  await page.getByRole("link", { name: "Edit the chapters" }).click();
  await expect(page.getByLabel("Title of row 2")).toHaveValue("Second Tune");
  await page.getByRole("link", { name: "Back to the performance" }).click();
  await page.goBack();
  await page.getByLabel("Title of row 2").fill("Second Tune (edited)");
  await page.goForward();
  await kept();
  // Closing the tab: the browser's own question.
  const asked = page.waitForEvent("dialog");
  await page.close({ runBeforeUnload: true });
  const browserQuestion = await asked;
  expect(browserQuestion.type()).toBe("beforeunload");
  await browserQuestion.dismiss();
  await expect(page.getByLabel("Title of row 2")).toHaveValue("Second Tune (edited)");

  await page.getByLabel("Timecode of row 2").fill("0:20");
  await expect(page.getByText("This is not before the end of the recording, at 0:09.").first()).toBeVisible();
  await page.getByRole("button", { name: "Save the edit" }).click();
  await expect(page.getByText("The edit was not saved: correct the rows marked first.")).toBeVisible();
  await page.getByRole("link", { name: /^Row 2: This is not before the end/ }).press("Enter");
  await expect(page.getByLabel("Timecode of row 2")).toBeFocused();

  // SET-6: corrected, the server's plan for the edit.
  await page.getByLabel("Timecode of row 2").fill("0:05");
  await expect(page.getByText("This is not before the end of the recording, at 0:09.")).toHaveCount(0);
  const plan = page.getByRole("region", { name: "Chapter plan" });
  await expect(plan.getByText("The plan your edit gives.")).toBeVisible();
  await expect(plan.getByRole("cell", { name: "Second Tune (edited)" })).toBeVisible();

  // SET-7: saved as a new, active tracklist, the original kept, and republished.
  await page.getByRole("button", { name: "Save the edit" }).click();
  await expect(page.getByText("Saved. Your edit is now the active tracklist, and the original is kept.")).toBeVisible();
  await expect
    .poll(async () => cueBelow(folder), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toContain('TITLE "Second Tune (edited)"');
  expect(await cueBelow(folder)).toContain("INDEX 01 00:05:00");

  await page.getByRole("link", { name: "Back to the performance" }).click();
  const tracklists = page.getByRole("region", { name: "Tracklists" });
  await expect(tracklists.getByRole("row")).toHaveCount(3); // the head and two tracklists
  await expect(tracklists.getByText("Edited")).toBeVisible();
  await expect(tracklists.getByRole("button", { name: "Make the tracklist from 1001tracklists active (Imported)" })).toBeVisible();
});

test("editing only a title of a tracklist from a CUE sheet publishes the same times", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(2 * PUBLISHED_WITHIN_MS + 30_000);

  // MM:SS:FF: 4.4 seconds, in a nine-second recording. Read as H:MM:SS it is past the end.
  const sheet = [
    'FILE "set.wav" WAVE',
    "TRACK 01 AUDIO",
    'TITLE "First Tune"',
    "INDEX 01 00:00:00",
    "TRACK 02 AUDIO",
    'TITLE "Second Tune"',
    "INDEX 01 00:04:30",
    "",
  ].join("\n");
  const { folder, performanceId } = await published(page.request, instance.dataDir, {
    content: Buffer.from(sheet).toString("base64"),
    filename: "synthetic.cue",
  });
  expect(await cueBelow(folder)).toContain("INDEX 01 00:04:30");

  await page.goto(`/archive/${performanceId}/editor`);
  await expect(page.getByLabel("Timecode of row 2")).toHaveValue("0:04.4");
  await page.getByLabel("Title of row 1").fill("First Tune (edited)");
  // #512: while the save is under way the rows cannot be typed in. What was typed then was lost.
  let answerTheSave = () => {};
  const answered = new Promise<void>((resolve) => (answerTheSave = resolve));
  await page.route("**/edits", async (route) => {
    await answered;
    await route.continue();
  });
  await page.getByRole("button", { name: "Save the edit" }).click();
  await expect(page.getByRole("button", { name: "Saving" })).toBeVisible();
  await expect(page.getByLabel("Title of row 2")).not.toBeEditable();
  await expect(page.getByRole("button", { name: "Add a row" })).toBeDisabled();
  answerTheSave();
  await expect(page.getByText("Saved. Your edit is now the active tracklist, and the original is kept.")).toBeVisible();
  await expect(page.getByLabel("Title of row 2")).toBeEditable();
  await page.unroute("**/edits");
  await expect
    .poll(async () => cueBelow(folder), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toContain('TITLE "First Tune (edited)"');
  expect(await cueBelow(folder)).toContain("INDEX 01 00:04:30");
});

// #530: with this many rows, the top of the editor is screens above the button.
const LONG = {
  ...EXPORT,
  tracks: Array.from({ length: 22 }, (_, i) => ({
    number: String(i + 1),
    timestamp: ["0:00", "0:04"][i] ?? "",
    artist: `Synthetic Artist ${i + 1}`,
    title: i === 1 ? "Second Tune" : `Tune ${i + 1}`,
  })),
};

// Presses Save as an operator does, with the button in the window. WebKit scrolls
// to a focused element a moment after it has the focus. An answer that came
// before that found the button out of the window, as if the operator had scrolled
// away from it, and the editor then leaves the page where it is.
async function pressSave(page: Page): Promise<void> {
  const save = page.getByRole("button", { name: "Save the edit" });
  await save.focus();
  await expect(save).toBeInViewport({ ratio: 1 });
  await save.press("Enter");
}

// The report is in the window together with the Save button, which has the focus.
async function expectReportAtSave(page: Page, text: string): Promise<void> {
  const save = page.getByRole("button", { name: "Save the edit" });
  await expect(page.getByText(text)).toBeInViewport({ ratio: 1 });
  await expect(save).toBeInViewport({ ratio: 1 });
  await expect(save).toBeFocused();
}

test("what a save did, and why it failed, is shown at the Save button, which keeps the focus", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(2 * PUBLISHED_WITHIN_MS + 30_000);
  const { performanceId } = await published(page.request, instance.dataDir, { data: LONG });
  await page.goto(`/archive/${performanceId}/editor`);

  // Refused: a row is wrong. The report leads to it.
  await page.getByLabel("Timecode of row 1", { exact: true }).fill("soon");
  await pressSave(page);
  await expectReportAtSave(page, "The edit was not saved: correct the rows marked first.");
  await page.getByRole("link", { name: /^Row 1: This is not a timecode/ }).press("Enter");
  await expect(page.getByLabel("Timecode of row 1", { exact: true })).toBeFocused();
  await page.getByLabel("Timecode of row 1", { exact: true }).fill("0:00");

  // Refused by the server.
  await page.getByLabel("Title of row 1", { exact: true }).fill("Tune 1 (edited)");
  await page.route("**/edits", (route) =>
    route.fulfill({
      status: 503,
      json: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
    }),
  );
  await pressSave(page);
  await expectReportAtSave(page, "The edit was not saved. Your changes are still here.");
  await page.unroute("**/edits");

  // Saved. The editor starts again from the edit, and the button is still where it was.
  await pressSave(page);
  await expect(page.getByText(/^Editing the tracklist from .* \(Edited\)/)).toBeAttached();
  await expectReportAtSave(page, "Saved. Your edit is now the active tracklist, and the original is kept.");
});

test("a refused save that marks every row still shows its report at the Save button", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS + 30_000);
  const { performanceId } = await published(page.request, instance.dataDir, { data: LONG });
  await page.goto(`/archive/${performanceId}/editor`);
  await page.getByLabel("Title of row 1", { exact: true }).fill("Tune 1 (edited)");
  await page.route("**/edits", (route) =>
    route.fulfill({
      status: 422,
      json: {
        code: "synthetic.refused",
        message: "The rows are refused.",
        hint: null,
        retryable: false,
        fields: LONG.tracks.map((_, i) => ({
          field: `rows.${i}.timecode`,
          message: "Refused.",
          code: "synthetic.row",
        })),
      },
    }),
  );
  await pressSave(page);
  // The report is taller than a narrow window here, with a line for each row: its first line.
  await expect(page.getByText("The edit was not saved: correct the rows marked first.")).toBeInViewport();
  await expect(page.getByRole("button", { name: "Save the edit" })).toBeFocused();
});

// The plan for the last change is asked for once typing pauses, so it can come
// after the save's answer. It is longer here by a chapter, above the button, which
// pushed the report out of the window.
for (const { when, saved, planFirst, away } of [
  { when: "after a failed save", saved: false, planFirst: true, away: false },
  { when: "after a save, before its edit is loaded", saved: true, planFirst: true, away: false },
  { when: "with the edit that a save made", saved: true, planFirst: false, away: false },
  { when: "after the operator has scrolled away", saved: true, planFirst: true, away: true },
]) {
  test(`a plan that grows ${when} does not move the page`, async ({ page, instance, signedIn }) => {
    void signedIn;
    test.setTimeout(PUBLISHED_WITHIN_MS + 30_000);
    const { performanceId } = await published(page.request, instance.dataDir, { data: LONG });
    await page.goto(`/archive/${performanceId}/editor`);
    const save = page.getByRole("button", { name: "Save the edit" });
    const chapters = (count: string) => page.getByRole("table", { name: count, exact: true });
    await expect(chapters("2 chapters")).toBeAttached();
    await page.getByLabel("Title of row 1", { exact: true }).fill("Tune 1 (edited)");
    await page.getByLabel("Timecode of row 1", { exact: true }).fill("");
    await expect(chapters("1 chapter")).toBeAttached();

    // From here the plan, and the edit that the save makes, come when the test says.
    let givePlan = () => {};
    const plan = new Promise<void>((resolve) => (givePlan = resolve));
    await page.route("**/edits/preview", async (route) => {
      await plan;
      await route.continue();
    });
    let giveEdit = () => {};
    const edit = new Promise<void>((resolve) => (giveEdit = resolve));
    await page.route(`**/api/v1/performances/${performanceId}`, async (route) => {
      await edit;
      await route.continue();
    });
    if (!saved) {
      await page.route("**/edits", (route) =>
        route.fulfill({
          status: 503,
          json: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
        }),
      );
    }

    await page.getByLabel("Timecode of row 1", { exact: true }).fill("0:00");
    const asked = page.waitForRequest("**/edits/preview");
    await pressSave(page);
    await asked;
    const report = saved
      ? "Saved. Your edit is now the active tracklist, and the original is kept."
      : "The edit was not saved. Your changes are still here.";
    await expectReportAtSave(page, report);
    await expect(chapters("1 chapter")).toBeAttached();
    if (away) await page.evaluate(() => window.scrollTo(0, 0));
    const top = async () => (await save.boundingBox())?.y ?? NaN;
    const before = await top();
    const stays = async () => {
      if (away) {
        expect(await page.evaluate(() => window.scrollY)).toBe(0);
      } else {
        await expectReportAtSave(page, report);
        expect(Math.abs((await top()) - before)).toBeLessThanOrEqual(1);
      }
    };

    if (planFirst) {
      givePlan();
      await expect(chapters("2 chapters")).toBeAttached();
      await stays();
    }
    if (saved) {
      giveEdit();
      await expect(page.getByText(/^Editing the tracklist from .* \(Edited\)/)).toBeAttached();
      await expect(chapters("2 chapters")).toBeAttached();
      await stays();
    }
    givePlan();
    giveEdit();
    await page.unrouteAll({ behavior: "wait" });
  });
}
