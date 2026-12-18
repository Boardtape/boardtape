// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Activity screen's calls to the job routes (work package 3.5, #127),
// through the generated client with the page's fetch (clientFor), so that the
// tests answer them. A 401 or a 403 is `denied`: the session has ended, or, in
// Home Assistant, its sign-in has (ADR-0023 decision 21).

import type {
  ErrorResponse,
  JobDetail,
  JobLogLine,
  JobStatus,
  PageJobLogLine,
  PageJobSummary,
} from "../../api/schema";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";
import type { Filters } from "./jobs";

export type Result<T> = { ok: true; data: T } | { ok: false; denied: boolean; error: ErrorResponse };

// How many jobs a page of the list holds; the first page after a reconnection
// holds as many as were shown, up to the API's most.
export const PAGE_SIZE = 50;
export const MAX_PAGE_SIZE = 200;

function failed<T>(response: Response | undefined, error: unknown): Result<T> {
  const status = response?.status ?? 0;
  return { ok: false, denied: status === 401 || status === 403, error: response ? errorOf(error) : UNREACHABLE };
}

async function attempt<T>(call: () => Promise<{ data?: T; error?: unknown; response: Response }>): Promise<Result<T>> {
  try {
    const { data, error, response } = await call();
    if (response.ok && data !== undefined) return { ok: true, data };
    return failed(response, error);
  } catch {
    return failed(undefined, undefined);
  }
}

export function listJobs(
  fetchFn: Fetch,
  filters: Filters,
  { limit = PAGE_SIZE, cursor }: { limit?: number; cursor?: string | null } = {},
): Promise<Result<PageJobSummary>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/jobs", {
      params: {
        query: {
          limit,
          cursor: cursor ?? undefined,
          // The server refuses a status it does not know (422).
          status: filters.statuses.length > 0 ? (filters.statuses as JobStatus[]) : undefined,
          library_id: filters.libraryId ?? undefined,
        },
      },
    }),
  );
}

export function getJob(fetchFn: Fetch, id: number): Promise<Result<JobDetail>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: id } } }));
}

export function jobLog(
  fetchFn: Fetch,
  id: number,
  { afterId, cursor }: { afterId?: number; cursor?: string | null } = {},
): Promise<Result<PageJobLogLine>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/jobs/{job_id}/log", {
      params: {
        path: { job_id: id },
        query: { limit: MAX_PAGE_SIZE, after_id: afterId, cursor: cursor ?? undefined },
      },
    }),
  );
}

// Every line of a job's log after `afterId` (all of it without one), page by
// page, up to `maxPages` pages; the rest comes with the next call.
export async function jobLogSince(
  fetchFn: Fetch,
  id: number,
  afterId: number | undefined,
  maxPages = 10,
): Promise<Result<JobLogLine[]>> {
  const lines: JobLogLine[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < maxPages; page++) {
    const result = await jobLog(fetchFn, id, { afterId, cursor });
    if (!result.ok) return result;
    lines.push(...result.data.items);
    cursor = result.data.next_cursor;
    if (cursor === null) break;
  }
  return { ok: true, data: lines };
}

export function retryJob(fetchFn: Fetch, id: number): Promise<Result<JobDetail>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/jobs/{job_id}/retry", { params: { path: { job_id: id } } }),
  );
}

export function cancelJob(fetchFn: Fetch, id: number): Promise<Result<JobDetail>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/jobs/{job_id}/cancel", { params: { path: { job_id: id } } }),
  );
}
