// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The live stream of job changes (GET /api/v1/events), with the UI's own
// reconnection, never EventSource's (ADR-0023 decision 21; ACT-4, ACT-5, HA-8).
//
// The server sends `ready`, then `job` events, and ends every stream within 4
// minutes with `reconnect` (work package 3.3). Nothing is replayed, so after
// each `ready` the screen fetches a fresh snapshot (`refresh`).
//
// - On `reconnect`, the stream is opened again at once: the server meant to end
//   it, and the view is not out of date yet.
// - On an error, or a stream found closed (`readyState` 2, as after Home
//   Assistant's `window.stop()`, which fires no event), the view is stale: the
//   EventSource is closed before it can retry on its own, the snapshot is
//   fetched (which also says whether the session has ended), and the stream is
//   opened again after a backoff that doubles up to 30 seconds.
// - While the page is hidden nothing reconnects; on becoming visible it does,
//   and a stream that looks open is checked.
// - A snapshot refused with 401 or 403 stops it all: the session has ended.

import { url } from "../../lib/prefix";

// EventSource's readyState for a stream that is closed for good.
export const CLOSED = 2;

// The parts of an EventSource this uses, so that tests can give a fake one.
export interface EventSourceLike {
  readonly readyState: number;
  addEventListener(type: string, listener: (event: MessageEvent) => void): void;
  close(): void;
  onerror: ((event: Event) => void) | null;
}

// What the stream depends on outside itself: opening an EventSource, time, and
// the page's visibility. The browser's by default; tests give their own.
export interface StreamEnvironment {
  open(url: string): EventSourceLike;
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
  setInterval(callback: () => void, ms: number): unknown;
  clearInterval(handle: unknown): void;
  random(): number;
  now(): number;
  document: Pick<Document, "hidden" | "addEventListener" | "removeEventListener">;
}

export function browserEnvironment(): StreamEnvironment {
  return {
    open: (address) => {
      if (typeof EventSource === "undefined") throw new Error("this browser has no EventSource");
      return new EventSource(address);
    },
    setTimeout: (callback, ms) => window.setTimeout(callback, ms),
    clearTimeout: (handle) => window.clearTimeout(handle as number),
    setInterval: (callback, ms) => window.setInterval(callback, ms),
    clearInterval: (handle) => window.clearInterval(handle as number),
    random: () => Math.random(),
    now: () => Date.now(),
    document,
  };
}

// How long to wait before the next attempt, after `failures` in a row: 1 s,
// doubling up to 30 s, less up to half at random, so that many open screens do
// not all reconnect at the same moment after a restart.
export const FIRST_DELAY_MS = 1_000;
export const MAX_DELAY_MS = 30_000;

export function backoff(failures: number, random: number): number {
  const full = Math.min(MAX_DELAY_MS, FIRST_DELAY_MS * 2 ** Math.max(0, failures - 1));
  return Math.round(full * (1 - random / 2));
}

// How often a stream that looks open is checked for having been closed without
// an event.
export const WATCH_EVERY_MS = 5_000;

export type StreamState =
  // Opening the first stream.
  | { kind: "connecting" }
  // Open: changes arrive as they happen.
  | { kind: "live" }
  // The stream dropped: the view may be out of date. `since` is when it dropped
  // (the environment's now()); `retryAt`, when the next attempt is due, if one
  // is scheduled (none while the page is hidden).
  | { kind: "stale"; since: number; retryAt: number | null }
  // The session has ended (401 or 403): nothing reconnects.
  | { kind: "ended" };

export type RefreshResult = "ok" | "denied" | "failed";

export interface StreamHandlers {
  state(state: StreamState): void;
  job(data: unknown): void;
  // Fetch a fresh snapshot: after each `ready`, and after each failure.
  refresh(): Promise<RefreshResult>;
}

export class JobStream {
  private source: EventSourceLike | null = null;
  private failures = 0;
  private timer: unknown = null;
  private watcher: unknown = null;
  private current: StreamState = { kind: "connecting" };
  private stopped = false;
  // Bumped whenever a stream is opened or given up, so that events and answers
  // from an earlier one are ignored.
  private generation = 0;
  private handlingFailure = false;

  constructor(
    private readonly handlers: StreamHandlers,
    private readonly env: StreamEnvironment = browserEnvironment(),
    private readonly address: string = url("/api/v1/events"),
  ) {}

  get state(): StreamState {
    return this.current;
  }

  start() {
    this.env.document.addEventListener("visibilitychange", this.onVisibility);
    this.watcher = this.env.setInterval(this.watch, WATCH_EVERY_MS);
    this.connect();
  }

  stop() {
    this.stopped = true;
    this.generation++;
    this.env.document.removeEventListener("visibilitychange", this.onVisibility);
    if (this.watcher !== null) this.env.clearInterval(this.watcher);
    this.watcher = null;
    this.clearTimer();
    this.closeSource();
  }

  private setState(state: StreamState) {
    this.current = state;
    this.handlers.state(state);
  }

  private clearTimer() {
    if (this.timer !== null) this.env.clearTimeout(this.timer);
    this.timer = null;
  }

  private closeSource() {
    if (!this.source) return;
    this.source.onerror = null;
    this.source.close();
    this.source = null;
  }

  private connect() {
    if (this.stopped || this.current.kind === "ended") return;
    this.clearTimer();
    this.closeSource();
    if (this.env.document.hidden) {
      // Wait until the page is visible again (onVisibility).
      if (this.current.kind === "stale") this.setState({ ...this.current, retryAt: null });
      return;
    }
    const generation = ++this.generation;
    let source: EventSourceLike;
    try {
      source = this.env.open(this.address);
    } catch {
      void this.fail(generation);
      return;
    }
    this.source = source;
    const mine = (handler: (event: MessageEvent) => void) => (event: MessageEvent) => {
      if (generation === this.generation) handler(event);
    };
    source.addEventListener(
      "ready",
      mine(() => void this.onReady(generation)),
    );
    source.addEventListener(
      "job",
      mine((event) => {
        const data = parse(event.data);
        if (data !== undefined) this.handlers.job(data);
      }),
    );
    source.addEventListener(
      "reconnect",
      mine(() => {
        // The server ended it on purpose: open the next one now.
        this.connect();
      }),
    );
    source.onerror = () => {
      if (generation === this.generation) void this.fail(generation);
    };
  }

  private async onReady(generation: number) {
    this.failures = 0;
    this.setState({ kind: "live" });
    const result = await this.handlers.refresh();
    if (generation !== this.generation || this.stopped) return;
    if (result === "denied") this.end();
    else if (result === "failed") void this.fail(generation);
  }

  // The stream dropped, or failed to open, or its snapshot failed.
  private async fail(generation: number) {
    if (this.stopped || this.handlingFailure || generation !== this.generation) return;
    this.handlingFailure = true;
    try {
      this.closeSource();
      // No event from the stream that failed counts from here on.
      const mine = ++this.generation;
      this.failures++;
      const since = this.current.kind === "stale" ? this.current.since : this.env.now();
      this.setState({ kind: "stale", since, retryAt: null });
      // The snapshot keeps the view as fresh as it can be, and says whether the
      // session has ended, which an EventSource never tells.
      const result = await this.handlers.refresh();
      if (this.stopped || mine !== this.generation) return;
      if (result === "denied") {
        this.end();
        return;
      }
      if (this.env.document.hidden) return; // onVisibility reconnects
      const delay = backoff(this.failures, this.env.random());
      this.setState({ kind: "stale", since, retryAt: this.env.now() + delay });
      this.timer = this.env.setTimeout(() => {
        this.timer = null;
        this.connect();
      }, delay);
    } finally {
      this.handlingFailure = false;
    }
  }

  private end() {
    this.generation++;
    this.clearTimer();
    this.closeSource();
    this.setState({ kind: "ended" });
  }

  private readonly onVisibility = () => {
    if (this.stopped || this.env.document.hidden || this.current.kind === "ended") return;
    if (this.source === null) {
      // Hidden while it was down: try now.
      if (this.timer === null && !this.handlingFailure) this.connect();
      return;
    }
    this.watch();
  };

  // A stream that looks open but has been closed without an event.
  private readonly watch = () => {
    if (this.stopped || this.env.document.hidden) return;
    if (this.source !== null && this.source.readyState === CLOSED) void this.fail(this.generation);
  };
}

function parse(data: unknown): unknown {
  if (typeof data !== "string") return undefined;
  try {
    return JSON.parse(data) as unknown;
  } catch {
    return undefined;
  }
}
