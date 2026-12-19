// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Archive screen's calls to the performance routes (work package 4.8,
// #144), through the generated client with the page's fetch (clientFor), so
// that the tests answer them. A 401 or a 403 is `denied`: the session has
// ended, or, in Home Assistant, its sign-in has.

import type {
  ErrorResponse,
  PagePerformanceSummary,
  PerformanceDetail,
  PerformanceState,
} from "../../api/schema";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";

export type Result<T> = { ok: true; data: T } | { ok: false; status: number; denied: boolean; error: ErrorResponse };

// How many performances a page of the list holds.
export const PAGE_SIZE = 50;

// The list's filters (ARC-1). No state chosen means every state but deleted;
// an empty search matches everything.
export interface Filters {
  search: string;
  states: readonly PerformanceState[];
  libraryId: number | null;
}

export const NO_FILTERS: Filters = { search: "", states: [], libraryId: null };

export function isFiltered(filters: Filters): boolean {
  return filters.search.trim() !== "" || filters.states.length > 0 || filters.libraryId !== null;
}

async function attempt<T>(call: () => Promise<{ data?: T; error?: unknown; response: Response }>): Promise<Result<T>> {
  try {
    const { data, error, response } = await call();
    if (response.ok && data !== undefined) return { ok: true, data };
    const status = response.status;
    return { ok: false, status, denied: status === 401 || status === 403, error: errorOf(error) };
  } catch {
    return { ok: false, status: 0, denied: false, error: UNREACHABLE };
  }
}

export function listPerformances(
  fetchFn: Fetch,
  filters: Filters,
  { cursor }: { cursor?: string | null } = {},
): Promise<Result<PagePerformanceSummary>> {
  const search = filters.search.trim();
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/performances", {
      params: {
        query: {
          limit: PAGE_SIZE,
          cursor: cursor ?? undefined,
          q: search === "" ? undefined : search,
          state: filters.states.length > 0 ? [...filters.states] : undefined,
          library_id: filters.libraryId ?? undefined,
        },
      },
    }),
  );
}

export function getPerformance(fetchFn: Fetch, id: number): Promise<Result<PerformanceDetail>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/performances/{performance_id}", {
      params: { path: { performance_id: id } },
    }),
  );
}
