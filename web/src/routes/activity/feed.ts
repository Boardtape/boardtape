// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Activity screen's data: a snapshot of the job list, kept current by the
// live stream (stream.ts), and fetched again after every reconnection and
// whenever the filters change (ACT-4, ACT-5). One stream for the screen, open
// while it is shown, whether it shows the list or a job.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import type { ErrorResponse } from "../../api/schema";
import { useFetch } from "../../session/http";
import { listJobs, MAX_PAGE_SIZE, PAGE_SIZE } from "./calls";
import { useStreamEnvironment } from "./environment";
import {
  appendPage,
  applyJob,
  applySnapshot,
  EMPTY_LIST,
  type Filters,
  type JobList,
  type JobSummary,
} from "./jobs";
import { JobStream, type RefreshResult, type StreamState } from "./stream";

export interface Feed {
  list: JobList;
  // Whether a snapshot has arrived yet.
  loaded: boolean;
  stream: StreamState;
  // Why the last snapshot failed, while it has not succeeded since.
  loadError: ErrorResponse | null;
  // How many snapshots have arrived: a job's view fetches its detail again
  // after each, since events may have been missed before it.
  snapshots: number;
  // Calls `listener` with each `job` event until the returned function is
  // called: a job's view follows its job this way.
  subscribe(listener: (job: JobSummary) => void): () => void;
  loadingMore: boolean;
  moreError: ErrorResponse | null;
  loadMore(): Promise<void>;
}

// A `job` event's data, checked enough to be used as a list row.
function asJob(data: unknown): JobSummary | null {
  if (typeof data !== "object" || data === null) return null;
  const job = data as Partial<JobSummary>;
  if (typeof job.id !== "number" || typeof job.status !== "string" || typeof job.updated_at !== "string") return null;
  if (typeof job.created_at !== "string" || typeof job.kind !== "string") return null;
  return job as JobSummary;
}

export function useJobFeed(filters: Filters, onDenied: () => void): Feed {
  const fetchFn = useFetch();
  const environment = useStreamEnvironment();
  const [list, setList] = useState<JobList>(EMPTY_LIST);
  const [loaded, setLoaded] = useState(false);
  const [stream, setStream] = useState<StreamState>({ kind: "connecting" });
  const [loadError, setLoadError] = useState<ErrorResponse | null>(null);
  const [snapshots, setSnapshots] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<ErrorResponse | null>(null);

  // What the stream's handlers read, always current.
  const latest = useRef({ filters, list, fetchFn, onDenied });
  useLayoutEffect(() => {
    latest.current = { filters, list, fetchFn, onDenied };
  });
  // The events that arrived while a snapshot was being fetched, applied on top
  // of it when it comes; null when no snapshot is being fetched.
  const since = useRef<JobSummary[] | null>(null);
  // Each snapshot's number: only the latest one asked for is applied.
  const asked = useRef(0);
  const listeners = useRef(new Set<(job: JobSummary) => void>());
  const subscribe = useCallback((listener: (job: JobSummary) => void) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);

  const refresh = useCallback(async (): Promise<RefreshResult> => {
    const { filters: wanted, list: shown, fetchFn: fetchWith } = latest.current;
    const mine = ++asked.current;
    since.current = [];
    const limit = Math.min(MAX_PAGE_SIZE, Math.max(PAGE_SIZE, shown.rows.length));
    const result = await listJobs(fetchWith, wanted, { limit });
    if (mine !== asked.current) return result.ok ? "ok" : result.denied ? "denied" : "failed";
    const missed = since.current ?? [];
    since.current = null;
    if (result.ok) {
      setList(applySnapshot(result.data.items, result.data.next_cursor, missed, wanted));
      setLoaded(true);
      setLoadError(null);
      setMoreError(null);
      setSnapshots((n) => n + 1);
      return "ok";
    }
    if (result.denied) return "denied";
    setLoadError(result.error);
    return "failed";
  }, []);

  // One stream while the screen is shown.
  useEffect(() => {
    const jobs = new JobStream(
      {
        state: (state) => {
          setStream(state);
          if (state.kind === "ended") latest.current.onDenied();
        },
        job: (data) => {
          const job = asJob(data);
          if (!job) return;
          since.current?.push(job);
          setList((current) => applyJob(current, job, latest.current.filters));
          for (const listener of listeners.current) listener(job);
        },
        refresh,
      },
      environment(),
    );
    jobs.start();
    return () => jobs.stop();
  }, [environment, refresh]);

  // A change of filters needs a new snapshot; the stream stays open. The first
  // snapshot comes after the stream's `ready`, not from here.
  const first = useRef(true);
  const statusKey = filters.statuses.join(",");
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    setList(EMPTY_LIST);
    setLoaded(false);
    void refresh();
  }, [statusKey, filters.libraryId, refresh]);

  const loadMore = useCallback(async () => {
    const { filters: wanted, list: shown, fetchFn: fetchWith } = latest.current;
    if (shown.nextCursor === null) return;
    const mine = asked.current;
    setLoadingMore(true);
    setMoreError(null);
    const result = await listJobs(fetchWith, wanted, { cursor: shown.nextCursor });
    setLoadingMore(false);
    if (mine !== asked.current) return; // a snapshot replaced the list meanwhile
    if (result.ok) setList((current) => appendPage(current, result.data.items, result.data.next_cursor));
    else if (result.denied) latest.current.onDenied();
    else setMoreError(result.error);
  }, []);

  return { list, loaded, stream, loadError, snapshots, subscribe, loadingMore, moreError, loadMore };
}
