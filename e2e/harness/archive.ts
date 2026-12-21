// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// An archive with something on every screen, for a test that looks at the
// screens rather than at the pipeline: one published performance with a
// tracklist (the stand-in source's closing set), its jobs, a queued fake job
// that waits for another, and a Music Assistant player whose server does not
// answer. The file must install the stand-in source and
// turn the fake job on: test.use({ instanceOptions: { env: FAKE_JOBS_ENV,
// prepare: installStandInSource } }). All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext } from "@playwright/test";

import { expect, type FakeJobs } from "./fixtures";
import type { Instance } from "./instance";
import { STAND_IN } from "./stand-in-source";

// The pipeline downloads, probes, renders and publishes.
export const PUBLISHED_WITHIN_MS = 45_000;

const EXPORT = {
  schema: "superset.tracklist/1",
  youtube_id: "BTsynth0009",
  set_title: STAND_IN.closingSet.title,
  dj: "Synthetic DJ",
  tracks: [
    { number: "1", timestamp: "0:00", artist: "Synthetic One", title: "First Tune" },
    { number: "2", timestamp: "0:04", artist: "Synthetic Two", title: "Second Tune" },
  ],
};

async function posted<T>(request: APIRequestContext, path: string, data: unknown, status: number): Promise<T> {
  const response = await request.post(path, { data });
  expect(response.status(), await response.text()).toBe(status);
  return (await response.json()) as T;
}

export interface PublishedSet {
  libraryId: number;
  performanceId: number;
  // The library's folder, on this computer.
  folder: string;
}

export interface FilledArchive extends PublishedSet {
  // The job that waits for another.
  waitingJobId: number;
  playerId: number;
}

const instances = "/api/v1/plugins/instances";

// A library with the one published performance. The file must install the
// stand-in source.
export async function publishSet(request: APIRequestContext, instance: Instance): Promise<PublishedSet> {
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await posted<{ id: number }>(
    request,
    instances,
    { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root: folder } },
    201,
  );
  const library = await posted<{ id: number }>(
    request,
    "/api/v1/libraries",
    { name: "Synthetic Sets", storage_instance_id: storage.id },
    201,
  );
  await posted(request, instances, { kind: "source", plugin: STAND_IN.plugin, name: "Synthetic Source" }, 201);
  await posted(
    request,
    `/api/v1/libraries/${library.id}/ingest/tracklists`,
    { data: EXPORT, url: STAND_IN.closingSet.url },
    202,
  );
  let performanceId = 0;
  await expect
    .poll(
      async () => {
        const listed = (await (await request.get("/api/v1/performances")).json()) as {
          items: { id: number; state: string }[];
        };
        performanceId = listed.items[0]?.id ?? 0;
        return listed.items[0]?.state;
      },
      { timeout: PUBLISHED_WITHIN_MS, intervals: [500] },
    )
    .toBe("published");
  return { libraryId: library.id, performanceId, folder };
}

export async function fillArchive(
  request: APIRequestContext,
  instance: Instance,
  fakeJobs: FakeJobs,
): Promise<FilledArchive> {
  // Port 1 of this computer: the connection is refused at once.
  const player = await posted<{ id: number }>(
    request,
    instances,
    {
      kind: "player",
      plugin: "music_assistant",
      name: "Synthetic Player",
      config: { url: "http://127.0.0.1:1" },
      secrets: { token: "synthetic-token-0001" },
    },
    201,
  );
  const published = await publishSet(request, instance);
  // Long enough to outlast the test, so the second one keeps waiting.
  const running = await fakeJobs.queue({ steps: 600, step_seconds: 1 });
  const waiting = await fakeJobs.queue({ depends_on: running.id });
  return { ...published, waitingJobId: waiting.id, playerId: player.id };
}
