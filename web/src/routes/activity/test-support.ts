// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stand-ins for the Activity screen's tests only; never part of a build. A
// fake EventSource and a stream environment with time the test moves, and an
// in-memory server for the job routes of work package 3.5 (#127), answered as
// the real ones are. All data is synthetic.

import type { JobDetail, JobLogLine, JobSummary } from "../../api/schema";
import { url } from "../../lib/prefix";
import type { Fetch } from "../../session/http";
import type { EventSourceLike, StreamEnvironment } from "./stream";

// ------------------------------------------------------------------ the stream

export class FakeEventSource implements EventSourceLike {
  readyState = 0;
  onerror: ((event: Event) => void) | null = null;
  closed = false;
  private readonly listeners = new Map<string, ((event: MessageEvent) => void)[]>();

  constructor(readonly url: string) {}

  addEventListener(type: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }

  // What the server sends.
  emit(type: string, data: unknown) {
    if (this.closed) return;
    this.readyState = 1;
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  ready() {
    this.emit("ready", { ends_within: 240 });
  }

  job(job: JobSummary) {
    this.emit("job", job);
  }

  reconnect(reason = "expired") {
    this.emit("reconnect", { reason });
  }

  // A network failure, or a refused request: the browser fires `error`.
  fail() {
    if (this.closed) return;
    this.readyState = 2;
    this.onerror?.(new Event("error"));
  }

  // Closed without an event, as Home Assistant's window.stop() leaves it.
  closeSilently() {
    this.readyState = 2;
  }
}

interface Timer {
  at: number;
  callback: () => void;
  every: number | null;
}

export class FakeStreamEnvironment implements StreamEnvironment {
  readonly sources: FakeEventSource[] = [];
  time = Date.parse("2026-12-18T12:00:00Z");
  hidden = false;
  randomValue = 0;
  // When set, open() throws, as a browser without EventSource would.
  refuseToOpen = false;
  private timers = new Map<number, Timer>();
  private nextTimer = 1;
  private readonly visibilityListeners = new Set<() => void>();

  readonly document: StreamEnvironment["document"] = Object.defineProperty(
    {
      addEventListener: (_type: string, listener: () => void) => this.visibilityListeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => this.visibilityListeners.delete(listener),
    },
    "hidden",
    { get: () => this.hidden },
  ) as unknown as StreamEnvironment["document"];

  open(url: string): FakeEventSource {
    if (this.refuseToOpen) throw new Error("no EventSource");
    const source = new FakeEventSource(url);
    this.sources.push(source);
    return source;
  }

  get latest(): FakeEventSource {
    const source = this.sources.at(-1);
    if (!source) throw new Error("no stream was opened");
    return source;
  }

  // The streams opened and not closed.
  get openSources(): FakeEventSource[] {
    return this.sources.filter((s) => !s.closed);
  }

  setTimeout(callback: () => void, ms: number): unknown {
    const id = this.nextTimer++;
    this.timers.set(id, { at: this.time + ms, callback, every: null });
    return id;
  }

  clearTimeout(handle: unknown) {
    this.timers.delete(handle as number);
  }

  setInterval(callback: () => void, ms: number): unknown {
    const id = this.nextTimer++;
    this.timers.set(id, { at: this.time + ms, callback, every: ms });
    return id;
  }

  clearInterval(handle: unknown) {
    this.timers.delete(handle as number);
  }

  random() {
    return this.randomValue;
  }

  now() {
    return this.time;
  }

  // The delays of the one-off timers waiting, from now.
  get pending(): number[] {
    return [...this.timers.values()].filter((t) => t.every === null).map((t) => t.at - this.time);
  }

  // Move time on, running each timer that falls due, in order.
  advance(ms: number) {
    const until = this.time + ms;
    for (;;) {
      const due = [...this.timers.entries()].filter(([, t]) => t.at <= until).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [id, timer] = due;
      this.time = timer.at;
      if (timer.every === null) this.timers.delete(id);
      else timer.at += timer.every;
      timer.callback();
    }
    this.time = until;
  }

  setHidden(hidden: boolean) {
    this.hidden = hidden;
    for (const listener of [...this.visibilityListeners]) listener();
  }
}

// ------------------------------------------------------------------ the server

const T0 = Date.parse("2026-12-18T11:00:00Z");

export function at(seconds: number): string {
  return new Date(T0 + seconds * 1000).toISOString();
}

export function job(id: number, fields: Partial<JobSummary> = {}): JobSummary {
  return {
    id,
    kind: "development.fake",
    status: "queued",
    library_id: null,
    performance_id: null,
    subscription_id: null,
    depends_on_id: null,
    priority: 0,
    attempts: 0,
    max_attempts: 5,
    progress: null,
    error: null,
    worker: null,
    run_after: at(id),
    created_at: at(id),
    started_at: null,
    finished_at: null,
    updated_at: at(id),
    ...fields,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function problem(status: number, code: string, message: string, hint: string | null = null): Response {
  return json(status, { code, message, hint, retryable: false, fields: [] });
}

const FINISHED = new Set(["succeeded", "failed", "cancelled"]);

function actions(status: string): Pick<JobDetail, "retry" | "cancel"> {
  const yes = { available: true, reason: null };
  const no = (reason: string) => ({ available: false, reason });
  switch (status) {
    case "queued":
    case "running":
      return { retry: no("The job has not finished."), cancel: yes };
    case "cancelling":
      return { retry: no("The job is being cancelled."), cancel: no("The job is being cancelled.") };
    case "failed":
      return { retry: yes, cancel: no("The job has finished.") };
    case "cancelled":
      return { retry: yes, cancel: no("The job was cancelled.") };
    default:
      return { retry: no("The job succeeded."), cancel: no("The job has finished.") };
  }
}

export interface HeldRequest {
  request: string;
  release(): void;
}

export interface JobServer {
  fetch: Fetch;
  jobs: Map<number, JobSummary>;
  logs: Map<number, JobLogLine[]>;
  // The job requests it has answered, as "METHOD path?query".
  requests: string[];
  // The performances there are, by id, with their titles; one not here is gone.
  titles: Map<number, string | null>;
  // The requests for performances it has answered.
  titleRequests: string[];
  // Set, and every job route answers this status (401, 403, 500).
  refuse: number | null;
  // Set, and each job request that matches it ("METHOD path?query") is answered
  // as the server is when it arrives, but the answer is delivered only when the
  // test releases it: answers that cross on the way back.
  holding: RegExp | null;
  held: HeldRequest[];
  // A job's state changed on the server: its updated_at moves on.
  change(id: number, fields: Partial<JobSummary>): JobSummary;
  addLog(id: number, message: string, fields?: Partial<JobLogLine>): JobLogLine;
}

// The job routes, in memory, over `fallback` for every other route (the
// session's, from test/mock-server.ts).
export function jobServer(initial: JobSummary[], fallback: Fetch, prefix = ""): JobServer {
  const jobs = new Map(initial.map((j) => [j.id, j]));
  const logs = new Map<number, JobLogLine[]>();
  const requests: string[] = [];
  let clock = T0 + 10_000_000;
  let logId = 0;

  const detail = (j: JobSummary): JobDetail => {
    const other = j.depends_on_id !== null ? jobs.get(j.depends_on_id) : undefined;
    return {
      ...j,
      waits_on: other ? { id: other.id, kind: other.kind, status: other.status } : null,
      warnings: (logs.get(j.id) ?? []).filter((l) => l.level === "warning").length,
      ...actions(j.status),
    };
  };

  const server: JobServer = {
    jobs,
    logs,
    requests,
    titles: new Map(),
    titleRequests: [],
    refuse: null,
    holding: null,
    held: [],
    change(id, fields) {
      clock += 1000;
      const next = { ...jobs.get(id)!, ...fields, updated_at: new Date(clock).toISOString() };
      jobs.set(id, next);
      return next;
    },
    addLog(id, message, fields = {}) {
      const line: JobLogLine = {
        id: ++logId,
        attempt: 1,
        logged_at: new Date(clock).toISOString(),
        level: "info",
        message,
        code: null,
        hint: null,
        ...fields,
      };
      logs.set(id, [...(logs.get(id) ?? []), line]);
      return line;
    },
    fetch: async (input, init) => {
      const address = new URL(input, "http://mock.test");
      // Below the prefix, with no leading slash, as test/mock-server.ts has it.
      const path = address.pathname.slice(prefix.length).replace(/^\/+/, "");
      if (path.startsWith("api/v1/performances")) {
        server.titleRequests.push(`GET /${path}${address.search}`);
        const items = [...server.titles].map(([id, title]) => ({ id, title }));
        const id = Number(/\d+$/.exec(path)?.[0]);
        if (!id) return json(200, { items, next_cursor: null });
        const found = items.find((p) => p.id === id);
        return found ? json(200, found) : problem(404, "http.not_found", `There is no performance ${id}.`);
      }
      if (!path.startsWith("api/v1/jobs")) return fallback(input, init);
      const method = (init?.method ?? "GET").toUpperCase();
      requests.push(`${method} ${url(`/${path}`, "")}${address.search}`);
      if (server.refuse !== null) return problem(server.refuse, "auth.unauthenticated", "Sign in to continue.");
      const query = address.searchParams;
      if (method === "GET" && path === "api/v1/jobs") {
        const statuses = query.getAll("status");
        const library = query.get("library_id");
        const limit = Number(query.get("limit") ?? 50);
        const all = [...jobs.values()]
          .filter((j) => statuses.length === 0 || statuses.includes(j.status))
          .filter((j) => library === null || j.library_id === Number(library))
          .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at) || b.id - a.id);
        const start = Number(query.get("cursor") ?? 0);
        const items = all.slice(start, start + limit);
        const next = start + limit < all.length ? String(start + limit) : null;
        return json(200, { items, next_cursor: next });
      }
      const match = /^api\/v1\/jobs\/(\d+)(?:\/(log|retry|cancel))?$/.exec(path);
      const found = match ? jobs.get(Number(match[1])) : undefined;
      if (!match || !found) return problem(404, "http.not_found", `There is no job ${match?.[1]}.`, "It may have been removed after 90 days.");
      const id = found.id;
      if (method === "GET" && !match[2]) return json(200, detail(found));
      if (method === "GET" && match[2] === "log") {
        const after = Number(query.get("after_id") ?? 0);
        const lines = (logs.get(id) ?? []).filter((l) => l.id > after);
        return json(200, { items: lines, next_cursor: null });
      }
      if (method === "POST" && match[2] === "retry") {
        if (found.status === "succeeded") return problem(409, "job.not_retryable", "The job succeeded.");
        if (found.status !== "failed" && found.status !== "cancelled") return json(200, detail(found));
        return json(200, detail(server.change(id, { status: "queued", attempts: 0, error: null, progress: null, finished_at: null })));
      }
      if (method === "POST" && match[2] === "cancel") {
        if (FINISHED.has(found.status) && found.status !== "cancelled") return problem(409, "job.not_cancellable", "The job has finished.");
        if (found.status === "queued") return json(200, detail(server.change(id, { status: "cancelled", finished_at: at(1000) })));
        if (found.status === "running") return json(200, detail(server.change(id, { status: "cancelling" })));
        return json(200, detail(found));
      }
      return problem(405, "http.method_not_allowed", "Method not allowed.");
    },
  };

  const answer = server.fetch;
  server.fetch = async (input, init) => {
    // A job route records its request before it first waits; other routes record none.
    const before = server.requests.length;
    const answered = answer(input, init);
    const request = server.requests.length > before ? server.requests.at(-1) : undefined;
    const response = await answered;
    if (server.holding === null || request === undefined || !server.holding.test(request)) return response;
    return new Promise<Response>((resolve) => server.held.push({ request, release: () => resolve(response) }));
  };
  return server;
}
