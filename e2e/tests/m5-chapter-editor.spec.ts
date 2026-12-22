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

import type { APIRequestContext } from "@playwright/test";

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

test("the operator edits the active tracklist from the performance's page, and the edit is published", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(2 * PUBLISHED_WITHIN_MS + 30_000);

  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await created(page.request, "/api/v1/plugins/instances", {
    kind: "storage",
    plugin: "local",
    name: "Synthetic Sets",
    config: { root: folder },
  });
  const library = await created(page.request, "/api/v1/libraries", {
    name: "Synthetic Sets",
    storage_instance_id: storage.id,
  });
  await created(page.request, "/api/v1/plugins/instances", {
    kind: "source",
    plugin: STAND_IN.plugin,
    name: "Synthetic Source",
  });

  // The tracklist, with its recording's address: the import adds the recording.
  const submitted = await page.request.post(`/api/v1/libraries/${library.id}/ingest/tracklists`, {
    data: { data: EXPORT, url: STAND_IN.closingSet.url },
  });
  expect(submitted.status(), await submitted.text()).toBe(202);
  const importJob = ((await submitted.json()) as { job: { id: number } }).job.id;
  await expect
    .poll(
      async () => ((await (await page.request.get(`/api/v1/jobs/${importJob}`)).json()) as { status: string }).status,
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe("succeeded");
  const listed = (await (await page.request.get("/api/v1/performances")).json()) as { items: { id: number }[] };
  expect(listed.items).toHaveLength(1);
  const performanceId = listed.items[0].id;
  await expect
    .poll(async () => cueBelow(folder), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toContain('TITLE "Second Tune"');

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
