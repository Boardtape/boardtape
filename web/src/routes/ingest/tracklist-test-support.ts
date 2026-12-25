// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the tracklist half of the Ingest screen's tests only; never
// part of a build: an in-memory server for the tracklist preview and
// submission routes of 5.6 (#210), the job route and the performance routes
// the screen reads, answered as the real ones are, in front of the address
// half's (test-support.ts). All data is synthetic.

import type {
  DraftRow,
  DraftTracklist,
  FewerChapters,
  PerformanceSummary,
  TracklistDraft,
  TracklistPreview,
  TracklistSubmitted,
  TracklistTarget,
} from "../../api/schema";
import type { Fetch } from "../../session/http";
import { detail, performance } from "../archive/test-support";
import { job } from "./test-support";

export const IMPORT_JOB = 900;

// A bookmarklet export, as boardtape.tracklist/1 has it.
export function exportOf(fields: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema: "boardtape.tracklist/1",
    media: [{ source: "fake", id: "SyntheticC3", url: "https://fake.invalid/item/SyntheticC3" }],
    source_url: "https://tracklists.invalid/tracklist/synthetic-closing-set",
    set_title: "Synthetic Artist - Closing Set",
    dj: "Synthetic DJ",
    extracted_at: "2026-11-01T12:00:00.000Z",
    tracks: [
      { row: 0, number: "01", artist: "Synthetic One", title: "First Tune", label: null, timestamp: "0:00" },
      { row: 1, number: "w/", is_with: true, artist: "Synthetic Two", title: "Over It", label: null, timestamp: null },
      { row: 2, number: "02", artist: "Synthetic Three", title: "<b>Second</b> Tune", label: null, timestamp: "0:04" },
      { row: 3, number: "03", artist: "Synthetic Four", title: "Unplaced", label: null, timestamp: null },
    ],
    ...fields,
  };
}

// A CUE sheet with no recording named, as a person writes one.
export const CUE_SHEET = [
  'PERFORMER "Synthetic DJ"',
  'TITLE "Synthetic Hand Sheet"',
  'FILE "set.wav" WAVE',
  "  TRACK 01 AUDIO",
  '    TITLE "Cue Tune One"',
  "    INDEX 01 00:00:00",
  "  TRACK 02 AUDIO",
  '    TITLE "Cue Tune Two"',
  "    INDEX 01 00:04:00",
  "",
].join("\n");

export interface TracklistServer {
  fetch: Fetch;
  // The performances in library 1, by the recording each came from.
  performances: { summary: PerformanceSummary; recording: string | null }[];
  // The bodies of the tracklist routes' requests, as "preview" or "submit".
  posted: { route: "preview" | "submit"; body: TracklistDraft }[];
  // Set, and the submission answers this status; 0 throws, as an unreachable server does.
  refuseSubmit: number | null;
  // How many of the next requests for the import's job get no answer, as when
  // the network drops for a moment, and how many requests for it there were.
  jobUnanswered: number;
  jobRequests: number;
  // The performance's active tracklist, when a tracklist with fewer chapters than
  // it is asked about (SET-2): changed between preview and confirm, the confirm
  // is refused as the server refuses it.
  active: Omit<FewerChapters, "import_chapters"> | null;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function refusal(code: string, message: string, hint: string | null, field = "content"): Response {
  return json(422, { code, message, hint, retryable: false, fields: [{ location: "body", field, message, code }] });
}

function decoded(body: TracklistDraft): string {
  const binary = atob(body.content ?? "");
  return new TextDecoder().decode(Uint8Array.from(binary, (c) => c.charCodeAt(0)));
}

function row(position: number, fields: Partial<DraftRow>): DraftRow {
  return {
    position,
    number: null,
    kind: "track",
    artist: null,
    title: null,
    version: null,
    label: null,
    timecode: null,
    start_ms: null,
    status: "chapter",
    chapter: null,
    merged_into: null,
    merged_because: null,
    skip_reason: null,
    warnings: [],
    ...fields,
  };
}

function seconds(timecode: string): number {
  return timecode.split(":").reduce((total, part) => total * 60 + Number(part), 0);
}

// The 1001tracklists importer's reading, simplified: timed rows start
// chapters, w/ rows merge into the row before, untimed rows are skipped.
function fromExport(doc: Record<string, unknown>): DraftTracklist {
  const tracks = doc.tracks as Record<string, unknown>[];
  let chapter = 0;
  let head = 0;
  const rows = tracks.map((t, i) => {
    const base = {
      number: (t.number as string | null) ?? null,
      artist: (t.artist as string | null) ?? null,
      title: (t.title as string | null) ?? null,
      timecode: (t.timestamp as string | null) ?? null,
    };
    if (t.is_with === true || t.number === "w/") {
      return row(i, { ...base, status: "merged", chapter, merged_into: head, merged_because: "with" });
    }
    head = i;
    if (base.timecode === null) return row(i, { ...base, status: "skipped", skip_reason: "no timestamp" });
    chapter += 1;
    return row(i, { ...base, chapter, start_ms: seconds(base.timecode) * 1000 });
  });
  const media = (doc.media as { source: string; id: string; url?: string }[] | undefined) ?? [];
  const first = media[0];
  const chapters = rows
    .filter((r) => r.status === "chapter")
    .map((r) => ({ number: r.chapter!, performer: r.artist ?? "", title: r.title ?? "", start_ms: r.start_ms! }));
  return {
    provider: "1001tracklists",
    provider_ref: (doc.source_url as string | null) ?? null,
    title: (doc.set_title as string | null) ?? null,
    performer: (doc.dj as string | null) ?? null,
    source_url: (doc.source_url as string | null) ?? null,
    extracted_at: (doc.extracted_at as string | null) ?? null,
    recording: first ? { source: first.source, kind: "item", id: first.id, url: first.url ?? null } : null,
    row_count: rows.length,
    timed_rows: rows.filter((r) => r.start_ms !== null).length,
    timed: chapters.length > 0,
    rows,
    plan: { available: chapters.length > 0, reason: chapters.length > 0 ? null : "no usable timestamps", duration_ms: 9000, chapters },
  };
}

function fromCue(text: string): DraftTracklist {
  const titles = [...text.matchAll(/^\s+TITLE "(.*)"$/gm)].map((m) => m[1]);
  const starts = [...text.matchAll(/INDEX 01 (\d\d):(\d\d):\d\d/g)].map((m) => (Number(m[1]) * 60 + Number(m[2])) * 1000);
  const rows = titles.map((title, i) =>
    row(i, { number: String(i + 1).padStart(2, "0"), title, timecode: `0:0${starts[i] / 1000}`, start_ms: starts[i], chapter: i + 1 }),
  );
  return {
    provider: "manual",
    provider_ref: null,
    title: "Synthetic Hand Sheet",
    performer: "Synthetic DJ",
    source_url: null,
    extracted_at: null,
    recording: null,
    row_count: rows.length,
    timed_rows: rows.length,
    timed: true,
    rows,
    plan: {
      available: true,
      reason: null,
      duration_ms: 9000,
      chapters: rows.map((r) => ({ number: r.chapter!, performer: "", title: r.title!, start_ms: r.start_ms! })),
    },
  };
}

export function tracklistServer({ fallback, prefix = "" }: { fallback: Fetch; prefix?: string }): TracklistServer {
  const server: TracklistServer = {
    performances: [
      { summary: performance(7, { title: "Synthetic Artist - Closing Set" }), recording: "SyntheticC3" },
      { summary: performance(8, { title: "Synthetic Artist - Opening Set" }), recording: "SyntheticA1" },
    ],
    posted: [],
    refuseSubmit: null,
    jobUnanswered: 0,
    jobRequests: 0,
    active: null,
    fetch: async (input, init) => {
      const address = new URL(input, "http://mock.test");
      const path = address.pathname.slice(prefix.length).replace(/^\/+/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      const tracklists = /^api\/v1\/libraries\/(\d+)\/ingest\/tracklists(\/preview)?$/.exec(path);
      if (method === "POST" && tracklists) {
        const route = tracklists[2] ? "preview" : "submit";
        const body = JSON.parse(String(init?.body)) as TracklistDraft;
        server.posted.push({ route, body });
        if (route === "submit" && server.refuseSubmit !== null) {
          if (server.refuseSubmit === 0) throw new TypeError("Failed to fetch");
          return json(server.refuseSubmit, { code: "auth.required", message: "Sign in.", hint: null, retryable: false, fields: [] });
        }
        return read(server, Number(tracklists[1]), body, route);
      }
      if (method === "GET" && path === `api/v1/jobs/${IMPORT_JOB}`) {
        server.jobRequests += 1;
        if (server.jobUnanswered > 0) {
          server.jobUnanswered -= 1;
          throw new TypeError("Failed to fetch");
        }
        return json(200, { ...job(IMPORT_JOB, { kind: "tracklist.import", status: "succeeded", performance_id: 7 }), log: [] });
      }
      if (method === "GET" && path === "api/v1/performances") {
        const q = (address.searchParams.get("q") ?? "").toLowerCase();
        const items = server.performances.map((p) => p.summary).filter((p) => (p.title ?? "").toLowerCase().includes(q));
        return json(200, { items, next_cursor: null });
      }
      const one = /^api\/v1\/performances\/(\d+)$/.exec(path);
      if (method === "GET" && one) {
        const found = server.performances.find((p) => p.summary.id === Number(one[1]));
        if (!found) return json(404, { code: "not_found", message: "There is no such performance.", hint: null, retryable: false, fields: [] });
        return json(200, detail(found.summary.id, { ...found.summary }));
      }
      return fallback(input, init);
    },
  };
  return server;
}

function read(server: TracklistServer, libraryId: number, body: TracklistDraft, route: "preview" | "submit"): Response {
  const text = decoded(body);
  let tracklist: DraftTracklist;
  if (/^\s*TRACK \d\d AUDIO$/m.test(text)) {
    tracklist = fromCue(text);
  } else {
    let doc: unknown;
    try {
      doc = JSON.parse(text);
    } catch {
      return refusal(
        "tracklist.not_an_export",
        "This is not a tracklist Boardtape can read. No setlist provider set up reads it.",
        "Boardtape reads a tracklist exported with its bookmarklet, as the file it downloads or the text it copies, and a CUE sheet. Check that this is the right file.",
      );
    }
    const d = doc as Record<string, unknown>;
    if (typeof d !== "object" || d === null || d.schema !== "boardtape.tracklist/1") {
      return refusal(
        "tracklist.not_an_export",
        "This is not a tracklist Boardtape can read. No setlist provider set up reads it.",
        "Boardtape reads a tracklist exported with its bookmarklet, as the file it downloads or the text it copies, and a CUE sheet. Check that this is the right file.",
      );
    }
    tracklist = fromExport(d);
  }
  const target = targetOf(server, body, tracklist);
  const count = tracklist.plan.chapters.length;
  const fewer: FewerChapters | null =
    target.performance !== null && server.active !== null && count < server.active.active_chapters
      ? { import_chapters: count, ...server.active }
      : null;
  if (route === "preview") {
    const preview: TracklistPreview = {
      library_id: libraryId,
      importer: tracklist.provider,
      target,
      tracklists: [tracklist],
      fewer_chapters: fewer,
    };
    return json(200, preview);
  }
  if (target.performance === null && target.adds_recording === null) {
    return refusal("tracklist.no_performance", target.reason ?? "Choose a performance.", null, "performance_id");
  }
  const answer = body.fewer_chapters ?? null;
  if (answer !== null && answer.active_tracklist_id !== server.active?.active_tracklist_id) {
    return json(409, {
      code: "tracklist.active_changed",
      message: "The performance's active tracklist changed since the tracklist was previewed.",
      hint: "Look at the preview again, then choose which tracklist to keep active.",
      retryable: false,
      fields: [],
    });
  }
  if (answer === null && fewer !== null) {
    return json(409, {
      code: "tracklist.fewer_chapters",
      message: `This tracklist gives ${count} chapters, and the performance's active tracklist gives ${fewer.active_chapters} chapters.`,
      hint: "Choose whether to keep the active tracklist or to use this one, then confirm again.",
      retryable: false,
      fields: [],
    });
  }
  const submitted: TracklistSubmitted = {
    library_id: libraryId,
    job: job(IMPORT_JOB, { kind: "tracklist.import", status: "queued", performance_id: target.performance?.id ?? null }),
    queued: true,
    target,
  };
  return json(202, submitted);
}

function targetOf(server: TracklistServer, body: TracklistDraft, tracklist: DraftTracklist): TracklistTarget {
  const ref = (p: PerformanceSummary) => ({ id: p.id, state: p.state, title: p.title });
  if (body.performance_id != null) {
    const found = server.performances.find((p) => p.summary.id === body.performance_id);
    return found
      ? { performance: ref(found.summary), adds_recording: null, reason: null }
      : { performance: null, adds_recording: null, reason: `Performance ${body.performance_id} is not in this library.` };
  }
  if (body.url != null) {
    const id = body.url.split(/\//).at(-1) ?? "";
    const found = server.performances.find((p) => p.recording === id);
    if (found) return { performance: ref(found.summary), adds_recording: null, reason: null };
    return { performance: null, adds_recording: { source: "fake", kind: "item", id, url: body.url }, reason: null };
  }
  if (tracklist.recording === null) {
    return { performance: null, adds_recording: null, reason: "The tracklist does not say which recording it is for." };
  }
  const found = server.performances.find((p) => p.recording === tracklist.recording?.id);
  return found
    ? { performance: ref(found.summary), adds_recording: null, reason: null }
    : { performance: null, adds_recording: null, reason: "The recording the tracklist names is not in the library." };
}
