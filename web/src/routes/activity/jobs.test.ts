// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import {
  appendPage,
  applyJob,
  applySnapshot,
  EMPTY_LIST,
  kindLabel,
  NO_FILTERS,
  progressText,
  stageText,
  statusLabel,
  statusTone,
  waitingFor,
  type JobList,
} from "./jobs";
import { at, job } from "./test-support";

// ACT-5: a repeated event never adds a row, an older state never replaces a
// newer one, and a fresh snapshot replaces whatever was missed.

const ids = (list: JobList) => list.rows.map((row) => row.id);

test("an event replaces the job's row in place, and a repeated one changes nothing", () => {
  const list: JobList = { rows: [job(3), job(2), job(1)], nextCursor: null };
  const running = job(2, { status: "running", updated_at: at(100) });
  const after = applyJob(list, running, NO_FILTERS);
  expect(ids(after)).toEqual([3, 2, 1]);
  expect(after.rows[1].status).toBe("running");
  expect(applyJob(after, running, NO_FILTERS).rows).toEqual(after.rows);
});

test("an event older than the row shown is ignored", () => {
  const list: JobList = { rows: [job(1, { status: "succeeded", updated_at: at(200) })], nextCursor: null };
  const stale = job(1, { status: "running", updated_at: at(100) });
  expect(applyJob(list, stale, NO_FILTERS)).toBe(list);
});

test("a new job goes in its place, newest first", () => {
  const list: JobList = { rows: [job(3), job(1)], nextCursor: null };
  expect(ids(applyJob(list, job(4), NO_FILTERS))).toEqual([4, 3, 1]);
  expect(ids(applyJob(list, job(2), NO_FILTERS))).toEqual([3, 2, 1]);
});

test("a new job older than the pages loaded waits for its page", () => {
  const list: JobList = { rows: [job(5), job(4)], nextCursor: "next" };
  expect(applyJob(list, job(2), NO_FILTERS)).toBe(list);
  expect(ids(applyJob(list, job(6), NO_FILTERS))).toEqual([6, 5, 4]);
});

test("the filters decide what an event adds and what it removes", () => {
  const failedOnly = { statuses: ["failed"], libraryId: null };
  const list: JobList = { rows: [job(2, { status: "failed" })], nextCursor: null };
  expect(applyJob(list, job(3, { status: "running" }), failedOnly)).toBe(list);
  expect(ids(applyJob(list, job(3, { status: "failed" }), failedOnly))).toEqual([3, 2]);
  // Retried: it no longer matches, so it goes.
  expect(ids(applyJob(list, job(2, { status: "queued", updated_at: at(500) }), failedOnly))).toEqual([]);
  const library = { statuses: [], libraryId: 7 };
  expect(applyJob(EMPTY_LIST, job(1, { library_id: 8 }), library)).toBe(EMPTY_LIST);
  expect(ids(applyJob(EMPTY_LIST, job(1, { library_id: 7 }), library))).toEqual([1]);
});

test("a snapshot replaces the list, and the events that came while it was fetched go on top", () => {
  const snapshot = [job(1, { status: "running", updated_at: at(100) }), job(2)];
  const since = [
    job(1, { status: "succeeded", updated_at: at(150) }), // newer than the snapshot read
    job(2, { status: "queued", updated_at: at(1) }), // older: the snapshot wins
    job(3), // new
  ];
  const list = applySnapshot(snapshot, null, since, NO_FILTERS);
  expect(ids(list)).toEqual([3, 2, 1]);
  expect(list.rows.find((r) => r.id === 1)?.status).toBe("succeeded");
  expect(list.rows.find((r) => r.id === 2)?.updated_at).toBe(at(2));
});

test("the next page adds no second row for a job already shown", () => {
  const list: JobList = { rows: [job(5), job(4)], nextCursor: "a" };
  const next = appendPage(list, [job(4), job(3)], null);
  expect(ids(next)).toEqual([5, 4, 3]);
  expect(next.nextCursor).toBeNull();
});

test("progress, stage and status in words", () => {
  expect(progressText(job(1))).toBeNull();
  expect(progressText(job(1, { progress: { fraction: 0.25, done: 1, total: 4, stage: "counting" } }))).toBe(
    "25%, 1 of 4",
  );
  // A download's counts are bytes: grouped, and left out of the list.
  const download = job(1, { progress: { fraction: 0.64, done: 60313600, total: 94240000 } });
  expect(progressText(download)).toBe("64%, 60,313,600 of 94,240,000");
  expect(progressText(download, true)).toBe("64%");
  expect(progressText(job(1, { progress: { done: 22, total: 600 } }), true)).toBe("22 of 600");
  expect(progressText(job(1, { progress: { fraction: null, stage: null } }))).toBeNull();
  expect(stageText(job(1, { progress: { stage: "counting" } }))).toBe("counting");
  expect(statusLabel("cancelling")).toBe("Cancelling");
  expect(statusTone("failed")).toBe("failure");
  // A status this version does not know is shown as it came.
  expect(statusLabel("paused")).toBe("paused");
  expect(statusTone("paused")).toBe("neutral");
});

test("a queued job says what it waits for (ACT-8)", () => {
  expect(waitingFor(job(1))).toBeNull();
  expect(waitingFor(job(2, { depends_on_id: 1 }))).toEqual({ kind: "job", id: 1 });
  expect(waitingFor(job(3, { run_after: at(900), updated_at: at(60) }))).toEqual({
    kind: "time",
    at: at(900),
    rateLimited: false,
  });
  const limited = { code: "plugin.rate_limited", message: "Too many requests.", hint: null, retryable: true };
  expect(waitingFor(job(4, { run_after: at(900), updated_at: at(60), error: limited }))).toEqual({
    kind: "time",
    at: at(900),
    rateLimited: true,
  });
  expect(waitingFor(job(3, { status: "running", depends_on_id: 1 }))).toBeNull();
});

// The pipeline's job kinds are named in words; an unknown kind is shown as it is.
test("the pipeline's job kinds have labels", () => {
  expect(kindLabel("pipeline.ingest")).toBe("Add recording");
  expect(kindLabel("pipeline.download")).toBe("Download");
  expect(kindLabel("pipeline.import")).toBe("Import file");
  expect(kindLabel("pipeline.probe")).toBe("Read audio");
  expect(kindLabel("pipeline.plan")).toBe("Plan files");
  expect(kindLabel("pipeline.render")).toBe("Make files");
  expect(kindLabel("pipeline.publish")).toBe("Publish");
  expect(kindLabel("ingest.preview")).toBe("Preview address");
  expect(kindLabel("player.notify")).toBe("Notify players");
  expect(kindLabel("synthetic.unknown")).toBe("synthetic.unknown");
});
