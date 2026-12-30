// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Delete to the trash and restore (work package 6.6, REC-7, REC-8, ARC-4),
// through the real UI against a real server: from a performance's page the
// operator deletes it, after the confirmation, and its files leave the
// library for the library's trash; its page then offers Restore, which puts
// the same files back at the same paths.
//
// The performance comes from the stand-in source (harness/stand-in-source.ts),
// added by a bookmarklet export with the recording's address, as in the
// metadata test. Nothing reaches the network. All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext } from "@playwright/test";

import { untilPublished } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { libraryFiles } from "../harness/library-files";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

// The pipeline downloads, probes, renders and publishes: more than a page's wait.
const PUBLISHED_WITHIN_MS = 45_000;
// The trash and restore jobs move files by a rename each.
const MOVED_WITHIN_MS = 15_000;

// The status of the performance's latest job of `kind`, as its page reads it.
async function latestJob(request: APIRequestContext, performanceId: number, kind: string): Promise<string | undefined> {
  const response = await request.get(`/api/v1/performances/${performanceId}`);
  const body = (await response.json()) as { jobs: { kind: string; status: string }[] };
  return body.jobs.find((j) => j.kind === kind)?.status;
}

async function created(request: APIRequestContext, path: string, data: unknown): Promise<{ id: number }> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as { id: number };
}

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

test("the operator deletes a performance to the trash, then restores it", async ({ page, instance, signedIn }) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS + 2 * MOVED_WITHIN_MS + 30_000);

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
  const submitted = await page.request.post(`/api/v1/libraries/${library.id}/ingest/tracklists`, {
    data: { data: EXPORT, url: STAND_IN.closingSet.url },
  });
  expect(submitted.status(), await submitted.text()).toBe(202);
  await expect
    .poll(async () => Object.keys(await libraryFiles(folder)).filter((k) => k.endsWith(".cue")).length, {
      timeout: PUBLISHED_WITHIN_MS,
      intervals: [500],
    })
    .toBe(1);
  const listed = (await (await page.request.get("/api/v1/performances")).json()) as { items: { id: number }[] };
  const performanceId = listed.items[0].id;
  // The cover is written after the CUE sheet.
  await untilPublished(page.request, performanceId);
  const published = await libraryFiles(folder);

  // REC-7: Delete asks first, then the files leave the library.
  await page.goto(`/archive/${performanceId}`);
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title })).toBeVisible();
  await page.getByRole("button", { name: "Delete this performance" }).click();
  const dialog = page.getByRole("dialog", { name: "Delete this performance?" });
  await expect(dialog.getByText("moved into the library's trash")).toBeVisible();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  const trash = page.getByRole("region", { name: "In the trash" });
  await expect(trash).toBeVisible();
  await expect
    .poll(async () => Object.keys(await libraryFiles(folder)).length, { timeout: MOVED_WITHIN_MS, intervals: [250] })
    .toBe(0);
  const archive = (await (await page.request.get("/api/v1/performances")).json()) as { items: unknown[] };
  expect(archive.items).toEqual([]);
  // The files leave a moment before the job ends, and the page shows the job as
  // it was when it loaded: reload once it has ended.
  await expect
    .poll(() => latestJob(page.request, performanceId, "performance.trash"), {
      timeout: MOVED_WITHIN_MS,
      intervals: [250],
    })
    .toBe("succeeded");

  // REC-8: Restore puts the same files back at the same paths.
  await page.reload();
  await expect(trash.getByText("Its files are in the library's trash")).toBeVisible();
  await trash.getByRole("button", { name: "Restore" }).click();
  await expect(page.getByText("The performance is restored.")).toBeVisible();
  await expect
    .poll(async () => await libraryFiles(folder), { timeout: MOVED_WITHIN_MS, intervals: [250] })
    .toEqual(published);
  await page.reload();
  await expect(page.getByRole("region", { name: "In the trash" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Delete this performance" })).toBeVisible();
});
