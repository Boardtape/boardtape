// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Activity screen's list of jobs, as plain data: the snapshot from
// GET /api/v1/jobs, kept current by the event stream's `job` events, which
// have the same shape as the list's items (JobSummary). Pure functions, so
// that the rules ACT-5 sets are tested on their own: a repeated event never
// adds a second row, an older state never replaces a newer one, and a fresh
// snapshot replaces whatever was missed.

import type { Tone } from "../../components/StatusBadge";
import type { JobSummary } from "../../api/schema";
import { archivePerformancePath, settingsSubscriptionPath } from "../../router/routes";

export type { JobSummary };

// The statuses the server has today (JobSummary.status); it may add more, which
// are shown as they come.
export const STATUSES = ["queued", "running", "cancelling", "succeeded", "failed", "cancelled"] as const;
export type Status = (typeof STATUSES)[number];

const STATUS_LABELS: Record<Status, string> = {
  queued: "Queued",
  running: "Running",
  cancelling: "Cancelling",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

const STATUS_TONES: Record<Status, Tone> = {
  queued: "neutral",
  running: "active",
  cancelling: "warning",
  succeeded: "success",
  failed: "failure",
  cancelled: "warning",
};

function isStatus(value: string): value is Status {
  return (STATUSES as readonly string[]).includes(value);
}

// A status in words (ACT-1: status is text as well as colour). An unknown one
// is shown as the server sent it.
export function statusLabel(status: string): string {
  return isStatus(status) ? STATUS_LABELS[status] : status;
}

export function statusTone(status: string): Tone {
  return isStatus(status) ? STATUS_TONES[status] : "neutral";
}

export function isActive(status: string): boolean {
  return status === "queued" || status === "running" || status === "cancelling";
}

// What a job does, in words. Kinds come from plugins and the core; one this
// version does not name is shown as it is.
const KIND_LABELS: Record<string, string> = {
  "development.fake": "Fake job (development)",
  "ingest.preview": "Preview address",
  "pipeline.ingest": "Add recording",
  "pipeline.import": "Import file",
  "pipeline.download": "Download",
  "pipeline.probe": "Read audio",
  "pipeline.plan": "Plan files",
  "pipeline.render": "Make files",
  "pipeline.publish": "Publish",
  "pipeline.republish": "Republish",
  "tracklist.import": "Import tracklist",
  "player.notify": "Notify players",
  "subscription.discover": "Check subscription",
  "library.relayout": "Move files to new layout",
  "library.check": "Check files",
  "performance.trash": "Move to trash",
  "performance.restore": "Restore from trash",
  "performance.purge": "Remove for good",
};

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

// The list's filters (ACT-2). No status chosen means every status.
export interface Filters {
  statuses: readonly string[];
  libraryId: number | null;
}

export const NO_FILTERS: Filters = { statuses: [], libraryId: null };

export function isFiltered(filters: Filters): boolean {
  return filters.statuses.length > 0 || filters.libraryId !== null;
}

export function matches(job: JobSummary, filters: Filters): boolean {
  if (filters.statuses.length > 0 && !filters.statuses.includes(job.status)) return false;
  if (filters.libraryId !== null && job.library_id !== filters.libraryId) return false;
  return true;
}

// The list's order, the server's: newest first, then the higher id.
export function newerFirst(a: JobSummary, b: JobSummary): number {
  const byCreated = Date.parse(b.created_at) - Date.parse(a.created_at);
  return byCreated !== 0 ? byCreated : b.id - a.id;
}

// Whether `next` describes the job no earlier than `current` does. Equal times
// count as newer: an event repeats what the snapshot already had.
export function isNoOlder(next: JobSummary, current: JobSummary): boolean {
  return Date.parse(next.updated_at) >= Date.parse(current.updated_at);
}

export interface JobList {
  // Newest first, every row matching the filters.
  rows: readonly JobSummary[];
  // Where the next page starts, or null when the list is complete.
  nextCursor: string | null;
}

export const EMPTY_LIST: JobList = { rows: [], nextCursor: null };

// The list after a `job` event: the row with the job's id replaced, unless the
// list has a newer state of it; added in its place when it is new and belongs
// on the pages loaded so far; removed when it no longer matches the filters.
export function applyJob(list: JobList, job: JobSummary, filters: Filters): JobList {
  const index = list.rows.findIndex((row) => row.id === job.id);
  if (index >= 0) {
    if (!isNoOlder(job, list.rows[index])) return list;
    const rows = [...list.rows];
    if (matches(job, filters)) rows[index] = job;
    else rows.splice(index, 1);
    return { ...list, rows };
  }
  if (!matches(job, filters)) return list;
  // A job older than the last row loaded belongs to a page not loaded yet,
  // when there is one.
  const last = list.rows.at(-1);
  if (list.nextCursor !== null && last !== undefined && newerFirst(job, last) > 0) return list;
  const rows = [...list.rows, job].sort(newerFirst);
  return { ...list, rows };
}

// A fresh snapshot, with the events that arrived while it was being fetched
// applied on top: the snapshot may have been read before they happened.
export function applySnapshot(
  snapshot: readonly JobSummary[],
  nextCursor: string | null,
  since: readonly JobSummary[],
  filters: Filters,
): JobList {
  let list: JobList = { rows: [...snapshot].sort(newerFirst), nextCursor };
  for (const job of since) list = applyJob(list, job, filters);
  return list;
}

// The next page added below the rows loaded so far, without a second row for a
// job already shown (it moved between the pages while they were read).
export function appendPage(list: JobList, page: readonly JobSummary[], nextCursor: string | null): JobList {
  const shown = new Set(list.rows.map((row) => row.id));
  return { rows: [...list.rows, ...page.filter((job) => !shown.has(job.id))], nextCursor };
}

// How far along a job is, in words, when it has said (ACT-1: progress when
// known). `brief` leaves out the counts where there is a percentage: a download
// counts bytes, eight digits of eight, which say little in a list (#575).
export function progressText(job: Pick<JobSummary, "progress">, brief = false): string | null {
  const progress = job.progress;
  if (!progress) return null;
  const fraction = typeof progress.fraction === "number" ? progress.fraction : null;
  const done = typeof progress.done === "number" ? progress.done : null;
  const total = typeof progress.total === "number" ? progress.total : null;
  const parts: string[] = [];
  if (fraction !== null) parts.push(`${Math.round(fraction * 100)}%`);
  if (done !== null && total !== null && !(brief && fraction !== null)) {
    parts.push(`${done.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")}`);
  }
  return parts.length > 0 ? parts.join(", ") : null;
}

export function stageText(job: Pick<JobSummary, "progress">): string | null {
  const stage = job.progress?.stage;
  return typeof stage === "string" && stage !== "" ? stage : null;
}

export function progressMessage(job: Pick<JobSummary, "progress">): string | null {
  const message = job.progress?.message;
  return typeof message === "string" && message !== "" ? message : null;
}

// Why a queued job has not started (ACT-8): it waits for another job, or for
// the time of its next attempt, which is later than its last change. That is a
// rate limit when its last attempt ended on its source's (the error the worker
// queued it again with), and otherwise a retry's backoff. A job queued to run
// at once has its next attempt at the time it was queued.
export type Waiting = { kind: "job"; id: number } | { kind: "time"; at: string; rateLimited: boolean };

export const RATE_LIMITED = "plugin.rate_limited";

export function waitingFor(job: JobSummary): Waiting | null {
  if (job.status !== "queued") return null;
  if (job.depends_on_id !== null) return { kind: "job", id: job.depends_on_id };
  if (Date.parse(job.run_after) > Date.parse(job.updated_at)) {
    return { kind: "time", at: job.run_after, rateLimited: job.error?.code === RATE_LIMITED };
  }
  return null;
}

// What a job works on (ACT-1), and the page of it: a performance's on the
// Archive screen, a subscription's in Settings. `titles` are the performances'
// (names.ts); one that is not among them is called by its number.
export function targetText(
  job: Pick<JobSummary, "performance_id" | "subscription_id">,
  titles: ReadonlyMap<number, string>,
): string {
  if (job.performance_id !== null) return titles.get(job.performance_id) ?? `Performance ${job.performance_id}`;
  if (job.subscription_id !== null) return `Subscription ${job.subscription_id}`;
  return "None";
}

export function targetPath(job: Pick<JobSummary, "performance_id" | "subscription_id">): string | null {
  if (job.performance_id !== null) return archivePerformancePath(job.performance_id);
  if (job.subscription_id !== null) return settingsSubscriptionPath(job.subscription_id);
  return null;
}

// A library's name, or its number when it is not among `libraries`.
export function libraryName(id: number, libraries: readonly { id: number; name: string }[]): string {
  return libraries.find((l) => l.id === id)?.name ?? `Library ${id}`;
}

export function libraryText(
  job: Pick<JobSummary, "library_id">,
  libraries: readonly { id: number; name: string }[],
): string {
  return job.library_id === null ? "None" : libraryName(job.library_id, libraries);
}

// Whether a retry can help, in words, by what the error says of it.
export function retryText(error: { retryable: boolean }): string {
  return error.retryable
    ? "A retry may help: the cause may have been temporary."
    : "A retry is unlikely to help until the cause is dealt with.";
}

export function attemptsText(job: Pick<JobSummary, "attempts" | "max_attempts">): string {
  return `${job.attempts} of ${job.max_attempts}`;
}
