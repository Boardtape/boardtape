// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Ingest screen's calls to the ingest routes (work package 4.7, #143, and
// the tracklist routes of 5.6, #210),
// through the generated client with the page's fetch (clientFor), so that the
// tests answer them. A 401 or a 403 is `denied`: the session has ended, or, in
// Home Assistant, its sign-in has. Cancelling a preview is cancelling its job.

import type {
  ErrorResponse,
  IngestAdded,
  IngestPreview,
  JobDetail,
  Recognition,
  ScheduleChoice,
  ScheduleOut,
  SubscriptionChoice,
  SubscriptionEstimate,
  SubscriptionOut,
  TracklistDraft as TracklistBody,
  TracklistPreview,
  TracklistSubmitted,
} from "../../api/schema";
import { url } from "../../lib/prefix";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";

export type {
  IngestAdded,
  IngestPreview,
  Recognition,
  ScheduleOut,
  SubscriptionEstimate,
  SubscriptionOut,
  TracklistBody,
  TracklistPreview,
  TracklistSubmitted,
};

export type Result<T> = { ok: true; data: T } | { ok: false; status: number; denied: boolean; error: ErrorResponse };

export async function attempt<T>(call: () => Promise<{ data?: T; error?: unknown; response: Response }>): Promise<Result<T>> {
  try {
    const { data, error, response } = await call();
    if (response.ok && data !== undefined) return { ok: true, data };
    const status = response.status;
    return { ok: false, status, denied: status === 401 || status === 403, error: errorOf(error) };
  } catch {
    return { ok: false, status: 0, denied: false, error: UNREACHABLE };
  }
}

// Which source claims a URL, offline (ING-2).
export function recognise(fetchFn: Fetch, address: string): Promise<Result<Recognition>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/ingest/recognise", { body: { url: address } }));
}

// Queue the preview of a URL for a library (ING-3, ING-4).
export function createPreview(fetchFn: Fetch, libraryId: number, address: string): Promise<Result<IngestPreview>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/previews", {
      params: { path: { library_id: libraryId } },
      body: { url: address },
    }),
  );
}

export function getPreview(fetchFn: Fetch, libraryId: number, id: number): Promise<Result<IngestPreview>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/libraries/{library_id}/ingest/previews/{job_id}", {
      params: { path: { library_id: libraryId, job_id: id } },
    }),
  );
}

// Add what the preview found to the library (ING-12). Idempotent.
export function confirmPreview(fetchFn: Fetch, libraryId: number, id: number): Promise<Result<IngestAdded>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/previews/{job_id}/confirm", {
      params: { path: { library_id: libraryId, job_id: id } },
    }),
  );
}

// Stop fetching a preview: cancel its job (ING-3).
export function cancelPreview(fetchFn: Fetch, id: number): Promise<Result<JobDetail>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/jobs/{job_id}/cancel", { params: { path: { job_id: id } } }));
}

// Where the preview's thumbnail is, under the page's prefix: the server
// fetched it, so the browser never contacts the source.
export function thumbnailUrl(libraryId: number, id: number): string {
  return url(`/api/v1/libraries/${libraryId}/ingest/previews/${id}/thumbnail`);
}

// A schedule, checked, with its next three run times (SUB-1).
export function checkSchedule(fetchFn: Fetch, schedule: ScheduleChoice): Promise<Result<ScheduleOut>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/subscriptions/schedule-check", { body: schedule }));
}

// What subscribing with these choices would queue at once (SUB-2, ING-4). Queues nothing.
export function estimateSubscription(
  fetchFn: Fetch,
  libraryId: number,
  id: number,
  choice: SubscriptionChoice,
): Promise<Result<SubscriptionEstimate>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/previews/{job_id}/subscription-estimate", {
      params: { path: { library_id: libraryId, job_id: id } },
      body: choice,
    }),
  );
}

// Subscribe the library to the preview's playlist or channel (ING-4, SUB-1).
export function subscribe(
  fetchFn: Fetch,
  libraryId: number,
  id: number,
  choice: SubscriptionChoice,
): Promise<Result<SubscriptionOut>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/previews/{job_id}/subscribe", {
      params: { path: { library_id: libraryId, job_id: id } },
      body: choice,
    }),
  );
}

// What a tracklist draft holds, the chapters it gives and the performance it
// is for (ING-8, ING-9). Stores nothing and queues nothing (ING-11).
export function previewTracklist(fetchFn: Fetch, libraryId: number, body: TracklistBody): Promise<Result<TracklistPreview>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/tracklists/preview", {
      params: { path: { library_id: libraryId } },
      body,
    }),
  );
}

// Confirm a tracklist draft: the server checks it again and queues its import
// (ING-11). The same draft again returns the same job (ING-12).
export function submitTracklist(fetchFn: Fetch, libraryId: number, body: TracklistBody): Promise<Result<TracklistSubmitted>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/tracklists", {
      params: { path: { library_id: libraryId } },
      body,
    }),
  );
}

// A job, to follow a tracklist's import once it is queued.
export function getJob(fetchFn: Fetch, id: number): Promise<Result<JobDetail>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: id } } }));
}
