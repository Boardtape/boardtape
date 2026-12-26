// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The failed jobs, for their count above the list: read with each snapshot of
// the list and kept current by the same events, by the list's own rules
// (jobs.ts). Whatever the status filter shows, they are all counted; the library
// filter holds for them as well.

import { useEffect, useState } from "react";

import { useFetch } from "../../session/http";
import { listJobs, MAX_PAGE_SIZE } from "./calls";
import type { Feed } from "./feed";
import { applyJob, applySnapshot, EMPTY_LIST, type Filters, type JobList, type JobSummary } from "./jobs";

export const FAILED_ONLY: readonly string[] = ["failed"];

export function useFailedJobs({ snapshots, subscribe }: Pick<Feed, "snapshots" | "subscribe">, libraryId: number | null): JobList {
  const fetchFn = useFetch();
  const [failed, setFailed] = useState<JobList>(EMPTY_LIST);
  useEffect(() => {
    if (snapshots === 0) return;
    const filters: Filters = { statuses: FAILED_ONLY, libraryId };
    // The events that arrive before the answer, applied on top of it.
    let since: JobSummary[] | null = [];
    let current = true;
    const stop = subscribe((job) => {
      since?.push(job);
      setFailed((list) => applyJob(list, job, filters));
    });
    void listJobs(fetchFn, filters, { limit: MAX_PAGE_SIZE }).then((result) => {
      if (!current) return;
      if (result.ok) setFailed(applySnapshot(result.data.items, result.data.next_cursor, since ?? [], filters));
      since = null;
    });
    return () => {
      current = false;
      stop();
    };
  }, [fetchFn, libraryId, snapshots, subscribe]);
  return failed;
}

// The count in words. The server counts none, so past one page it is a least.
export function failedText({ rows, nextCursor }: JobList): string {
  return nextCursor === null ? `${rows.length} failed` : `${rows.length} or more failed`;
}
