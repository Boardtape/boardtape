// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// S3 (PRD-0001), M5's exit check: a bookmarklet export for a published
// recording gives it chapters and a CUE sidecar after one confirmation, and
// its cover is not rewritten. Through the real UI: the bookmarklet's primary
// route opens <base>/ingest#tracklist=<payload>, the export gzip-compressed
// and base64url-encoded as clients/bookmarklet/src/handoff.js encodes it; the
// Ingest screen takes the fragment out of the address at once (ING-6), shows
// the server's preview row by row (ING-8), and finds the performance from the
// recording the export names (ING-9). After the one confirmation the server's
// import job stores the tracklist and republishes, crediting the export's DJ
// as the performer in the tags and the CUE sheet (PUB-5). The library has the
// default layout, which names the performer, so the files move to the DJ's
// folder: the audio, whose tags changed, is written there, and the cover, whose
// content did not change, is moved, not written again (the same bytes, inode
// and modification time at its new path). Then, from the
// performance's page, Attach a tracklist opens Ingest with the performance
// chosen (ARC-4). Before that, a later export with one timed row, which would
// give the set fewer chapters, is asked about with both counts, and the
// operator keeps the set's chapters: nothing is published again (SET-2).
//
// The recording comes from the stand-in source (harness/stand-in-source.ts),
// added through the ingest routes as S2 adds it through the screen, so
// nothing reaches the network. All data is synthetic.

import { execFile } from "node:child_process";
import { mkdir, readdir, readFile, stat } from "node:fs/promises";
import { join, relative } from "node:path";
import { promisify } from "node:util";
import { gzipSync } from "node:zlib";

import type { APIRequestContext } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { smallTargets } from "../harness/measure";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

const run = promisify(execFile);

test.use({ instanceOptions: { prepare: installStandInSource } });

// The pipeline downloads, probes, renders and publishes: more than a page's wait.
const PUBLISHED_WITHIN_MS = 45_000;

async function created(request: APIRequestContext, path: string, data: unknown): Promise<{ id: number }> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as { id: number };
}

// Every visible file below `root`, by its path there.
async function filesBelow(root: string): Promise<string[]> {
  const entries = await readdir(root, { recursive: true, withFileTypes: true });
  return entries
    .filter((e) => e.isFile())
    .map((e) => relative(root, join(e.parentPath, e.name)))
    .filter((path) => !path.split("/").some((part) => part.startsWith(".")))
    .sort();
}

async function artistOf(file: string): Promise<string | undefined> {
  const { stdout } = await run("ffprobe", ["-v", "error", "-show_entries", "format_tags=artist", "-of", "json", file]);
  return (JSON.parse(stdout) as { format: { tags?: { artist?: string } } }).format.tags?.artist;
}

async function chaptersOf(file: string): Promise<{ start: number; title: string }[]> {
  const { stdout } = await run("ffprobe", ["-v", "error", "-show_chapters", "-of", "json", file]);
  const chapters = (JSON.parse(stdout) as { chapters: { start_time: string; tags?: { title?: string } }[] }).chapters;
  return chapters.map((c) => ({ start: Number(c.start_time), title: c.tags?.title ?? "" }));
}

// The bookmarklet's export of the closing set's tracklist, in its current
// schema: it names the recording it is for, and has two timed rows.
const EXPORT = {
  schema: "boardtape.tracklist/1",
  media: [{ source: STAND_IN.plugin, id: "SyntheticC3", url: STAND_IN.closingSet.url }],
  source_url: "https://tracklists.invalid/tracklist/synthetic-closing-set",
  set_title: STAND_IN.closingSet.title,
  dj: "Synthetic DJ",
  extracted_at: "2026-11-01T12:00:00.000Z",
  tracks: [
    { row: 0, number: "01", is_with: false, artist: "Synthetic One", title: "First Tune", label: null, timestamp: "0:00" },
    { row: 1, number: "02", is_with: false, artist: "Synthetic Two", title: "Second Tune", label: null, timestamp: "0:04" },
  ],
};

// A later export of the same set with a time on its first row only: one chapter.
const SPARSE_EXPORT = {
  ...EXPORT,
  extracted_at: "2026-11-02T12:00:00.000Z",
  tracks: [
    EXPORT.tracks[0],
    { row: 1, number: "02", is_with: false, artist: "Synthetic Two", title: "Second Tune", label: null, timestamp: null },
  ],
};

// The payload of <base>/ingest#tracklist=<payload>: gzip, then base64url.
function payloadOf(doc: unknown): string {
  return gzipSync(Buffer.from(JSON.stringify(doc))).toString("base64url");
}

async function performanceState(request: APIRequestContext, id: number): Promise<string> {
  const response = await request.get(`/api/v1/performances/${id}`);
  return ((await response.json()) as { state: string }).state;
}

test("S3: a bookmarklet export for a published recording gives it chapters and a CUE sidecar after one confirmation, and its cover is not rewritten", async ({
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

  // The recording, added and published with no tracklist, as S2 adds it.
  const previewed = await page.request.post(`/api/v1/libraries/${library.id}/ingest/previews`, {
    data: { url: STAND_IN.closingSet.url },
  });
  expect(previewed.ok(), await previewed.text()).toBe(true);
  const previewId = ((await previewed.json()) as { id: number }).id;
  await expect
    .poll(
      async () => {
        const response = await page.request.get(`/api/v1/libraries/${library.id}/ingest/previews/${previewId}`);
        return ((await response.json()) as { job: { status: string } }).job.status;
      },
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe("succeeded");
  const confirmed = await page.request.post(`/api/v1/libraries/${library.id}/ingest/previews/${previewId}/confirm`);
  expect(confirmed.ok(), await confirmed.text()).toBe(true);
  const performanceId = ((await confirmed.json()) as { performances: { performance_id: number }[] }).performances[0]
    .performance_id;
  await expect
    .poll(() => performanceState(page.request, performanceId), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toBe("published");

  const before = await filesBelow(folder);
  const audio = before.filter((f) => f.endsWith(".m4a"));
  expect(audio).toHaveLength(1);
  const cover = audio[0].replace(/\.m4a$/, ".jpg");
  expect(before).toEqual([audio[0], cover].sort());
  // The default layout names the performer: crediting the export's DJ moves the files there.
  expect(audio[0].startsWith(`${STAND_IN.closingSet.uploader}/`)).toBe(true);
  const moved = (path: string) => path.replaceAll(STAND_IN.closingSet.uploader, EXPORT.dj);
  const newAudio = moved(audio[0]);
  const newCover = moved(cover);
  const sidecar = newAudio.replace(/\.m4a$/, ".cue");
  expect(await chaptersOf(join(folder, audio[0]))).toEqual([]);
  const coverBytes = await readFile(join(folder, cover));
  const coverStat = await stat(join(folder, cover));

  // The bookmarklet's primary route: the export in the address's fragment.
  await page.goto(`/ingest#tracklist=${payloadOf(EXPORT)}`);
  await expect(page.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  // ING-6: out of the address as soon as it is read.
  await expect.poll(() => page.evaluate(() => window.location.hash)).toBe("");
  expect(new URL(page.url()).pathname).toBe("/ingest");

  // ING-8, ING-9: the preview, row by row, for the published performance.
  const preview = page.getByRole("region", { name: "The tracklist" });
  await expect(preview.getByText("A tracklist from the bookmarklet.")).toBeVisible();
  await expect(preview.getByRole("cell", { name: "First Tune" })).toBeVisible();
  await expect(preview.getByRole("cell", { name: "Second Tune" })).toBeVisible();
  await expect(preview.getByText("Chapter 2")).toBeVisible();
  await expect(preview.getByText(`It is for ${STAND_IN.closingSet.title}, in Synthetic Sets.`)).toBeVisible();
  // ING-11: nothing stored until the operator confirms.
  const listed = (await (await page.request.get(`/api/v1/performances/${performanceId}`)).json()) as {
    tracklists: unknown[];
  };
  expect(listed.tracklists).toEqual([]);

  // The one confirmation.
  await preview.getByRole("button", { name: `Attach to ${STAND_IN.closingSet.title}` }).click();
  const sent = page.getByRole("region", { name: "Tracklist sent" });
  await expect(sent.getByText("Its import is queued:")).toBeVisible();
  await expect(sent.getByText("Its chapters are being published again.")).toBeVisible({ timeout: PUBLISHED_WITHIN_MS });

  // The republish: chapters in the .m4a, and the CUE sidecar beside it.
  await expect
    .poll(async () => (await filesBelow(folder)).includes(sidecar), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toBe(true);
  await expect
    .poll(async () => (await chaptersOf(join(folder, newAudio))).map((c) => c.title), {
      timeout: PUBLISHED_WITHIN_MS,
      intervals: [500],
    })
    .toEqual(["Synthetic One - First Tune", "Synthetic Two - Second Tune"]);
  await expect
    .poll(() => performanceState(page.request, performanceId), { timeout: PUBLISHED_WITHIN_MS, intervals: [500] })
    .toBe("published");
  const cue = await readFile(join(folder, sidecar), "utf-8");
  expect(cue).toContain('TITLE "First Tune"');
  expect(cue).toContain('TITLE "Second Tune"');
  expect(cue).toContain("INDEX 01 00:04:00");
  expect((await chaptersOf(join(folder, newAudio)))[1].start).toBeCloseTo(4, 1);
  // PUB-5: the export's DJ is credited, not the channel that uploaded the set.
  expect(cue).toContain(`PERFORMER "${EXPORT.dj}"`);
  expect(await artistOf(join(folder, newAudio))).toBe(EXPORT.dj);

  // Only the files whose content changed are written: nothing is left at the old
  // paths, and the cover is the same file, moved, never written again.
  expect(await filesBelow(folder)).toEqual([newAudio, newCover, sidecar].sort());
  expect((await readFile(join(folder, newCover))).equals(coverBytes)).toBe(true);
  const after = await stat(join(folder, newCover));
  expect(after.mtimeMs).toBe(coverStat.mtimeMs);
  expect(after.ino).toBe(coverStat.ino);

  // SET-2: a later export with one timed row would give the set fewer chapters
  // than it has. Ingest says so with both counts before the confirm, and the
  // operator keeps the set's chapters by keyboard: the export is stored,
  // inactive, and nothing is published again.
  const jobsNow = async () =>
    Object.fromEntries(
      ((await (await page.request.get(`/api/v1/performances/${performanceId}`)).json()) as {
        jobs: { id: number; kind: string }[];
      }).jobs
        .filter((j) => j.kind !== "tracklist.import")
        .map((j) => [j.kind, j.id]),
    );
  const jobsBefore = await jobsNow();
  await page.goto(`/ingest#tracklist=${payloadOf(SPARSE_EXPORT)}`);
  const sparse = page.getByRole("region", { name: "The tracklist" });
  const question = sparse.getByRole("group", { name: "Fewer chapters than the set has now" });
  await expect(question.getByRole("status")).toHaveText(
    "This tracklist gives 1 chapter; the tracklist imported before gives 2 chapters.",
  );
  await expect(sparse.getByRole("button", { name: /^Attach to / })).toHaveCount(0);
  expect(await smallTargets(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
  await question.getByRole("button", { name: "Keep the tracklist imported before" }).focus();
  await page.keyboard.press("Enter");
  const kept = page.getByRole("region", { name: "Tracklist sent" });
  await expect(kept.getByRole("status")).toContainText("The tracklist imported before stays active, and nothing is published again.");
  await expect(kept.getByText("Succeeded")).toBeVisible({ timeout: PUBLISHED_WITHIN_MS });
  const stored = (await (await page.request.get(`/api/v1/performances/${performanceId}`)).json()) as {
    tracklists: { is_active: boolean; row_count: number }[];
  };
  expect(stored.tracklists.map((t) => [t.row_count, t.is_active]).sort()).toEqual([
    [2, false],
    [2, true],
  ]);
  expect(await jobsNow()).toEqual(jobsBefore);
  expect((await chaptersOf(join(folder, newAudio))).map((c) => c.title)).toEqual([
    "Synthetic One - First Tune",
    "Synthetic Two - Second Tune",
  ]);

  // ARC-4: from the performance's page, Attach a tracklist opens Ingest with it chosen.
  await sent.getByRole("link", { name: STAND_IN.closingSet.title }).click();
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title })).toBeVisible();
  await page.getByRole("link", { name: "Attach a tracklist" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  await expect.poll(() => new URL(page.url()).pathname).toBe("/ingest");
  await page.getByLabel("Tracklist file").setInputFiles({
    name: "hand-sheet.cue",
    mimeType: "application/x-cue",
    buffer: Buffer.from(
      ['TITLE "Synthetic Hand Sheet"', 'FILE "set.wav" WAVE', "  TRACK 01 AUDIO", '    TITLE "Cue Tune"', "    INDEX 01 00:00:00", ""].join(
        "\n",
      ),
    ),
  });
  const attach = page.getByRole("region", { name: "The tracklist" });
  await expect(attach.getByText(`You chose ${STAND_IN.closingSet.title}`)).toBeVisible();
  await expect(attach.getByRole("cell", { name: "Cue Tune" })).toBeVisible();
});
