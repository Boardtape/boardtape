// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the Ingest screen's tests only; never part of a build: an
// in-memory server for the ingest routes of work package 4.7 (#143), the job
// cancel route and the library list, answered as the real ones are, and
// builders for their bodies. All data is synthetic.

import type {
  IngestAdded,
  IngestPreview,
  ItemPreview,
  JobSummary,
  LibraryOut,
  ListingPreview,
  Recognition,
} from "../../api/schema";
import type { Fetch } from "../../session/http";

export const SOURCE = { id: 3, plugin: "fake", name: "Synthetic Source" };
export const ITEM_URL = "https://fake.invalid/item/SyntheticC3";
export const PLAYLIST_URL = "https://fake.invalid/playlist/synthetic-playlist";

export function library(id: number, name = `Synthetic Library ${id}`): LibraryOut {
  return {
    id,
    name,
    storage: { id: 100 + id, plugin: "local", name: `Storage ${id}` },
    path_layout: "{performer}/{date} {title}/{performer} - {title}.m4a",
    genre: "DJ Set",
    player_instance_ids: [],
    created_at: "2026-11-01T12:00:00Z",
    updated_at: "2026-11-01T12:00:00Z",
  };
}

export function job(id: number, fields: Partial<JobSummary> = {}): JobSummary {
  return {
    id,
    kind: "ingest.preview",
    status: "queued",
    library_id: 1,
    performance_id: null,
    subscription_id: null,
    depends_on_id: null,
    priority: 0,
    attempts: 0,
    max_attempts: 2,
    progress: null,
    error: null,
    worker: null,
    run_after: "2026-11-01T12:00:00Z",
    created_at: "2026-11-01T12:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-11-01T12:00:00Z",
    ...fields,
  };
}

export function item(fields: Partial<ItemPreview> = {}): ItemPreview {
  return {
    title: "Synthetic Artist - Closing Set",
    uploader: "Synthetic Channel",
    duration_ms: 9000,
    upload_date: "2026-03-03",
    live_status: "none",
    thumbnail: true,
    in_library: null,
    ...fields,
  };
}

export function listing(fields: Partial<ListingPreview> = {}): ListingPreview {
  return { total: 2, live_or_upcoming: 0, in_library: 1, to_queue: 1, truncated: false, ...fields };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function problem(status: number, code: string, message: string, hint: string | null = null): Response {
  return json(status, { code, message, hint, retryable: false, fields: [] });
}

export interface IngestServer {
  fetch: Fetch;
  libraries: LibraryOut[];
  previews: Map<number, IngestPreview>;
  // The requests to the ingest and job routes, as "METHOD /path".
  requests: string[];
  // What the next preview's job ends as, applied when the test calls finish().
  finish(id: number, outcome: Partial<IngestPreview>): void;
  // Set, and every ingest route answers this status; 0 throws, as an
  // unreachable server does.
  refuse: number | null;
  // What confirming answers, by preview id; a single item's default otherwise.
  added: Map<number, IngestAdded>;
}

function recognition(address: string): Recognition {
  const sources = [{ plugin: "fake", accepts: ["item", "playlist", "channel"], instances: [SOURCE] }];
  const match = /^https:\/\/fake\.invalid\/(item|playlist|channel)\/([A-Za-z0-9_-]+)$/.exec(address);
  if (!match) {
    return {
      url: address,
      recognised: null,
      message: "No source recognises this address.",
      hint: "The sources set up accept: fake (item, playlist, channel). Check the address and try again.",
      sources,
    };
  }
  return {
    url: address,
    recognised: { source: SOURCE, kind: match[1], id: match[2], canonical_url: address },
    message: null,
    hint: null,
    sources,
  };
}

// The ingest routes, in memory, over `fallback` for every other route (the
// session's, from test/mock-server.ts).
export function ingestServer({
  libraries = [library(1)],
  fallback,
  prefix = "",
}: {
  libraries?: LibraryOut[];
  fallback: Fetch;
  prefix?: string;
}): IngestServer {
  let nextId = 500;
  const server: IngestServer = {
    libraries,
    previews: new Map(),
    requests: [],
    refuse: null,
    added: new Map(),
    finish(id, outcome) {
      const current = server.previews.get(id);
      if (!current) throw new Error(`no preview ${id}`);
      server.previews.set(id, { ...current, ...outcome, job: { ...current.job, ...(outcome.job ?? {}) } });
    },
    fetch: async (input, init) => {
      const address = new URL(input, "http://mock.test");
      const path = address.pathname.slice(prefix.length).replace(/^\/+/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      if (method === "GET" && path === "api/v1/libraries") {
        return json(200, { items: server.libraries, next_cursor: null });
      }
      const ingest = path.startsWith("api/v1/ingest") || /^api\/v1\/libraries\/\d+\/ingest/.test(path);
      const cancel = /^api\/v1\/jobs\/(\d+)\/cancel$/.exec(path);
      if (!ingest && !cancel) return fallback(input, init);
      server.requests.push(`${method} /${path}`);
      if (server.refuse === 0) throw new TypeError("Failed to fetch");
      if (server.refuse !== null) return problem(server.refuse, "synthetic.refused", "Refused.");
      const body = typeof init?.body === "string" && init.body ? (JSON.parse(init.body) as Record<string, unknown>) : {};
      if (method === "POST" && path === "api/v1/ingest/recognise") {
        return json(200, recognition(String(body.url).trim()));
      }
      if (cancel) {
        const found = server.previews.get(Number(cancel[1]));
        if (!found) return problem(404, "http.not_found", "There is no job.");
        server.finish(found.id, { job: { ...found.job, status: "cancelled" }, reason: "The preview was cancelled." });
        return json(200, {
          ...server.previews.get(found.id)!.job,
          waits_on: null,
          warnings: 0,
          retry: { available: true, reason: null },
          cancel: { available: false, reason: "The job was cancelled." },
        });
      }
      const create = /^api\/v1\/libraries\/(\d+)\/ingest\/previews$/.exec(path);
      if (method === "POST" && create) {
        const libraryId = Number(create[1]);
        const found = recognition(String(body.url).trim());
        if (!found.recognised) {
          return json(422, {
            code: "ingest.unrecognised",
            message: found.message,
            hint: found.hint,
            retryable: false,
            fields: [{ location: "body", field: "url", message: found.message, code: "ingest.unrecognised" }],
          });
        }
        const id = nextId++;
        const preview: IngestPreview = {
          id,
          library_id: libraryId,
          url: String(body.url).trim(),
          kind: found.recognised.kind,
          source: SOURCE,
          canonical_url: found.recognised.canonical_url,
          job: job(id, { library_id: libraryId }),
          item: null,
          listing: null,
          can_confirm: false,
          reason: "The preview is still being fetched.",
        };
        server.previews.set(id, preview);
        return json(202, preview);
      }
      const one = /^api\/v1\/libraries\/(\d+)\/ingest\/previews\/(\d+)(\/confirm)?$/.exec(path);
      const found = one ? server.previews.get(Number(one[2])) : undefined;
      if (!one || !found || found.library_id !== Number(one[1])) {
        return problem(404, "http.not_found", "There is no preview in this library.");
      }
      if (method === "GET" && !one[3]) return json(200, found);
      if (method === "POST" && one[3]) {
        if (!found.can_confirm) {
          const live = found.item && ["live", "upcoming"].includes(found.item.live_status);
          return live
            ? problem(409, "ingest.live_or_upcoming", found.reason ?? "Live.", "Add it again once the stream has ended.")
            : problem(409, "ingest.preview_not_ready", found.reason ?? "Not ready.");
        }
        const answer = server.added.get(found.id) ?? {
          library_id: found.library_id,
          performances: [
            {
              performance_id: 41,
              created: true,
              jobs: [job(900, { kind: "pipeline.ingest", performance_id: 41, max_attempts: 5 })],
            },
          ],
          skipped_live_or_upcoming: 0,
        };
        return json(200, answer);
      }
      return problem(405, "http.method_not_allowed", "Method not allowed.");
    },
  };
  return server;
}

// A preview's job, succeeded, as it is once its source has answered.
export function succeeded(id: number, fields: Partial<JobSummary> = {}): JobSummary {
  return job(id, {
    status: "succeeded",
    attempts: 1,
    started_at: "2026-11-01T12:00:01Z",
    finished_at: "2026-11-01T12:00:02Z",
    progress: { fraction: 1, stage: "metadata", message: "The preview is ready." },
    ...fields,
  });
}
