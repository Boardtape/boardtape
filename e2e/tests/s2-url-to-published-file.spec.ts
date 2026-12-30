// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// S2 (PRD-0001) in full: a pasted URL becomes a published .m4a with tags and
// artwork, and the configured player is notified, with no further input after
// confirmation. Through the real UI: the Ingest screen recognises the address
// (ING-2), fetches its preview as a job (ING-3), and after one confirmation
// shows the performance and its jobs (ING-12); the server's pipeline does the
// rest. The library is the one S1 creates, 'Synthetic Sets' in
// <data_dir>/library, here made through the same routes the setup wizard
// calls. Its player is a webhook player instance, created through the API as
// docs/webhook-player.md shows; it
// sends to a test receiver on 127.0.0.1 (harness/webhook-receiver.ts), which
// checks each delivery's signature as docs/webhook-player.md says to (PLY-3).
// The notify job waits NOTIFY_DEBOUNCE (15 s) after the first published change
// before it sends, so the test waits for the delivery rather than for a
// fixed time (PLY-1). A fresh install has its YouTube source
// already (SRC-9): the tests find it, and it recognises a YouTube address
// offline. The first test's recording comes from the stand-in source
// (harness/stand-in-source.ts), so nothing reaches the network. The stand-in
// is a third-party plugin, which never gets an instance without the operator
// (SRC-9), so the tests create its instance as the operator would. The last
// test runs the default YouTube source itself, end to end: Update yt-dlp now
// (SRC-8) installs a stand-in yt-dlp from a package index on 127.0.0.1
// (harness/stand-in-ytdlp.ts), which writes real audio and never reaches
// YouTube. All data is synthetic.

import { execFile } from "node:child_process";
import { mkdir, readdir, readFile } from "node:fs/promises";
import { join, relative } from "node:path";
import { promisify } from "node:util";

import type { APIRequestContext } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { openIngest } from "../harness/shell";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";
import { serveStandInYtDlp, STAND_IN_YTDLP } from "../harness/stand-in-ytdlp";
import { WEBHOOK_SECRET } from "../harness/webhook-receiver";

const run = promisify(execFile);

test.use({ instanceOptions: { prepare: installStandInSource } });

// The pipeline downloads, probes, renders and publishes: more than a page's wait.
const PUBLISHED_WITHIN_MS = 45_000;
// The notify job's debounce (pipeline.core.NOTIFY_DEBOUNCE) is 15 s, and the
// delivery follows it.
const NOTIFIED_WITHIN_MS = 30_000;

async function created(request: APIRequestContext, path: string, data: unknown): Promise<{ id: number }> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as { id: number };
}

// The default source instance a fresh install has (SRC-9).
const DEFAULT_SOURCE = { kind: "source", plugin: "youtube", name: "YouTube", enabled: true, config: {} };

// A synthetic YouTube address: recognised offline, never fetched.
const YOUTUBE_ADDRESS = "https://www.youtube.com/watch?v=BTsynth0001";

async function sourceInstances(request: APIRequestContext): Promise<Record<string, unknown>[]> {
  const response = await request.get("/api/v1/plugins/instances?kind=source");
  expect(response.status(), await response.text()).toBe(200);
  return ((await response.json()) as { items: Record<string, unknown>[] }).items;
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

async function tagsOf(file: string): Promise<Record<string, string>> {
  const { stdout } = await run("ffprobe", ["-v", "error", "-show_format", "-of", "json", file]);
  const format = (JSON.parse(stdout) as { format: { tags?: Record<string, string> } }).format;
  return Object.fromEntries(Object.entries(format.tags ?? {}).map(([k, v]) => [k.toLowerCase(), v]));
}

test("a pasted URL becomes a published .m4a with tags and artwork, and the player is notified, after one confirmation", async ({
  page,
  instance,
  signedIn,
  webhookReceiver,
}) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS + NOTIFIED_WITHIN_MS + 30_000);

  // S1's library, with a webhook player, and a source to add from.
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await created(page.request, "/api/v1/plugins/instances", {
    kind: "storage",
    plugin: "local",
    name: "Synthetic Sets",
    config: { root: folder },
  });
  const player = await created(page.request, "/api/v1/plugins/instances", {
    kind: "player",
    plugin: "webhook",
    name: "Synthetic Receiver",
    config: { url: webhookReceiver.url },
    secrets: { secret: WEBHOOK_SECRET },
  });
  await created(page.request, "/api/v1/libraries", {
    name: "Synthetic Sets",
    storage_instance_id: storage.id,
    player_instance_ids: [player.id],
  });
  // The only source instance is the default one, made at startup.
  expect(await sourceInstances(page.request)).toEqual([expect.objectContaining(DEFAULT_SOURCE)]);
  await created(page.request, "/api/v1/plugins/instances", {
    kind: "source",
    plugin: STAND_IN.plugin,
    name: "Synthetic Source",
  });

  // The Ingest screen opens on its address field, with the only library chosen.
  await page.goto("/ingest");
  await expect(page.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  await expect(page.getByText("Library: Synthetic Sets")).toBeVisible();

  // ING-2: recognised at once, offline.
  await page.getByLabel("Address", { exact: true }).fill(STAND_IN.closingSet.url);
  await expect(page.getByText("Synthetic Source (fake) recognises a single recording.")).toBeVisible();

  // ING-3: the preview is a job; once fetched, the item's details.
  await page.getByRole("button", { name: "Preview" }).click();
  const preview = page.getByRole("region", { name: "Preview" });
  // Exactly the title: the section also says it to a screen reader when the preview arrives.
  await expect(preview.getByText(STAND_IN.closingSet.title, { exact: true })).toBeVisible();
  await expect(preview.getByText(STAND_IN.closingSet.uploader)).toBeVisible();
  await expect(preview.getByText(STAND_IN.closingSet.duration)).toBeVisible();
  await expect(preview.getByText("Not yet")).toBeVisible();
  // Nothing is in the library until the operator confirms (ING-1).
  expect(await filesBelow(folder)).toEqual([]);

  // The one confirmation; ING-12: the performance and its jobs.
  await preview.getByRole("button", { name: "Add to Synthetic Sets" }).click();
  const added = page.getByRole("region", { name: "Added" });
  await expect(added.getByText("Added to Synthetic Sets:")).toBeVisible();
  await expect(added.getByRole("link", { name: "Add recording" })).toBeVisible();
  const performance = added.getByRole("link", { name: STAND_IN.closingSet.title });
  const address = await performance.getAttribute("href");
  const performanceId = Number(/\/archive\/(\d+)$/.exec(address ?? "")?.[1]);
  expect(performanceId).toBeGreaterThan(0);

  // No further input: the pipeline publishes it.
  await expect
    .poll(
      async () => {
        const response = await page.request.get(`/api/v1/performances/${performanceId}`);
        return ((await response.json()) as { state: string }).state;
      },
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe("published");

  // The published .m4a, with its tags, and its cover beside it.
  const files = await filesBelow(folder);
  const audio = files.filter((f) => f.endsWith(".m4a"));
  expect(audio).toHaveLength(1);
  const cover = audio[0].replace(/\.m4a$/, ".jpg");
  expect(files).toContain(cover);
  const jpeg = await readFile(join(folder, cover));
  expect([...jpeg.subarray(0, 2)]).toEqual([0xff, 0xd8]);
  const tags = await tagsOf(join(folder, audio[0]));
  expect(tags.title).toBe(STAND_IN.closingSet.title);
  expect(tags.artist).toBe(STAND_IN.closingSet.uploader);
  expect(tags.date).toBe("2026-03-03");

  // S2's last part, PLY-1 and PLY-3: the player is told, once, in a delivery
  // whose signature checks out, of the publication and its files' keys.
  await expect
    .poll(() => webhookReceiver.accepted.length, {
      message: `no accepted delivery; rejected: ${JSON.stringify(webhookReceiver.rejected)}`,
      timeout: NOTIFIED_WITHIN_MS,
      intervals: [500],
    })
    .toBe(1);
  expect(webhookReceiver.rejected).toEqual([]);
  const [delivery] = webhookReceiver.accepted;
  expect(delivery.type).toBe("publications.changed");
  expect(delivery.changes).toEqual([
    {
      event: "publication.created",
      publication_id: expect.any(String),
      storage_id: String(storage.id),
      paths: expect.objectContaining({ audio: audio[0], cover }),
      previous_paths: {},
    },
  ]);

  // The Archive shows it published.
  await performance.click();
  await expect(page.getByRole("heading", { level: 1, name: STAND_IN.closingSet.title })).toBeVisible();
  await expect(page.getByText("Published", { exact: true }).first()).toBeVisible();

  // Confirming the same address again adds nothing (ING-12, PIPE-3).
  await openIngest(page);
  await page.getByLabel("Address", { exact: true }).fill(STAND_IN.closingSet.url);
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("region", { name: "Preview" }).getByText(`Already, as ${STAND_IN.closingSet.title}`)).toBeVisible();
  await page.getByRole("button", { name: "Add to Synthetic Sets" }).click();
  await expect(page.getByText("Already in Synthetic Sets:")).toBeVisible();
  expect((await filesBelow(folder)).filter((f) => f.endsWith(".m4a"))).toEqual(audio);
  // A publication that did not change notifies no one (REC-5).
  expect(webhookReceiver.accepted).toHaveLength(1);
});

test("an address no source recognises says which sources there are, and nothing is queued", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await created(page.request, "/api/v1/plugins/instances", {
    kind: "storage",
    plugin: "local",
    name: "Synthetic Sets",
    config: { root: folder },
  });
  await created(page.request, "/api/v1/libraries", { name: "Synthetic Sets", storage_instance_id: storage.id });
  await created(page.request, "/api/v1/plugins/instances", {
    kind: "source",
    plugin: STAND_IN.plugin,
    name: "Synthetic Source",
  });

  await openIngest(page);
  await page.getByLabel("Address", { exact: true }).fill("https://elsewhere.invalid/watch/1");
  await expect(page.getByText("No source recognises this address.")).toBeVisible();
  await expect(page.getByText("fake (item, playlist, channel); youtube (item, playlist, channel)")).toBeVisible();
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByLabel("Address", { exact: true })).toHaveAttribute("aria-invalid", "true");
  const jobs = await page.request.get("/api/v1/jobs");
  expect(((await jobs.json()) as { items: unknown[] }).items).toEqual([]);
});

test("a fresh install has the YouTube source, which recognises a YouTube address with no request", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  // SRC-9: made at startup, after setup and with no library yet, by no one's request.
  const found = await sourceInstances(page.request);
  expect(found).toEqual([expect.objectContaining(DEFAULT_SOURCE)]);
  expect(found[0]).toMatchObject({ state: "ready", health: null });

  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await created(page.request, "/api/v1/plugins/instances", {
    kind: "storage",
    plugin: "local",
    name: "Synthetic Sets",
    config: { root: folder },
  });
  await created(page.request, "/api/v1/libraries", { name: "Synthetic Sets", storage_instance_id: storage.id });

  // ING-2: recognised at once, offline. Preview is not asked for: it would reach YouTube.
  await openIngest(page);
  await page.getByLabel("Address", { exact: true }).fill(YOUTUBE_ADDRESS);
  await expect(page.getByText("YouTube (youtube) recognises a single recording.")).toBeVisible();
  const jobs = await page.request.get("/api/v1/jobs");
  expect(((await jobs.json()) as { items: unknown[] }).items).toEqual([]);
});

test.describe("the default YouTube source, with yt-dlp updated now", () => {
  test.use({ instanceOptions: { prepare: serveStandInYtDlp } });

  test("a pasted YouTube address becomes a published .m4a through the default source (SRC-8, SRC-9)", async ({
    page,
    instance,
    signedIn,
  }) => {
    void signedIn;
    test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);
    const folder = join(instance.dataDir, "library");
    await mkdir(folder);
    const storage = await created(page.request, "/api/v1/plugins/instances", {
      kind: "storage",
      plugin: "local",
      name: "Synthetic Sets",
      config: { root: folder },
    });
    await created(page.request, "/api/v1/libraries", { name: "Synthetic Sets", storage_instance_id: storage.id });
    // The default source, made at startup, is the only one (SRC-9).
    expect(await sourceInstances(page.request)).toEqual([expect.objectContaining(DEFAULT_SOURCE)]);

    // SRC-8: the operator updates yt-dlp from the YouTube section; it passes
    // its self-test, and the section says it is the one used now, and why.
    await page.goto("/settings/sources");
    await page.getByRole("button", { name: "Update yt-dlp now" }).click();
    await expect(
      page.getByText(`yt-dlp ${STAND_IN_YTDLP.version} is installed, and the next download uses it.`),
    ).toBeVisible({ timeout: 30_000 });
    const row = page.getByRole("row").filter({ hasText: "Installed by Update yt-dlp now" });
    await expect(row).toContainText(STAND_IN_YTDLP.version);

    // ING-2, ING-3: the default source recognises the address and previews it.
    await openIngest(page);
    await page.getByLabel("Address", { exact: true }).fill(STAND_IN_YTDLP.url);
    await expect(page.getByText("YouTube (youtube) recognises a single recording.")).toBeVisible();
    await page.getByRole("button", { name: "Preview" }).click();
    const preview = page.getByRole("region", { name: "Preview" });
    await expect(preview.getByText(STAND_IN_YTDLP.title, { exact: true })).toBeVisible({ timeout: 20_000 });
    await expect(preview.getByText(STAND_IN_YTDLP.uploader)).toBeVisible();
    await expect(preview.getByText(STAND_IN_YTDLP.duration)).toBeVisible();

    // One confirmation, and the pipeline downloads, renders and publishes it.
    await preview.getByRole("button", { name: "Add to Synthetic Sets" }).click();
    const added = page.getByRole("region", { name: "Added" });
    const performance = added.getByRole("link", { name: STAND_IN_YTDLP.title });
    const performanceId = Number(/\/archive\/(\d+)$/.exec((await performance.getAttribute("href")) ?? "")?.[1]);
    expect(performanceId).toBeGreaterThan(0);
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`/api/v1/performances/${performanceId}`);
          return ((await response.json()) as { state: string }).state;
        },
        { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
      )
      .toBe("published");

    // The stand-in's real audio, tagged, with its cover beside it.
    const files = await filesBelow(folder);
    const audio = files.filter((f) => f.endsWith(".m4a"));
    expect(audio).toHaveLength(1);
    expect(files).toContain(audio[0].replace(/\.m4a$/, ".jpg"));
    const tags = await tagsOf(join(folder, audio[0]));
    expect(tags.title).toBe(STAND_IN_YTDLP.title);
    expect(tags.date).toBe(STAND_IN_YTDLP.date);
    const { stdout } = await run("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", join(folder, audio[0])]);
    expect(Number(stdout)).toBeGreaterThan(11);
  });
});
