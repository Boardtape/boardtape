// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Metadata editing and artwork replacement (work package 5.8, PUB-3, PUB-5,
// PIPE-4, ARC-4), through the real UI against a real server: from a
// performance's page the operator edits its title, and the republish moves
// its files to the path the new title gives; then uploads an image as its
// artwork, through the browser's own multipart upload, and the republish
// rewrites the cover, made from it in place of the source's thumbnail, and
// the audio, which embeds the cover (#448), and nothing else.
//
// The performance comes from the stand-in source (harness/stand-in-source.ts),
// added by a bookmarklet export with the recording's address, as in the
// chapter editor's test. Nothing reaches the network. All data is synthetic.

import { createHash } from "node:crypto";
import { mkdir, readdir, readFile } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext } from "@playwright/test";

import { untilPublished } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { libraryFiles } from "../harness/library-files";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

// The pipeline downloads, probes, renders and publishes: more than a page's wait.
const PUBLISHED_WITHIN_MS = 45_000;

// A 48 by 32 pixel blue PNG: the image the operator uploads.
const BLUE_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAADAAAAAgCAIAAADbtmxLAAAAUElEQVR4nM3OQQEAIBCAMCSDIeyfxzD+r4AswdY+lxKJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRh/B6YHJ3IBWMzLwCIAAAAASUVORK5CYII=",
  "base64",
);

async function created(request: APIRequestContext, path: string, data: unknown): Promise<{ id: number }> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as { id: number };
}

function only(files: Record<string, string>, suffix: string): string[] {
  return Object.keys(files).filter((key) => key.endsWith(suffix));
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

test("the operator edits the title and replaces the artwork, and each is published", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  test.setTimeout(3 * PUBLISHED_WITHIN_MS + 30_000);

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
    .poll(async () => only(await libraryFiles(folder), ".cue").length, { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toBe(1);
  const listed = (await (await page.request.get("/api/v1/performances")).json()) as { items: { id: number }[] };
  const performanceId = listed.items[0].id;
  // The cover is written after the CUE sheet.
  await untilPublished(page.request, performanceId);
  expect(only(await libraryFiles(folder), ".jpg")).toHaveLength(1); // from the source's thumbnail

  // PUB-5: the title, edited from the page; the files move to the path it gives.
  await page.goto(`/archive/${performanceId}`);
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title })).toBeVisible();
  await page.getByRole("button", { name: "Edit the details" }).click();
  await expect(page.getByLabel("Title")).toBeFocused();
  await page.getByLabel("Title").fill("Synthetic Encore");
  // #511: a link asks first while the typing is not saved, and Stay keeps it.
  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  await page.getByRole("navigation").getByRole("link", { name: "Activity" }).first().click();
  await expect(question).toBeVisible();
  await question.getByRole("button", { name: "Stay" }).click();
  await expect(question).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`/archive/${performanceId}$`));
  await expect(page.getByLabel("Title")).toHaveValue("Synthetic Encore");
  await page.getByRole("button", { name: "Save the details" }).click();
  await expect(page.getByText("The details are saved.")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Synthetic Encore" })).toBeVisible();
  await expect
    .poll(async () => only(await libraryFiles(folder), ".m4a").join(), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toContain("Synthetic Encore");
  await expect.poll(async () => only(await libraryFiles(folder), ".m4a").length).toBe(1);
  // The CUE sheet, which names the title, is written after the audio.
  await untilPublished(page.request, performanceId);

  // PUB-3: an uploaded image becomes the cover. The audio embeds the cover (#448),
  // so it is rewritten too, and the CUE sheet is not (PIPE-4).
  const before = await libraryFiles(folder);
  const [audio] = only(before, ".m4a");
  const [cover] = only(before, ".jpg");
  const artwork = page.getByRole("region", { name: "Artwork" });
  await expect(artwork.getByText("The cover is made from the source's thumbnail.")).toBeVisible();
  await artwork.getByLabel("Replace the artwork").setInputFiles({
    name: "synthetic-cover.png",
    mimeType: "image/png",
    buffer: BLUE_PNG,
  });
  await artwork.getByRole("button", { name: "Use this image" }).click();
  await expect(artwork.getByText("The artwork is replaced by the image you chose.")).toBeVisible();
  await expect(artwork.getByText("The cover is made from an image you uploaded.")).toBeVisible();
  await expect(artwork.getByRole("img", { name: "Cover of Synthetic Encore" })).toBeVisible();
  await expect
    .poll(
      async () => {
        const now = await libraryFiles(folder);
        return now[cover] !== before[cover] && now[audio] !== before[audio];
      },
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe(true);
  const after = await libraryFiles(folder);
  expect(Object.keys(after).sort()).toEqual(Object.keys(before).sort());
  const [cue] = only(before, ".cue");
  expect(after[cue]).toBe(before[cue]);
  // The audio holds the published cover's bytes.
  const coverBytes = await readFile(join(folder, cover));
  expect((await readFile(join(folder, audio))).includes(coverBytes)).toBe(true);
  // The upload is the only copy, so it is kept as uploaded in the data directory.
  const kept = join(instance.dataDir, "artwork", `performance-${performanceId}`);
  const [upload, ...others] = await readdir(kept);
  expect(others).toEqual([]);
  expect(createHash("sha256").update(await readFile(join(kept, upload))).digest("hex")).toBe(
    createHash("sha256").update(BLUE_PNG).digest("hex"),
  );
});
