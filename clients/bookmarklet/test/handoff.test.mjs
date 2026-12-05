// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import test from "node:test";
import { gunzipSync } from "node:zlib";

import { SELECTORS } from "../src/extract.js";
import {
  MAX_URL_CHARS,
  bytesToBase64Url,
  copyText,
  deliver,
  download,
  encodePayload,
  ingestUrl,
  preopen,
} from "../src/handoff.js";
import { run } from "../src/main.js";
import { LOCATION, el, fakeEnv, row, tracklistPage } from "./fake-dom.mjs";

function decode(payload) {
  const b64 = payload.replace(/-/g, "+").replace(/_/g, "/");
  return gunzipSync(Buffer.from(b64, "base64")).toString("utf8");
}

test("payload is gzip + base64url without padding", async () => {
  const json = JSON.stringify({ hello: "wörld 東京", n: [1, 2, 3] });
  const payload = await encodePayload(json);
  assert.match(payload, /^[A-Za-z0-9_-]+$/);
  assert.equal(decode(payload), json);
});

test("ingestUrl normalises the base", () => {
  assert.equal(ingestUrl("https://bt.example/", "abc"), "https://bt.example/ingest#tracklist=abc");
  assert.equal(ingestUrl("https://bt.example", null), "https://bt.example/ingest#paste");
  assert.equal(ingestUrl("https://bt.example", null, "too-long"), "https://bt.example/ingest#paste=too-long");
});

test("preopen opens about:blank and tolerates blockers", () => {
  const { env } = fakeEnv();
  assert.ok(preopen(env.window));
  assert.equal(preopen(fakeEnv({ blockPopup: true }).env.window), null);
  assert.equal(preopen({ open() { throw new Error("nope"); } }), null);
});

test("run opens the tab synchronously, before any await", async () => {
  const { env, tab, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const pending = run(env, "https://bt.example");
  // No microtask has run yet: the window must already be open.
  assert.deepEqual(events, ["open:about:blank:_blank"]);
  const result = await pending;
  assert.equal(result.method, "open");
  assert.ok(tab.location.href.startsWith("https://bt.example/ingest#tracklist="));
  const doc = JSON.parse(decode(tab.location.href.split("#tracklist=")[1]));
  assert.equal(doc.youtube_id, "SyntheticB2");
  assert.equal(doc.tracks.length, 4);
});

test("blocked popup falls back to clipboard + download and explains", async () => {
  const { env, events } = fakeEnv({ blockPopup: true });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason, result.copied], ["fallback", "popup-blocked", true]);
  assert.ok(events.some((e) => e.startsWith("clipboard:")));
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.ok(events.some((e) => e.includes("blocked the new tab") && e.includes("SyntheticB2.json")));
});

test("oversized payload falls back and points the tab at paste", async () => {
  const { env, tab } = fakeEnv();
  const noise = Array.from({ length: 5000 }, (_, i) => `${i}-${Math.random().toString(36)}`).join("");
  const result = await deliver(env, tab, { youtube_id: "SyntheticB2", tracks: [], noise }, "https://bt.example");
  assert.ok(noise.length > MAX_URL_CHARS);
  assert.deepEqual([result.method, result.reason], ["fallback", "too-long"]);
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=too-long");
});

const DOC = { youtube_id: "SyntheticB2", tracks: [] };

test("missing CompressionStream falls back with no-compression", async (t) => {
  const { env, tab, events } = fakeEnv();
  const saved = globalThis.CompressionStream;
  t.after(() => { globalThis.CompressionStream = saved; });
  delete globalThis.CompressionStream;
  const result = await deliver(env, tab, DOC, "https://bt.example");
  assert.deepEqual([result.method, result.reason, result.copied], ["fallback", "no-compression", true]);
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=no-compression");
});

test("a tab closed before deliver starts is reported as tab-closed, not as success", async () => {
  const { env, tab, events } = fakeEnv();
  tab.closed = true;
  const result = await deliver(env, tab, DOC, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "tab-closed"]);
  assert.equal(tab.location.href, "about:blank");
  assert.ok(events.includes("click:SyntheticB2.json"));
});

test("a tab closed while the export is compressing is reported as tab-closed", async () => {
  const { env, tab, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const pending = run(env, "https://bt.example");
  // run() has pre-opened the tab and deliver() has passed its synchronous
  // usable() check; it is now awaiting compression. The user closes the tab.
  assert.deepEqual(events, ["open:about:blank:_blank"]);
  tab.closed = true;
  const result = await pending;
  assert.deepEqual([result.method, result.reason], ["fallback", "tab-closed"]);
  assert.equal(tab.location.href, "about:blank");
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.ok(events.some((e) => e.startsWith("alert:") && e.includes("new tab was closed")));
  assert.ok(!events.some((e) => e.includes("blocked")));
});

test("a tab that refuses navigation falls back as tab-closed", async () => {
  const { env, events } = fakeEnv();
  const tab = { closed: false, get location() { throw new Error("gone"); } };
  const result = await deliver(env, tab, DOC, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "tab-closed"]);
  assert.ok(events.includes("click:SyntheticB2.json"));
});

test("popup-blocked is only for window.open returning nothing", async () => {
  const { env } = fakeEnv();
  assert.equal((await deliver(env, null, DOC, "https://bt.example")).reason, "popup-blocked");
});

test("clipboard denied uses the textarea route", async () => {
  const ok = fakeEnv({ clipboard: false, execCommand: true });
  assert.equal(await copyText(ok.env, "x"), true);
  assert.ok(ok.events.includes("execCommand:copy"));
  const denied = fakeEnv({ clipboard: false, execCommand: false });
  assert.equal(await copyText(denied.env, "x"), false);
});

test("run never fails silently when the hand-off throws", async () => {
  const { env, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  env.navigator = { get clipboard() { throw new Error("boom"); } };
  env.window.open = () => { throw new Error("blocked"); }; // forces the fallback path
  const realCreate = env.document.createElement;
  let calls = 0;
  env.document.createElement = (tag) => {
    if (++calls === 2) throw new Error("download broke"); // textarea ok, first download throws
    return realCreate(tag);
  };
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "error");
  assert.ok(events.some((e) => e.startsWith("alert:") && e.includes("hand-off failed") && e.includes("https://bt.example/ingest")));
});

/** A run() whose deliver() rejects: no compression, so it falls back, and the download throws. */
function brokenHandoff(t, overrides = {}) {
  const saved = globalThis.CompressionStream;
  t.after(() => { globalThis.CompressionStream = saved; });
  delete globalThis.CompressionStream;
  const { env, tab, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  env.navigator = { clipboard: { writeText: async () => { throw new Error("denied"); } } };
  const realCreate = env.document.createElement;
  let anchors = 0;
  env.document.createElement = (tag) => {
    if (tag === "a" && ++anchors === 1) throw new Error("download broke"); // only deliver()'s download
    return realCreate(tag);
  };
  Object.assign(env.window, overrides);
  return { env, tab, events };
}

test("when the hand-off throws, the pre-opened tab shows the error instead of staying blank", async (t) => {
  const { env, tab, events } = brokenHandoff(t);
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "error");
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=error");
  assert.ok(!events.includes("tab.close"));
  assert.ok(events.includes("click:SyntheticB2.json")); // the catch's download
  assert.ok(events.some((e) => e.startsWith("alert:") && e.includes("hand-off failed")));
});

test("when the hand-off throws and the tab refuses navigation, the tab is closed", async (t) => {
  const events = [];
  const tab = {
    closed: false,
    get location() { throw new Error("gone"); },
    close() { events.push("tab.close"); this.closed = true; },
  };
  const broken = brokenHandoff(t, { open: () => tab });
  const result = await run(broken.env, "https://bt.example");
  assert.equal(result.method, "error");
  assert.deepEqual(events, ["tab.close"]);
  assert.ok(broken.events.includes("click:SyntheticB2.json"));
  assert.ok(broken.events.some((e) => e.startsWith("alert:") && e.includes("hand-off failed")));
});

test("several ids prompt, re-prompt on a bad answer, and accept a URL", async () => {
  const { env, tab, events } = fakeEnv({ answers: ["nope", "https://youtu.be/SyntheticC3"] });
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "open");
  const prompts = events.filter((e) => e.startsWith("prompt:"));
  assert.equal(prompts.length, 2);
  assert.match(prompts[0], /Several YouTube videos found: SyntheticB2, SyntheticC3/);
  assert.match(prompts[1], /'nope' is not a valid YouTube ID/);
  assert.equal(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).youtube_id, "SyntheticC3");
});

test("cancelling the prompt opens nothing", async () => {
  const { env, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  assert.equal(await run(env, "https://bt.example"), null);
  assert.ok(!events.some((e) => e.startsWith("open:")));
});

test("wrong page alerts and opens nothing", async () => {
  const { env, events } = fakeEnv();
  env.location = { hostname: "example.invalid", pathname: "/" };
  assert.equal(await run(env, "https://bt.example"), null);
  assert.equal(events.length, 1);
  assert.match(events[0], /open a 1001tracklists.com tracklist page/);
});

/** Deterministic, poorly compressible text: gzip can't shrink it much. */
function noise(length, seed = 1) {
  let x = seed;
  let out = "";
  while (out.length < length) {
    x = (Math.imul(x, 1103515245) + 12345) >>> 0;
    out += (x >>> 8).toString(36);
  }
  return out.slice(0, length);
}

test("bytesToBase64Url chunks large inputs instead of overflowing the call stack", () => {
  // An unchunked String.fromCharCode(...bytes) throws RangeError at this size.
  const bytes = new Uint8Array((1 << 20) + 7);
  for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 31 + (i >> 9)) & 0xff;
  assert.equal(bytesToBase64Url(bytes), Buffer.from(bytes).toString("base64url"));
});

test("download revokes its object URL and removes the link afterwards", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const created = t.mock.method(URL, "createObjectURL", () => "blob:synthetic-1");
  const revoked = t.mock.method(URL, "revokeObjectURL", () => {});
  const { env, events } = fakeEnv();
  const realCreate = env.document.createElement;
  env.document.createElement = (tag) => {
    const node = realCreate(tag);
    node.remove = () => events.push(`remove:${tag}`);
    return node;
  };
  download(env, "{}\n", "SyntheticB2.json");
  assert.equal(created.mock.callCount(), 1);
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.equal(revoked.mock.callCount(), 0); // not before the click has had time to start
  t.mock.timers.tick(1000);
  assert.deepEqual(revoked.mock.calls.map((c) => c.arguments), [["blob:synthetic-1"]]);
  assert.ok(events.includes("remove:a"));
});

/** A base URL padded so ingestUrl(base, payload) is exactly `length` characters. */
function baseForLength(payload, length) {
  const stem = "https://bt.example/p";
  const pad = length - ingestUrl(stem, payload).length;
  assert.ok(pad > 0, "payload too long for this boundary test");
  return stem + "x".repeat(pad);
}

test("a link of exactly 32000 characters opens; one more falls back as too-long", async () => {
  assert.equal(MAX_URL_CHARS, 32000);
  const doc = { youtube_id: "SyntheticB2", tracks: [], noise: noise(20000) };
  const payload = await encodePayload(JSON.stringify(doc));

  const atLimit = fakeEnv();
  const base = baseForLength(payload, 32000);
  const ok = await deliver(atLimit.env, atLimit.tab, doc, base);
  assert.equal(ok.method, "open");
  assert.equal(ok.url.length, 32000);
  assert.equal(atLimit.tab.location.href, ok.url);

  const over = fakeEnv();
  const tooLong = await deliver(over.env, over.tab, doc, base + "x");
  assert.deepEqual([tooLong.method, tooLong.reason], ["fallback", "too-long"]);
  assert.equal(over.tab.location.href, base + "x/ingest#paste=too-long");
});

test("run explains a too-long export in its alert", async () => {
  const { env, tab, events } = fakeEnv();
  const rows = Array.from({ length: 400 }, (_, i) =>
    row(SELECTORS, { number: String(i + 1), name: `Synthetic Artist ${i} - ${noise(90, i + 1)}`, cue: `${i}:00` }),
  );
  const page = el({
    children: {
      [SELECTORS.row]: rows,
      [SELECTORS.setTitle]: el({ attrs: { content: "DJ Placeholder @ Synthetic Hall" } }),
      [SELECTORS.ldJson]: el({ text: JSON.stringify({ embedUrl: "https://www.youtube.com/embed/SyntheticB2" }) }),
    },
  });
  env.document = Object.assign(page, { body: env.document.body, createElement: env.document.createElement });
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "too-long"]);
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=too-long");
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /exported 400 rows \(0 w\/, 0 without timestamp\), but the export is too large for a link\./);
  assert.match(alerts[0], /on your clipboard, and it was downloaded as SyntheticB2\.json/);
});
