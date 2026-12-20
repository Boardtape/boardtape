// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's calls to delete it to the library's trash and to
// restore it (REC-7, REC-8, work package 6.6). Each answers with the job that
// moves its files.

import type { PerformanceDetail, TrashJob } from "../../api/schema";
import { clientFor, type Fetch } from "../../session/http";
import { attempt, type Result } from "./calls";

// How long a deleted performance can be restored (REC-8): 30 days, not a setting.
export const TRASH_DAYS = 30;

const DAY_MS = 24 * 60 * 60 * 1000;

export function deleted(p: PerformanceDetail): boolean {
  return p.state === "deleted";
}

// When the trash sweep removes a deleted performance for good, at the earliest.
export function purgedAfter(p: PerformanceDetail): string | null {
  if (!p.deleted_at) return null;
  return new Date(Date.parse(p.deleted_at) + TRASH_DAYS * DAY_MS).toISOString();
}

// The performance's latest job of `kind`, from its page.
export function latestJob(p: PerformanceDetail, kind: string): PerformanceDetail["jobs"][number] | undefined {
  return p.jobs.find((j) => j.kind === kind);
}

export function deletePerformance(fetchFn: Fetch, id: number): Promise<Result<TrashJob>> {
  return attempt(() =>
    clientFor(fetchFn).DELETE("/api/v1/performances/{performance_id}", {
      params: { path: { performance_id: id } },
    }),
  );
}

export function restorePerformance(fetchFn: Fetch, id: number): Promise<Result<TrashJob>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/restore", {
      params: { path: { performance_id: id } },
    }),
  );
}
