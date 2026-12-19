// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the Ingest screen's tests only; never part of a build: an
// in-memory server for the ingest routes of work package 4.7 (#143), the
// subscribe routes of 6.4 (#217), the job cancel route and the library list,
// answered as the real ones are, and builders for their bodies. All data is
// synthetic.

import type {
  IngestAdded,
  IngestPreview,
  ItemPreview,
  JobSummary,
  LibraryOut,
  ListingPreview,
  Recognition,
  ScheduleChoice,
  ScheduleOut,
  SubscriptionChoice,
  SubscriptionEstimate,
  SubscriptionOut,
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
  // The bodies of the subscribe routes' requests, as "METHOD /path" to body.
  sent: { request: string; body: Record<string, unknown> }[];
  // The subscriptions created.
  subscriptions: SubscriptionOut[];
  // The listing subscription-estimate counts: how many items it read, newest
  // first, which of them are in the library already, and whether it was cut
  // off. Twelve, the fourth and the ninth, and no, unless a test says.
  listing: { listed: number; inLibrary: number[]; truncated: boolean };
}

export const LISTED = 12;
// The words the listing's even items have in their titles.
export const TITLE_WORDS = "closing set";

// The next three runs of each preset, from 2026-11-01 12:00 UTC, and of any
// cron expression: 02:30 on each of the next three days.
const UPCOMING: Record<string, string[]> = {
  hourly: ["2026-11-01T13:00:00Z", "2026-11-01T14:00:00Z", "2026-11-01T15:00:00Z"],
  every_6_hours: ["2026-11-01T18:00:00Z", "2026-11-02T00:00:00Z", "2026-11-02T06:00:00Z"],
  daily: ["2026-11-02T00:00:00Z", "2026-11-03T00:00:00Z", "2026-11-04T00:00:00Z"],
  cron: ["2026-11-02T02:30:00Z", "2026-11-03T02:30:00Z", "2026-11-04T02:30:00Z"],
};
const EXPRESSIONS: Record<string, string> = {
  hourly: "0 * * * *",
  every_6_hours: "0 */6 * * *",
  daily: "0 0 * * *",
};

// The schedule check: five fields read; anything else is refused on `field`.
function checked(choice: ScheduleChoice, field: string): ScheduleOut | Response {
  if (choice.cron != null && choice.cron.trim().split(/\s+/).length !== 5) {
    return json(422, {
      code: "schedule.invalid",
      message: "The cron expression needs five fields.",
      hint: "Write minute, hour, day of month, month and day of week.",
      retryable: false,
      fields: [{ location: "body", field, message: "The cron expression needs five fields.", code: "schedule.invalid" }],
    });
  }
  const preset = choice.preset ?? null;
  return {
    preset,
    cron: preset ? EXPRESSIONS[preset] : String(choice.cron).trim(),
    timezone: choice.timezone ?? "UTC",
    upcoming: UPCOMING[preset ?? "cron"],
  };
}

// What a subscription with `choice` would queue now from the listing.
function estimated(
  choice: SubscriptionChoice,
  schedule: ScheduleOut,
  { listed, inLibrary: present, truncated }: IngestServer["listing"],
  subscribed: number | null,
): SubscriptionEstimate {
  const filter = choice.title_filter ?? null;
  let queued = 0;
  let inLibrary = 0;
  let filtered = 0;
  let before = 0;
  for (let i = 0; i < listed; i++) {
    const titled = i % 2 === 0;
    if (filter && (filter.mode === "include") !== titled) {
      filtered++;
      continue;
    }
    const library = present.includes(i);
    const within =
      choice.backfill === "all" || (choice.backfill === "recent" && i < (choice.backfill_count ?? 0));
    if (library) inLibrary++;
    else if (within) queued++;
    else before++;
  }
  const reachesPast =
    choice.backfill === "all" || (choice.backfill === "recent" && (choice.backfill_count ?? 0) > listed);
  return {
    listed,
    would_queue: queued,
    in_library: inLibrary,
    live_or_upcoming: 0,
    filtered,
    before_backfill: before,
    truncated,
    at_least: truncated && reachesPast,
    subscribed,
    schedule,
  };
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
    sent: [],
    subscriptions: [],
    listing: { listed: LISTED, inLibrary: [3, 8], truncated: false },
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
      const ingest =
        path.startsWith("api/v1/ingest") ||
        path === "api/v1/subscriptions/schedule-check" ||
        /^api\/v1\/libraries\/\d+\/ingest/.test(path);
      const cancel = /^api\/v1\/jobs\/(\d+)\/cancel$/.exec(path);
      if (!ingest && !cancel) return fallback(input, init);
      server.requests.push(`${method} /${path}`);
      if (server.refuse === 0) throw new TypeError("Failed to fetch");
      if (server.refuse !== null) return problem(server.refuse, "synthetic.refused", "Refused.");
      const body = typeof init?.body === "string" && init.body ? (JSON.parse(init.body) as Record<string, unknown>) : {};
      if (path.includes("subscri")) server.sent.push({ request: `${method} /${path}`, body });
      if (method === "POST" && path === "api/v1/subscriptions/schedule-check") {
        const answer = checked(body as unknown as ScheduleChoice, "cron");
        return answer instanceof Response ? answer : json(200, answer);
      }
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
      const one =
        /^api\/v1\/libraries\/(\d+)\/ingest\/previews\/(\d+)(?:\/(confirm|subscription-estimate|subscribe))?$/.exec(path);
      const found = one ? server.previews.get(Number(one[2])) : undefined;
      if (!one || !found || found.library_id !== Number(one[1])) {
        return problem(404, "http.not_found", "There is no preview in this library.");
      }
      if (method === "GET" && !one[3]) return json(200, found);
      if (method === "POST" && (one[3] === "subscription-estimate" || one[3] === "subscribe")) {
        if (!found.listing) return problem(409, "subscription.not_a_listing", "Only a playlist or a channel can be subscribed to.");
        const choice = body as unknown as SubscriptionChoice;
        const schedule = checked(choice.schedule, "schedule.cron");
        if (schedule instanceof Response) return schedule;
        const existing = server.subscriptions.find(
          (s) => s.library_id === found.library_id && s.url === found.canonical_url,
        );
        if (one[3] === "subscription-estimate") {
          return json(200, estimated(choice, schedule, server.listing, existing?.id ?? null));
        }
        if (existing) {
          return problem(
            409,
            "subscription.exists",
            `This library is already subscribed to this ${found.kind}, as subscription ${existing.id}: ` +
              `api/v1/subscriptions/${existing.id}.`,
            "Find it in Settings, under Subscriptions, to run, pause or delete it.",
          );
        }
        const id = 70 + server.subscriptions.length;
        const subscription = subscriptionOut({
          id,
          library_id: found.library_id,
          kind: found.kind,
          url: found.canonical_url,
          backfill: choice.backfill,
          backfill_count: choice.backfill_count ?? null,
          title_filter: choice.title_filter ?? null,
          schedule,
          next_run_at: schedule.upcoming[0],
          active_run: job(950, { kind: "subscription.discover", subscription_id: id, library_id: found.library_id }),
        });
        server.subscriptions.push(subscription);
        return json(201, subscription);
      }
      if (method === "POST" && one[3] === "confirm") {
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

// A subscription to the synthetic playlist, as the subscription routes answer.
export function subscriptionOut(fields: Partial<SubscriptionOut> = {}): SubscriptionOut {
  return {
    id: 70,
    library_id: 1,
    source: SOURCE,
    kind: "playlist",
    external_id: "synthetic-playlist",
    url: PLAYLIST_URL,
    title: "Synthetic Playlist",
    backfill: "new",
    backfill_count: null,
    title_filter: null,
    paused: false,
    schedule: { preset: "hourly", cron: "0 * * * *", timezone: "UTC", upcoming: UPCOMING.hourly },
    next_run_at: UPCOMING.hourly[0],
    last_run: null,
    active_run: null,
    needs_attention: false,
    created_at: "2026-11-01T12:00:00Z",
    ...fields,
  };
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
