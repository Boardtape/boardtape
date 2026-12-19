// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the Archive screen's tests only; never part of a build: an
// in-memory server for the performance routes of work package 4.8 (#144) and
// the library list of 4.3, answered as the real ones are, and builders for
// their rows. All data is synthetic.

import type { LibraryOut, PerformanceDetail, PerformanceSummary } from "../../api/schema";
import type { Fetch } from "../../session/http";

const T0 = Date.parse("2026-11-01T12:00:00Z");

function at(offsetMs: number): string {
  return new Date(T0 + offsetMs).toISOString();
}

export function library(id: number, name = `Synthetic Library ${id}`): LibraryOut {
  return {
    id,
    name,
    storage: { id: 100 + id, plugin: "local", name: `Storage ${id}` },
    path_layout: "{performer}/{date} {title}/{performer} - {title}.m4a",
    genre: "DJ Set",
    player_instance_ids: [],
    created_at: at(0),
    updated_at: at(0),
  };
}

// A performance as the list shows it; a later id was added later.
export function performance(id: number, fields: Partial<PerformanceSummary> = {}): PerformanceSummary {
  return {
    id,
    title: `Synthetic Set ${id}`,
    performer: "Synthetic Artist A",
    performed_on: "2026-06-01",
    duration_ms: 3_723_000,
    state: "published",
    library: { id: 1, name: "Synthetic Library 1" },
    attention: null,
    created_at: at(id * 60_000),
    updated_at: at(id * 60_000),
    ...fields,
  };
}

// A performance as its page shows it: published, with nothing wrong.
export function detail(id: number, fields: Partial<PerformanceDetail> = {}): PerformanceDetail {
  return {
    ...performance(id),
    subscription_id: null,
    tracklist_chosen: true,
    deleted_at: null,
    recordings: [
      {
        id: 10 + id,
        origin: "download",
        source: "synthetic",
        source_kind: "item",
        external_id: `synthetic-item-${id}`,
        source_url: `https://media.example.test/watch/${id}`,
        import_path: null,
        duration_ms: 3_723_000,
        created_at: at(0),
      },
    ],
    tracklists: [
      {
        id: 20 + id,
        provider: "synthetic-import",
        provider_ref: null,
        origin: "import",
        is_active: true,
        row_count: 3,
        timed: true,
        recording_id: 10 + id,
        edited_from_id: null,
        created_at: at(0),
      },
    ],
    chapter_plan: {
      available: true,
      reason: null,
      tracklist_id: 20 + id,
      duration_ms: 3_723_000,
      chapters: [
        { number: 1, performer: "Synthetic Artist B", title: "First Track", start_ms: 0 },
        { number: 2, performer: "Synthetic Artist C", title: "Second Track", start_ms: 3_661_000 },
      ],
      skipped: [{ display: "Synthetic Artist D - No Time", reason: "no timestamp" }],
    },
    publication: {
      published_at: at(0),
      checked_at: at(86_400_000),
      files: [
        {
          id: 1,
          rendition: "audio",
          key: "Synthetic Artist A/2026-06-01 Synthetic Set/Synthetic Artist A - Synthetic Set.m4a",
          size: 123_456_789,
          status: "unchanged",
          checked_at: at(86_400_000),
        },
      ],
      deliveries: [
        {
          player_instance_id: 7,
          player_name: "Synthetic Player",
          event: "published",
          status: "delivered",
          detail: null,
          retryable: null,
          created_at: at(0),
          attempted_at: at(1000),
        },
      ],
    },
    jobs: [{ id: 301, kind: "pipeline.publish", status: "succeeded", created_at: at(0), finished_at: at(1000) }],
    problems: [],
    ...fields,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function problem(status: number, code: string, message: string): Response {
  return json(status, { code, message, hint: null, retryable: false, fields: [] });
}

export interface ArchiveServer {
  fetch: Fetch;
  performances: PerformanceSummary[];
  details: Map<number, PerformanceDetail>;
  libraries: LibraryOut[];
  // The requests for performances it has answered, as "GET path?query".
  requests: string[];
  // Set, and every performance route answers this status (401, 500).
  refuse: number | null;
}

// The performance and library routes, in memory, over `fallback` for every
// other route (the session's, from test/mock-server.ts). Paging uses the
// offset as its cursor; the client never reads a cursor, so that is enough.
export function archiveServer(
  performances: PerformanceSummary[],
  { details = [], libraries = [library(1)], fallback, prefix = "" }: {
    details?: PerformanceDetail[];
    libraries?: LibraryOut[];
    fallback: Fetch;
    prefix?: string;
  },
): ArchiveServer {
  const server: ArchiveServer = {
    performances,
    details: new Map(details.map((d) => [d.id, d])),
    libraries,
    requests: [],
    refuse: null,
    fetch: async (input, init) => {
      const address = new URL(input, "http://mock.test");
      const path = address.pathname.slice(prefix.length).replace(/^\/+/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      if (method === "GET" && path === "api/v1/libraries") {
        return json(200, { items: server.libraries, next_cursor: null });
      }
      if (!path.startsWith("api/v1/performances")) return fallback(input, init);
      server.requests.push(`${method} /${path}${address.search}`);
      if (server.refuse !== null) return problem(server.refuse, "synthetic.refused", "Refused.");
      const query = address.searchParams;
      if (path === "api/v1/performances") {
        const states = query.getAll("state");
        const library = query.get("library_id");
        const q = (query.get("q") ?? "").toLowerCase();
        const limit = Number(query.get("limit") ?? 50);
        const all = server.performances
          .filter((p) => (states.length === 0 ? p.state !== "deleted" : states.includes(p.state)))
          .filter((p) => library === null || p.library.id === Number(library))
          .filter(
            (p) => q === "" || [p.title, p.performer].some((text) => (text ?? "").toLowerCase().includes(q)),
          )
          .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at) || b.id - a.id);
        const start = Number(query.get("cursor") ?? 0);
        const next = start + limit < all.length ? String(start + limit) : null;
        return json(200, { items: all.slice(start, start + limit), next_cursor: next });
      }
      const match = /^api\/v1\/performances\/(\d+)$/.exec(path);
      const found = match ? server.details.get(Number(match[1])) : undefined;
      if (!found) return problem(404, "http.not_found", `There is no performance ${match?.[1]}.`);
      return json(200, found);
    },
  };
  return server;
}
