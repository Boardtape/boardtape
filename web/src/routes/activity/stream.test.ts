// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { beforeEach, expect, test } from "vitest";

import { backoff, JobStream, MAX_DELAY_MS, WATCH_EVERY_MS, type RefreshResult, type StreamState } from "./stream";
import { FakeStreamEnvironment, job } from "./test-support";

// The stream's own reconnection (ADR-0023 decision 21; ACT-5): never
// EventSource's, a fresh snapshot after every `ready`, backoff after a
// failure, nothing while the page is hidden, and a stop on 401 or 403.

const ADDRESS = "/boardtape/api/v1/events";

let env: FakeStreamEnvironment;
let states: StreamState["kind"][];
let jobs: unknown[];
let refreshes: number;
let answer: RefreshResult | (() => Promise<RefreshResult>);
let stream: JobStream;

async function flush() {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

beforeEach(() => {
  env = new FakeStreamEnvironment();
  states = [];
  jobs = [];
  refreshes = 0;
  answer = "ok";
  stream = new JobStream(
    {
      state: (state) => states.push(state.kind),
      job: (data) => jobs.push(data),
      refresh: async () => {
        refreshes++;
        return typeof answer === "function" ? answer() : answer;
      },
    },
    env,
    ADDRESS,
  );
});

test("it opens the stream under the prefix and fetches the snapshot after ready, not before", async () => {
  stream.start();
  expect(env.sources.map((s) => s.url)).toEqual([ADDRESS]);
  expect(stream.state.kind).toBe("connecting");
  expect(refreshes).toBe(0);
  env.latest.ready();
  await flush();
  expect(stream.state.kind).toBe("live");
  expect(refreshes).toBe(1);
  env.latest.job(job(1, { status: "running" }));
  expect(jobs).toEqual([job(1, { status: "running" })]);
});

test("a reconnect event opens the next stream at once, without saying the view is stale", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  const first = env.latest;
  first.reconnect("expired");
  expect(first.closed).toBe(true);
  expect(env.sources).toHaveLength(2);
  expect(states).not.toContain("stale");
  env.latest.ready();
  await flush();
  // A fresh snapshot for each stream: nothing was replayed.
  expect(refreshes).toBe(2);
  expect(stream.state.kind).toBe("live");
});

test("an error closes the stream at once, says the view may be stale, and reconnects after a backoff", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  const first = env.latest;
  first.fail();
  await flush();
  // Closed before EventSource can retry on its own.
  expect(first.closed).toBe(true);
  expect(stream.state).toEqual({ kind: "stale", since: env.time, retryAt: env.time + 1_000 });
  // The snapshot is fetched now: it keeps the view as fresh as it can be.
  expect(refreshes).toBe(2);
  expect(env.sources).toHaveLength(1);
  env.advance(999);
  expect(env.sources).toHaveLength(1);
  env.advance(1);
  expect(env.sources).toHaveLength(2);
  env.latest.ready();
  await flush();
  expect(stream.state.kind).toBe("live");
  expect(refreshes).toBe(3);
});

test("the backoff doubles with each failure in a row, up to 30 seconds, and starts again after a ready", async () => {
  stream.start();
  const delays: number[] = [];
  for (let i = 0; i < 7; i++) {
    env.latest.fail();
    await flush();
    delays.push(env.pending[0]);
    env.advance(env.pending[0]);
  }
  expect(delays).toEqual([1_000, 2_000, 4_000, 8_000, 16_000, 30_000, 30_000]);
  env.latest.ready();
  await flush();
  env.latest.fail();
  await flush();
  expect(env.pending).toEqual([1_000]);
  // Up to half of it is taken off at random, so open screens spread out.
  expect(backoff(1, 1)).toBe(500);
  expect(backoff(20, 0.5)).toBe(MAX_DELAY_MS * 0.75);
});

test("a stream that fails to open at all is retried the same way", async () => {
  env.refuseToOpen = true;
  stream.start();
  await flush();
  expect(stream.state.kind).toBe("stale");
  expect(env.pending).toEqual([1_000]);
  env.refuseToOpen = false;
  env.advance(1_000);
  expect(env.sources).toHaveLength(1);
});

test("a stream closed without an event is found and replaced", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  env.latest.closeSilently();
  env.advance(WATCH_EVERY_MS);
  await flush();
  expect(stream.state.kind).toBe("stale");
  env.advance(1_000);
  expect(env.sources).toHaveLength(2);
});

test("while the page is hidden nothing reconnects; becoming visible reconnects, and checks an open stream", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  env.setHidden(true);
  env.latest.fail();
  await flush();
  expect(stream.state).toMatchObject({ kind: "stale", retryAt: null });
  expect(env.pending).toEqual([]);
  env.advance(60_000);
  expect(env.sources).toHaveLength(1);
  env.setHidden(false);
  expect(env.sources).toHaveLength(2);
  env.latest.ready();
  await flush();

  // Hidden, the stream was closed without an event (Home Assistant's
  // window.stop()); the watch does not run while hidden, the return does.
  env.setHidden(true);
  env.latest.closeSilently();
  env.advance(WATCH_EVERY_MS * 3);
  expect(stream.state.kind).toBe("live");
  env.setHidden(false);
  await flush();
  expect(stream.state.kind).toBe("stale");
});

test("a snapshot refused with 401 or 403 stops every retry", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  answer = "denied";
  env.latest.fail();
  await flush();
  expect(stream.state.kind).toBe("ended");
  expect(env.openSources).toEqual([]);
  env.advance(10 * 60_000);
  env.setHidden(true);
  env.setHidden(false);
  expect(env.sources).toHaveLength(1);
});

test("a refused snapshot after a ready also ends it", async () => {
  answer = "denied";
  stream.start();
  env.latest.ready();
  await flush();
  expect(states).toEqual(["live", "ended"]);
  expect(env.openSources).toEqual([]);
});

test("a snapshot that fails after a ready counts as a failure of the stream", async () => {
  answer = "failed";
  stream.start();
  env.latest.ready();
  await flush();
  expect(stream.state.kind).toBe("stale");
  expect(env.latest.closed).toBe(true);
  expect(env.pending).toEqual([1_000]);
});

test("events from a stream that has been replaced are ignored", async () => {
  stream.start();
  env.latest.ready();
  await flush();
  const old = env.latest;
  old.reconnect();
  // A stray event the old stream had already queued.
  old.closed = false;
  old.job(job(9));
  expect(jobs).toEqual([]);
});

test("stop closes the stream and ends every timer", async () => {
  stream.start();
  env.latest.fail();
  await flush();
  stream.stop();
  expect(env.openSources).toEqual([]);
  env.advance(60_000);
  expect(env.sources).toHaveLength(1);
});

test("a failure while a snapshot is still being fetched is handled once", async () => {
  let release: (result: RefreshResult) => void = () => {};
  stream.start();
  env.latest.ready();
  await flush();
  answer = () => new Promise<RefreshResult>((resolve) => (release = resolve));
  env.latest.fail();
  env.latest.fail();
  await flush();
  release("ok");
  await flush();
  expect(env.pending).toEqual([1_000]);
});
