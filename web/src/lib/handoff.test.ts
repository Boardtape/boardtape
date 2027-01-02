// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeEach, expect, test } from "vitest";

import {
  checkExport,
  fromBase64Url,
  HANDOFF_KEY,
  HandoffError,
  inflate,
  MAX_BYTES,
  MAX_PAYLOAD_CHARS,
  parseExport,
  parseFragment,
  pendingHandoff,
  readHandoff,
  takeHandoff,
  takeHandoffOnLoad,
  type Refusal,
} from "./handoff";

// The bookmarklet's hand-off (ADR-0004, ING-6, ING-7): the fragment is taken
// out of the address at once, valid or not, and kept for the Add screen;
// the payload is inflated only up to 2 MiB however much it would expand to;
// the export is held to the parser's limits. All data is synthetic.

beforeEach(() => window.sessionStorage.clear());
afterEach(() => window.history.replaceState(null, "", "/"));

// As the bookmarklet encodes it (clients/bookmarklet/src/handoff.js): gzip, then base64url.
async function gzip(bytes: Uint8Array): Promise<Uint8Array> {
  const source = new ReadableStream<BufferSource>({
    start(controller) {
      controller.enqueue(bytes as Uint8Array<ArrayBuffer>);
      controller.close();
    },
  });
  const reader = source.pipeThrough(new CompressionStream("gzip")).getReader();
  const chunks: Uint8Array[] = [];
  for (let next = await reader.read(); !next.done; next = await reader.read()) chunks.push(next.value);
  const out = new Uint8Array(chunks.reduce((n, c) => n + c.byteLength, 0));
  let at = 0;
  for (const c of chunks) {
    out.set(c, at);
    at += c.byteLength;
  }
  return out;
}

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function encode(doc: unknown): Promise<string> {
  return base64Url(await gzip(new TextEncoder().encode(JSON.stringify(doc))));
}

const EXPORT = {
  schema: "boardtape.tracklist/1",
  media: [{ source: "fake", id: "SyntheticC3", url: "https://fake.invalid/item/SyntheticC3" }],
  set_title: "Synthetic Artist - Closing Set",
  dj: "Synthetic DJ",
  tracks: [
    { row: 0, number: "01", artist: "Synthetic One", title: "First Tune", timestamp: "0:00" },
    { row: 1, number: "w/", is_with: true, artist: "Synthetic Two", title: "Over It", timestamp: null },
    { row: 2, number: "02", artist: "Synthetic Three", title: "Second Tune", timestamp: "0:04" },
  ],
};

function refusal(run: () => unknown): Refusal | "none" {
  try {
    run();
    return "none";
  } catch (error) {
    if (error instanceof HandoffError) return error.reason;
    throw error;
  }
}

async function refusalOf(run: () => Promise<unknown>): Promise<Refusal | "none"> {
  try {
    await run();
    return "none";
  } catch (error) {
    if (error instanceof HandoffError) return error.reason;
    throw error;
  }
}

test.each([
  ["#tracklist=abc", { kind: "tracklist", payload: "abc", length: 3 }],
  ["#paste=popup-blocked", { kind: "paste", reason: "popup-blocked" }],
  ["#paste=tab-closed", { kind: "paste", reason: "tab-closed" }],
  ["#paste=no-compression", { kind: "paste", reason: "no-compression" }],
  ["#paste=too-long", { kind: "paste", reason: "too-long" }],
  ["#paste=error", { kind: "paste", reason: "error" }],
  ["#paste", { kind: "paste", reason: null }],
  ["#paste=something-else", { kind: "paste", reason: null }],
  ["#paste=%E0%A4%A", { kind: "paste", reason: null }],
  ["#somewhere", null],
  ["", null],
])("the fragment %s is read as %j", (hash, handoff) => {
  expect(parseFragment(hash)).toEqual(handoff);
});

test("a payload too long to be an export is not kept, only its length", () => {
  const long = "A".repeat(MAX_PAYLOAD_CHARS + 1);
  expect(parseFragment(`#tracklist=${long}`)).toEqual({ kind: "tracklist", payload: "", length: long.length });
});

test("the fragment is cleared from the address and from history as it is read, and kept for the screen once", () => {
  window.history.replaceState({ kept: true }, "", "/ingest#tracklist=SyntheticPayload");
  const entries = window.history.length;
  expect(takeHandoff()).toEqual({ kind: "tracklist", payload: "SyntheticPayload", length: 16 });
  // Replaced, not pushed: the entry with the export in it is gone.
  expect(window.location.hash).toBe("");
  expect(window.location.pathname).toBe("/ingest");
  expect(window.history.length).toBe(entries);
  expect(window.history.state).toEqual({ kept: true });
  expect(JSON.parse(window.sessionStorage.getItem(HANDOFF_KEY) ?? "null")).toEqual({
    kind: "tracklist",
    payload: "SyntheticPayload",
    length: 16,
  });
  expect(pendingHandoff()).toEqual({ kind: "tracklist", payload: "SyntheticPayload", length: 16 });
  expect(window.sessionStorage.getItem(HANDOFF_KEY)).toBeNull();
  expect(pendingHandoff()).toBeNull();
});

test("a fragment that is not a hand-off is cleared too, and nothing is kept", () => {
  window.history.replaceState(null, "", "/ingest#tracklist");
  expect(takeHandoff()).toBeNull();
  expect(window.location.hash).toBe("");
  expect(pendingHandoff()).toBeNull();
});

test("a #paste= reason is cleared and kept the same way", () => {
  window.history.replaceState(null, "", "/ingest#paste=popup-blocked");
  takeHandoff();
  expect(window.location.hash).toBe("");
  expect(pendingHandoff()).toEqual({ kind: "paste", reason: "popup-blocked" });
});

test("the Add screen's own address takes one too", () => {
  window.history.replaceState(null, "", "/add#paste=error");
  expect(takeHandoff()).toEqual({ kind: "paste", reason: "error" });
  expect(window.location.hash).toBe("");
  expect(pendingHandoff()).not.toBeNull();
});

test("no other screen's address takes a fragment", () => {
  window.history.replaceState(null, "", "/archive#tracklist=SyntheticPayload");
  expect(takeHandoff()).toBeNull();
  expect(window.location.hash).toBe("#tracklist=SyntheticPayload");
  expect(pendingHandoff()).toBeNull();
});

test("a bookmarklet made with a path is read at its own address, and one with no export there says nothing outside Home Assistant", () => {
  window.history.replaceState(null, "", "/ingest/bookmarklet#tracklist=SyntheticPayload");
  expect(takeHandoffOnLoad()).toEqual({ kind: "tracklist", payload: "SyntheticPayload", length: 16 });
  expect(window.location.hash).toBe("");
  expect(pendingHandoff()).not.toBeNull();
  expect(takeHandoffOnLoad()).toBeNull();
  expect(pendingHandoff()).toBeNull();
});

test("storage that refuses the hand-off keeps it in memory for the screen", () => {
  window.history.replaceState(null, "", "/ingest#paste=error");
  const refusing = {
    getItem: () => null,
    setItem: () => {
      throw new DOMException("Full", "QuotaExceededError");
    },
    removeItem: () => undefined,
  };
  takeHandoff(window, refusing);
  expect(window.location.hash).toBe("");
  expect(pendingHandoff(refusing)).toEqual({ kind: "paste", reason: "error" });
});

test("an export the bookmarklet encoded is read back, byte for byte", async () => {
  const payload = await encode(EXPORT);
  const bytes = await readHandoff({ payload, length: payload.length });
  expect(JSON.parse(new TextDecoder().decode(bytes))).toEqual(EXPORT);
});

test("inflation stops at the limit, however far the payload would expand", async () => {
  // 64 MiB of zeros gzip to about 64 KiB: a fragment the size of an ordinary
  // export that would fill memory if inflated.
  const bomb = await gzip(new Uint8Array(64 * 1024 * 1024));
  expect(bomb.byteLength).toBeLessThan(MAX_BYTES / 8);
  let read = 0;
  const RealStream = globalThis.DecompressionStream;
  class Counting extends RealStream {
    constructor(format: CompressionFormat) {
      super(format);
      const reader = this.readable;
      const counter = new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, controller) {
          read += chunk.byteLength;
          controller.enqueue(chunk);
        },
      });
      Object.defineProperty(this, "readable", { value: reader.pipeThrough(counter) });
    }
  }
  globalThis.DecompressionStream = Counting;
  try {
    expect(await refusalOf(() => inflate(bomb))).toBe("too_large");
  } finally {
    globalThis.DecompressionStream = RealStream;
  }
  // It read a little past the limit, and stopped: never the 64 MiB.
  expect(read).toBeGreaterThan(MAX_BYTES);
  expect(read).toBeLessThan(MAX_BYTES * 2);
});

test("a payload at the limit is read, and one byte past it is refused", async () => {
  const at = await gzip(new Uint8Array(1024));
  expect((await inflate(at, 1024)).byteLength).toBe(1024);
  expect(await refusalOf(() => inflate(at, 1023))).toBe("too_large");
});

test("a payload too long for an export is refused before anything is decoded", async () => {
  expect(await refusalOf(() => readHandoff({ payload: "", length: MAX_PAYLOAD_CHARS + 1 }))).toBe("too_large");
});

test.each([
  ["not base64url", "not+base64/url="],
  ["cut to an impossible length", "AAAAA"],
])("a payload %s is damaged", async (_, payload) => {
  expect(refusal(() => fromBase64Url(payload))).toBe("damaged");
});

test("a payload that is not gzip, or gzip cut short, is damaged", async () => {
  expect(await refusalOf(() => inflate(new TextEncoder().encode("plainly not gzip")))).toBe("damaged");
  const whole = await gzip(new TextEncoder().encode(JSON.stringify(EXPORT)));
  expect(await refusalOf(() => inflate(whole.subarray(0, whole.byteLength - 12)))).toBe("damaged");
});

test("bytes that are not UTF-8 or not complete JSON are damaged", () => {
  expect(refusal(() => parseExport(new Uint8Array([0xff, 0xfe, 0x00])))).toBe("damaged");
  expect(refusal(() => parseExport(new TextEncoder().encode('{"schema": "boardtape.tracklist/1", "tra')))).toBe("damaged");
});

function rows(n: number, row: (i: number) => Record<string, unknown> = (i) => ({ number: String(i + 1), title: `Tune ${i}` })) {
  return Array.from({ length: n }, (_, i) => row(i));
}

test.each<[string, unknown, Refusal | "none"]>([
  ["a sound export", EXPORT, "none"],
  ["the prototype's schema", { schema: "superset.tracklist/1", youtube_id: "BTsynth0007", tracks: rows(2) }, "none"],
  ["no media: it names no recording", { schema: "boardtape.tracklist/1", media: [], tracks: rows(1) }, "none"],
  ["a list, not an export", [EXPORT], "not_an_export"],
  ["another schema", { schema: "something.else/1", tracks: rows(1) }, "not_an_export"],
  ["no schema", { tracks: rows(1) }, "not_an_export"],
  ["1,000 rows", { schema: "boardtape.tracklist/1", tracks: rows(1000) }, "none"],
  ["1,001 rows", { schema: "boardtape.tracklist/1", tracks: rows(1001) }, "too_many_rows"],
  ["a title of 1,000 characters", { schema: "boardtape.tracklist/1", tracks: [{ title: "x".repeat(1000) }] }, "none"],
  ["a title of 1,001 characters", { schema: "boardtape.tracklist/1", tracks: [{ title: "x".repeat(1001) }] }, "field_too_long"],
  // Characters, as the server counts them: 1,000 that are each two UTF-16 units.
  ["1,000 characters outside the BMP", { schema: "boardtape.tracklist/1", tracks: [{ artist: "\u{1F3B5}".repeat(1000) }] }, "none"],
  ["a set title of 1,001 characters", { schema: "boardtape.tracklist/1", set_title: "y".repeat(1001), tracks: rows(1) }, "field_too_long"],
  [
    "a media id of 1,001 characters",
    { schema: "boardtape.tracklist/1", media: [{ source: "fake", id: "z".repeat(1001) }], tracks: rows(1) },
    "field_too_long",
  ],
  [
    "32 w/ rows under one head",
    { schema: "boardtape.tracklist/1", tracks: [{ title: "Head" }, ...rows(32, () => ({ number: "w/", title: "With" }))] },
    "none",
  ],
  [
    "33 w/ rows under one head",
    { schema: "boardtape.tracklist/1", tracks: [{ title: "Head" }, ...rows(33, () => ({ is_with: true, title: "With" }))] },
    "too_many_rows",
  ],
  [
    "32 w/ rows under each of two heads",
    {
      schema: "boardtape.tracklist/1",
      tracks: [{ title: "A" }, ...rows(32, () => ({ number: "w/" })), { title: "B" }, ...rows(32, () => ({ number: "w/" }))],
    },
    "none",
  ],
  ["no rows", { schema: "boardtape.tracklist/1", tracks: [] }, "invalid"],
  ["a row that is not an object", { schema: "boardtape.tracklist/1", tracks: ["Tune"] }, "invalid"],
  ["is_with as a string", { schema: "boardtape.tracklist/1", tracks: [{ title: "A" }, { is_with: "false" }] }, "invalid"],
  ["a title that is not text", { schema: "boardtape.tracklist/1", tracks: [{ title: { html: "<b>x</b>" } }] }, "invalid"],
  ["17 media entries", { schema: "boardtape.tracklist/1", media: rows(17, () => ({ source: "fake", id: "x" })), tracks: rows(1) }, "invalid"],
])("the export's limits: %s", (_, doc, expected) => {
  expect(refusal(() => checkExport(doc))).toBe(expected);
});

test("a hand-off over a limit is refused for it, after bounded inflation", async () => {
  const payload = await encode({ schema: "boardtape.tracklist/1", tracks: rows(1001) });
  expect(await refusalOf(() => readHandoff({ payload, length: payload.length }))).toBe("too_many_rows");
});
