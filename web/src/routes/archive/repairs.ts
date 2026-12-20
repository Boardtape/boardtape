// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's calls to check and repair its files (ARC-4, work
// package 6.5): check them against the library (REC-1, REC-2), republish it,
// replacing only the changed files the operator confirms (REC-3), and download
// its recording again when its downloaded audio is gone (REC-6).

import type { JobSummary, PerformanceDetail, Republished } from "../../api/schema";
import { clientFor, type Fetch } from "../../session/http";
import { attempt, type Result } from "./calls";

type FileRow = NonNullable<PerformanceDetail["publication"]>["files"][number];

export function checkPerformance(fetchFn: Fetch, id: number): Promise<Result<JobSummary>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/check", {
      params: { path: { performance_id: id } },
    }),
  );
}

export function republishPerformance(
  fetchFn: Fetch,
  id: number,
  overwrite: readonly number[] = [],
): Promise<Result<Republished>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/republish", {
      params: { path: { performance_id: id } },
      body: { overwrite: [...overwrite] },
    }),
  );
}

export function downloadPerformance(fetchFn: Fetch, id: number): Promise<Result<JobSummary>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/download", {
      params: { path: { performance_id: id } },
    }),
  );
}

// The performance's files that the last check found changed outside Boardtape.
export function changedFiles(p: PerformanceDetail): FileRow[] {
  return (p.publication?.files ?? []).filter((f) => f.status === "changed");
}
