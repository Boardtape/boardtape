// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the Archive screen's tests only; never part of a build: an
// in-memory server for the performance routes of work package 4.8 (#144), the
// tracklist routes of 5.2 and 5.7, the edit routes of 5.8, and the library
// list of 4.3, answered as the real ones are, and builders for their rows.
// All data is synthetic.

import type {
  DraftRow,
  DraftTracklist,
  EditedRow,
  LibraryOut,
  PerformanceDetail,
  PerformanceSummary,
  TracklistOut,
} from "../../api/schema";
import { readTimecode, toFrames } from "../../lib/timecode";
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
    artwork: { origin: "source", version: "source-1" },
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
        timed_rows: 3,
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
    source_audio: { kept: true, downloadable: true, refused: false },
    ...fields,
  };
}

// A tracklist's rows as the server reads them back: [timecode, artist, title].
export function tracklistContent(
  rows: readonly [string | null, string | null, string | null][],
  durationMs: number | null = 3_723_000,
): DraftTracklist {
  return planOf(
    rows.map(([timecode, artist, title]) => ({ from_position: null, timecode, artist, title })),
    durationMs,
  );
}

// What the server's planner makes of rows, simplified: a readable timecode
// before the end and after the chapter before starts a chapter; a row with the
// same timecode as the one before is merged into it; any other row is
// skipped, with the planner's reason.
export function planOf(rows: readonly EditedRow[], durationMs: number | null): DraftTracklist {
  const end = durationMs !== null ? toFrames(durationMs) : Number.POSITIVE_INFINITY;
  const chapters: DraftTracklist["plan"]["chapters"] = [];
  let last: { frames: number; position: number; chapter: number } | null = null;
  const planned: DraftRow[] = rows.map((row, position) => {
    const read = readTimecode(row.timecode ?? "");
    const base: DraftRow = {
      position,
      number: null,
      kind: "track",
      artist: row.artist ?? null,
      title: row.title ?? null,
      version: null,
      label: null,
      timecode: row.timecode ?? null,
      start_ms: read.kind === "time" ? read.ms : null,
      status: "skipped",
      chapter: null,
      merged_into: null,
      merged_because: null,
      skip_reason: null,
      warnings: [],
    };
    if (read.kind !== "time") {
      return { ...base, skip_reason: read.kind === "none" ? "no timestamp" : `unparseable timestamp '${row.timecode}'` };
    }
    const frames = toFrames(read.ms);
    if (frames >= end) return { ...base, skip_reason: "beyond end" };
    if (last !== null && frames === last.frames) {
      return { ...base, status: "merged", chapter: last.chapter, merged_into: last.position, merged_because: "same_time" };
    }
    if (last !== null && frames < last.frames) return { ...base, skip_reason: "non-monotonic" };
    const number = chapters.length + 1;
    chapters.push({
      number,
      performer: row.artist ?? "Unknown Artist",
      title: row.title ?? "ID",
      start_ms: number === 1 ? 0 : read.ms,
    });
    last = { frames, position, chapter: number };
    return { ...base, status: "chapter", chapter: number };
  });
  return {
    provider: "synthetic-import",
    provider_ref: null,
    title: "Synthetic Set",
    performer: "Synthetic Artist A",
    source_url: null,
    extracted_at: null,
    recording: null,
    row_count: rows.length,
    timed_rows: planned.filter((r) => r.start_ms !== null).length,
    timed: planned.some((r) => r.start_ms !== null),
    rows: planned,
    plan: {
      available: chapters.length > 0,
      reason: chapters.length > 0 ? null : "The tracklist gives no chapters: no usable timestamps in setlist.",
      duration_ms: durationMs,
      chapters,
    },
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
  // Each tracklist's rows and plan, by its id.
  contents: Map<number, DraftTracklist>;
  // The bodies of the POST requests it answered, by their path below the prefix.
  posted: { path: string; body: unknown }[];
  // Set, and saving an edit answers this instead.
  refuseSave: { status: number; body: unknown } | null;
  // Set, and a preview answers these problems.
  previewProblems: { field: string; message: string; code: string }[];
  // The edit routes' requests (5.8): "PATCH 3 {...}", "PUT 3 cover.png", "DELETE 3".
  edits: string[];
  // Set, and an edit route answers this instead.
  refuseEdit: { status: number; body: unknown } | null;
}

// The performance and library routes, in memory, over `fallback` for every
// other route (the session's, from test/mock-server.ts). Paging uses the
// offset as its cursor; the client never reads a cursor, so that is enough.
export function archiveServer(
  performances: PerformanceSummary[],
  { details = [], libraries = [library(1)], fallback, prefix = "", contents = [] }: {
    details?: PerformanceDetail[];
    contents?: [number, DraftTracklist][];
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
    contents: new Map(contents),
    posted: [],
    refuseSave: null,
    previewProblems: [],
    edits: [],
    refuseEdit: null,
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
          .sort((a, b) => {
            const added = Date.parse(b.created_at) - Date.parse(a.created_at) || b.id - a.id;
            if (query.get("sort") !== "performed") return added;
            // Newest performed first, then those with no date, as the server orders them.
            if (a.performed_on === b.performed_on) return added;
            if (a.performed_on === null) return 1;
            if (b.performed_on === null) return -1;
            return b.performed_on.localeCompare(a.performed_on);
          });
        const start = Number(query.get("cursor") ?? 0);
        const next = start + limit < all.length ? String(start + limit) : null;
        return json(200, { items: all.slice(start, start + limit), next_cursor: next });
      }
      if (method === "POST") {
        const text = typeof init?.body === "string" ? init.body : "";
        server.posted.push({ path, body: text ? JSON.parse(text) : null });
      }
      const tracklistRoute = /^api\/v1\/performances\/(\d+)\/tracklists\/(\d+)(?:\/(activate|edits\/preview|edits))?$/.exec(
        path,
      );
      if (tracklistRoute) {
        const performance = server.details.get(Number(tracklistRoute[1]));
        const tracklistId = Number(tracklistRoute[2]);
        const tracklist = performance?.tracklists.find((t) => t.id === tracklistId);
        const content = server.contents.get(tracklistId);
        if (!performance || !tracklist || !content) {
          return problem(404, "http.not_found", `Performance ${tracklistRoute[1]} has no tracklist ${tracklistId}.`);
        }
        const action = tracklistRoute[3];
        const duration = content.plan.duration_ms;
        if (action === undefined && method === "GET") return json(200, { tracklist, content });
        if (action === "edits/preview" && method === "POST") {
          const edit = server.posted[server.posted.length - 1]!.body as { rows: EditedRow[] };
          return json(200, { tracklist_id: tracklistId, content: planOf(edit.rows, duration), problems: server.previewProblems });
        }
        const activate = (chosen: TracklistOut) => {
          performance.tracklists = [
            { ...chosen, is_active: true },
            ...performance.tracklists.filter((t) => t.id !== chosen.id).map((t) => ({ ...t, is_active: false })),
          ];
          performance.tracklist_chosen = true;
        };
        const republish = {
          id: 900 + server.posted.length,
          kind: "pipeline.plan",
          status: "queued",
          library_id: performance.library.id,
          performance_id: performance.id,
          progress: null,
          error: null,
          created_at: at(0),
          started_at: null,
          finished_at: null,
        };
        if (action === "activate" && method === "POST") {
          const changed = !tracklist.is_active;
          activate(tracklist);
          return json(200, {
            performance_id: performance.id,
            tracklist_chosen: true,
            tracklists: performance.tracklists,
            republish: changed ? republish : null,
          });
        }
        if (action === "edits" && method === "POST") {
          if (server.refuseSave) return json(server.refuseSave.status, server.refuseSave.body);
          const edit = server.posted[server.posted.length - 1]!.body as { rows: EditedRow[] };
          const id = Math.max(...[...server.contents.keys()]) + 1;
          const saved: TracklistOut = {
            ...tracklist,
            id,
            origin: "edit",
            edited_from_id: tracklistId,
            row_count: edit.rows.length,
            created_at: at(3_600_000),
          };
          server.contents.set(id, planOf(edit.rows, duration));
          activate(saved);
          return json(200, {
            performance_id: performance.id,
            tracklist_chosen: true,
            tracklists: performance.tracklists,
            republish,
            tracklist_id: id,
            added: true,
          });
        }
      }
      const edited = editRoute(server, method, path, init);
      if (edited) return edited;
      const match = /^api\/v1\/performances\/(\d+)$/.exec(path);
      const found = match ? server.details.get(Number(match[1])) : undefined;
      if (!found) return problem(404, "http.not_found", `There is no performance ${match?.[1]}.`);
      return json(200, found);
    },
  };
  return server;
}


// The edit routes of 5.8: PATCH a performance, and PUT or DELETE its artwork.
// A change is applied to the stored detail, and answered with a republish.
function editRoute(server: ArchiveServer, method: string, path: string, init?: RequestInit): Response | null {
  const route = /^api\/v1\/performances\/(\d+)(\/artwork)?$/.exec(path);
  if (!route || method === "GET") return null;
  const performance = server.details.get(Number(route[1]));
  if (!performance) return problem(404, "http.not_found", `There is no performance ${route[1]}.`);
  const answer = (changed: boolean) =>
    json(200, {
      performance_id: performance.id,
      changed,
      republish: changed
        ? {
            id: 950 + server.edits.length,
            kind: "pipeline.plan",
            status: "queued",
            library_id: performance.library.id,
            performance_id: performance.id,
            progress: null,
            error: null,
            created_at: at(0),
            started_at: null,
            finished_at: null,
          }
        : null,
    });
  if (!route[2] && method === "PATCH") {
    const text = typeof init?.body === "string" ? init.body : "{}";
    server.edits.push(`PATCH ${performance.id} ${text}`);
    if (server.refuseEdit) return json(server.refuseEdit.status, server.refuseEdit.body);
    const edit = JSON.parse(text) as Partial<Pick<PerformanceDetail, "title" | "performer" | "performed_on">>;
    const changed = (["title", "performer", "performed_on"] as const).some(
      (name) => name in edit && edit[name] !== performance[name],
    );
    Object.assign(performance, edit);
    return answer(changed);
  }
  if (route[2] && method === "PUT") {
    const image = init?.body instanceof FormData ? init.body.get("image") : null;
    server.edits.push(`PUT ${performance.id} ${image instanceof File ? image.name : "(no image)"}`);
    if (server.refuseEdit) return json(server.refuseEdit.status, server.refuseEdit.body);
    performance.artwork = { origin: "upload", version: `upload-${server.edits.length}` };
    return answer(true);
  }
  if (route[2] && method === "DELETE") {
    server.edits.push(`DELETE ${performance.id}`);
    if (server.refuseEdit) return json(server.refuseEdit.status, server.refuseEdit.body);
    const changed = performance.artwork.origin === "upload";
    performance.artwork = { origin: "source", version: "source-1" };
    return answer(changed);
  }
  return null;
}
