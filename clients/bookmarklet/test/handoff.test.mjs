// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import test from "node:test";
import { gunzipSync } from "node:zlib";

import { SELECTORS } from "../src/extract.js";
import {
  COPY_TIMEOUT_MS,
  MAX_URL_CHARS,
  bytesToBase64Url,
  copyText,
  deliver,
  download,
  encodePayload,
  ingestUrl,
  preopen,
} from "../src/handoff.js";
import { SUPPRESSED_PROMPT_MS, run } from "../src/main.js";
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

test("through a panel's path, ingestUrl opens the screen's bookmarklet address", () => {
  const panel = "https://ha.example/app/boardtape";
  assert.equal(ingestUrl(panel, "abc"), `${panel}/ingest/bookmarklet#tracklist=abc`);
  assert.equal(ingestUrl(panel, null, "too-long"), `${panel}/ingest/bookmarklet#paste=too-long`);
});

test("through a panel, the alert names the screen a person can open", async () => {
  const { env, events } = fakeEnv({ blockPopup: true });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  await run(env, "https://ha.example/boardtape");
  assert.match(events.find((e) => e.startsWith("alert:")), /on the Ingest screen at https:\/\/ha\.example\/boardtape\/ingest\.$/);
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
  assert.deepEqual(doc.media, [{ source: "youtube", id: "SyntheticB2", url: "https://www.youtube.com/watch?v=SyntheticB2" }]);
  assert.equal(doc.tracks.length, 4);
  assert.ok(!events.includes("tab.close"), "the Ingest tab must stay open");
});

test("blocked popup falls back to download + clipboard and explains", async () => {
  const { env, events } = fakeEnv({ blockPopup: true });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason, result.copied], ["fallback", "popup-blocked", true]);
  assert.ok(events.some((e) => e.startsWith("clipboard:")));
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.ok(events.some((e) => e.includes("blocked the new tab") && e.includes("SyntheticB2.json")));
});

test("when no copy works, the alert still says the file was downloaded", async () => {
  const { env, events } = fakeEnv({ blockPopup: true, clipboard: false, execCommand: false });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason, result.copied], ["fallback", "popup-blocked", false]);
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /\.\nIt was downloaded as SyntheticB2\.json\. Drop the file on the Ingest screen at https:\/\/bt\.example\/ingest\.$/);
  assert.doesNotMatch(alerts[0], /clipboard|[Pp]aste/);
});

test("oversized payload falls back, downloads and points the tab at paste", async () => {
  const { env, tab, events } = fakeEnv();
  const padding = noise(MAX_URL_CHARS + 60_000);
  const result = await deliver(env, tab, { media: [{ source: "youtube", id: "SyntheticB2" }], tracks: [], padding }, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "too-long"]);
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=too-long");
  assert.ok(!events.includes("tab.close"), "a tab showing #paste must stay open");
});

test("a clipboard copy that never settles holds back neither the download nor the tab", async (t) => {
  const saved = globalThis.CompressionStream;
  t.after(() => { globalThis.CompressionStream = saved; });
  delete globalThis.CompressionStream;
  const { env, tab, events } = fakeEnv();
  env.navigator = { clipboard: { writeText: () => new Promise(() => {}) } }; // a prompt left open
  env.copyTimeoutMs = 20;
  const pending = deliver(env, tab, DOC, "https://bt.example");
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(events.includes("click:SyntheticB2.json"), "the download starts before the copy is answered");
  const stuck = new Promise((_, reject) => setTimeout(() => reject(new Error("deliver() waited on the clipboard")), 1000).unref());
  const result = await Promise.race([pending, stuck]);
  assert.deepEqual([result.method, result.downloaded, result.copied], ["fallback", true, false]);
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=no-compression");
});

test("COPY_TIMEOUT_MS leaves time to answer a permission prompt", () => {
  assert.ok(COPY_TIMEOUT_MS >= 2000 && COPY_TIMEOUT_MS <= 5000);
});

test("a failed download still copies, and the alert says only the clipboard has it", async () => {
  const { env, events } = fakeEnv({ blockPopup: true });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const realCreate = env.document.createElement;
  env.document.createElement = (tag) => {
    if (tag === "a") throw new Error("download broke");
    return realCreate(tag);
  };
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.downloaded, result.copied], ["fallback", false, true]);
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /could not be downloaded, but it is on your clipboard\. Paste it on the Ingest screen at https:\/\/bt\.example\/ingest\.$/);
  assert.doesNotMatch(alerts[0], /\.json/);
});

test("when nothing can be saved, the alert doesn't claim a download", async () => {
  const { env, events } = fakeEnv({ blockPopup: true, clipboard: false, execCommand: false });
  env.document = Object.assign(tracklistPage(SELECTORS), { body: env.document.body, createElement: env.document.createElement });
  const realCreate = env.document.createElement;
  env.document.createElement = (tag) => {
    if (tag === "a") throw new Error("download broke");
    return realCreate(tag);
  };
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "error");
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /hand-off failed \(download broke\)\. The export could not be saved either/);
  assert.doesNotMatch(alerts[0], /was downloaded/);
});

test("a tab that refuses navigation is closed, not left blank", async () => {
  const { env, events } = fakeEnv();
  const tab = {
    closed: false,
    location: { set href(_) { throw new Error("SecurityError"); } },
    close() { events.push("tab.close"); this.closed = true; },
  };
  const result = await deliver(env, tab, { media: [{ source: "youtube", id: "SyntheticB2" }], tracks: [] }, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "tab-closed"]);
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.ok(events.includes("tab.close"));
});

const DOC = { media: [{ source: "youtube", id: "SyntheticB2" }], tracks: [] };

test("missing CompressionStream falls back with no-compression", async (t) => {
  const { env, tab, events } = fakeEnv();
  const saved = globalThis.CompressionStream;
  t.after(() => { globalThis.CompressionStream = saved; });
  delete globalThis.CompressionStream;
  const result = await deliver(env, tab, DOC, "https://bt.example");
  assert.deepEqual([result.method, result.reason, result.copied], ["fallback", "no-compression", true]);
  assert.ok(events.includes("click:SyntheticB2.json"));
  assert.equal(tab.location.href, "https://bt.example/ingest#paste=no-compression");
  assert.ok(!events.includes("tab.close"));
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
    if (++calls === 1) throw new Error("download broke"); // the fallback's download throws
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
  assert.equal(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media[0].id, "SyntheticC3");
});

/** A clock that moves only while prompt() is open, as a real one would. */
function promptTakes(env, ms) {
  let clock = 1000;
  env.now = () => clock;
  const prompt = env.window.prompt;
  env.window.prompt = (...args) => {
    clock += ms;
    return prompt(...args);
  };
}

test("cancelling the prompt opens nothing", async () => {
  const { env, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  promptTakes(env, SUPPRESSED_PROMPT_MS); // the fastest cancel that still counts as a person
  assert.equal(await run(env, "https://bt.example"), null);
  assert.ok(!events.some((e) => e.startsWith("open:") || e.startsWith("alert:") || e.startsWith("click:")));
});

/** A page that shows no YouTube video, with the fake env's document parts. */
function noVideoEnv(options) {
  const fake = fakeEnv(options);
  fake.env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: [] }), {
    body: fake.env.document.body, createElement: fake.env.document.createElement,
  });
  return fake;
}

test("the prompt says an empty answer leaves the choice to Boardtape", async () => {
  const { env, events } = noVideoEnv();
  promptTakes(env, 2000); // read, then cancelled
  assert.equal(await run(env, "https://bt.example"), null);
  assert.deepEqual(events.filter((e) => e.startsWith("prompt:")), [
    "prompt:No YouTube video found on this page.\n" +
      "Enter the YouTube video ID or URL of this set, or leave it empty to choose the performance in Boardtape.|",
  ]);
});

test("cancelling on a page with no video exports nothing", async () => {
  const { env, events } = noVideoEnv();
  promptTakes(env, 2000);
  assert.equal(await run(env, "https://bt.example"), null);
  assert.ok(!events.some((e) => e.startsWith("open:") || e.startsWith("alert:") || e.startsWith("click:")));
});

test("an empty answer exports a tracklist that names no recording", async () => {
  for (const answer of ["", "   "]) {
    const { env, tab, events } = noVideoEnv({ answers: [answer] });
    const result = await run(env, "https://bt.example");
    assert.equal(result.method, "open", JSON.stringify(answer));
    assert.equal(events.filter((e) => e.startsWith("prompt:")).length, 1, "an empty answer is not asked again");
    const doc = JSON.parse(decode(tab.location.href.split("#tracklist=")[1]));
    assert.equal(doc.schema, "boardtape.tracklist/1");
    assert.deepEqual(doc.media, []);
    assert.equal(doc.tracks.length, 4);
  }
});

test("clearing the suggested video on a page with several exports no recording", async () => {
  const { env, tab, events } = fakeEnv({ answers: [""] });
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "open");
  assert.match(events.find((e) => e.startsWith("prompt:")), /\|SyntheticB2$/); // suggested, then cleared
  assert.deepEqual(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media, []);
});

test("an empty answer after a bad one exports no recording", async () => {
  const { env, tab, events } = noVideoEnv({ answers: ["nope", ""] });
  assert.equal((await run(env, "https://bt.example")).method, "open");
  const prompts = events.filter((e) => e.startsWith("prompt:"));
  assert.match(prompts[1], /'nope' is not a valid YouTube ID .*\nEnter the YouTube video ID or URL of this set, or leave it empty/);
  assert.deepEqual(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media, []);
});

test("with no recording, the fallback file is tracklist.json", async () => {
  const { env, events } = noVideoEnv({ blockPopup: true, answers: [""] });
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "popup-blocked"]);
  assert.ok(events.includes("click:tracklist.json"));
  assert.ok(events.some((e) => e.startsWith("alert:") && e.includes("downloaded as tracklist.json")));
});

/**
 * run() on a two-video page with its default clocks: performance.now as
 * given, and a Date.now that moves dateMs while the prompt is open.
 */
async function promptWithClocks(t, { perf, dateMs, answer = null }) {
  const realPerf = Object.getOwnPropertyDescriptor(globalThis, "performance");
  const realNow = Date.now;
  t.after(() => { Object.defineProperty(globalThis, "performance", realPerf); Date.now = realNow; });
  let wall = 1_000_000;
  Date.now = () => wall;
  Object.defineProperty(globalThis, "performance", { value: perf, configurable: true, writable: true });
  const { env, tab, events } = fakeEnv({ answers: answer === null ? [] : [answer] });
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  const prompt = env.window.prompt;
  env.window.prompt = (...args) => { wall += dateMs; return prompt(...args); };
  try {
    const result = await run(env, "https://bt.example");
    const exported = events.some((e) => e.startsWith("open:"));
    const media = exported ? JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media : null;
    return { result, exported, media, alerted: events.some((e) => e.startsWith("alert:")) };
  } finally {
    Date.now = realNow;
    Object.defineProperty(globalThis, "performance", realPerf);
  }
}

test("a real cancel is never read as suppressed, whatever the page did to performance", async (t) => {
  const broken = {
    missing: undefined,
    empty: {},
    throws: { now: () => { throw new Error("nope"); } },
    nan: { now: () => NaN },
    string: { now: () => "12" },
    frozen: { now: () => 0 }, // says "fast"; the wall clock disagrees
  };
  for (const [name, perf] of Object.entries(broken)) {
    const { result, exported } = await promptWithClocks(t, { perf, dateMs: 400 });
    assert.equal(result, null, name);
    assert.ok(!exported, `performance ${name}: a 400 ms cancel must not read as suppressed`);
  }
  // A page that froze Date.now: performance still sees the 200 ms.
  let p = 5000;
  const frozenWall = await promptWithClocks(t, { perf: { now: () => (p += 100) }, dateMs: 0 });
  assert.ok(!frozenWall.exported, "a frozen wall clock must not make a cancel look instant");
  // No performance, and the wall clock went back a minute during the prompt.
  const jumped = await promptWithClocks(t, { perf: undefined, dateMs: -60_000 });
  assert.ok(!jumped.exported, "a wall clock that went back must not read as fast");
});

test("a performance.now that breaks after the first reading never says fast", async (t) => {
  let calls = 0;
  const flaky = { now: () => { calls += 1; if (calls === 2) throw new Error("gone"); return calls === 1 ? 5000 : 0; } };
  const { exported } = await promptWithClocks(t, { perf: flaky, dateMs: 0 });
  assert.ok(!exported, "an unreadable clock can't vouch for an instant null");
  let reads = 0;
  const strings = { now: () => (++reads === 1 ? 5000 : "7") }; // a number, then strings
  const later = await promptWithClocks(t, { perf: strings, dateMs: 0 });
  assert.ok(!later.exported, "a clock that stops returning numbers can't vouch either");
});

test("an instant null is read as suppressed when the clocks agree, and exports no recording", async (t) => {
  const cases = {
    missing: undefined,
    empty: {},
    throws: { now: () => { throw new Error("nope"); } },
    nan: { now: () => NaN },
    string: { now: () => "12" },
    working: { now: () => 5000 },
  };
  for (const [name, perf] of Object.entries(cases)) {
    const { result, media, alerted } = await promptWithClocks(t, { perf, dateMs: 0 });
    assert.equal(result.method, "open", `performance ${name}: a prompt never shown is not a cancel`);
    assert.deepEqual(media, [], `performance ${name}: it names no recording`);
    assert.ok(!alerted, `performance ${name}: nothing to explain once the Ingest screen opens`);
  }
});

test("an instant empty answer is an answer, not a suppressed prompt", async (t) => {
  // A suppressed prompt returns null, never "": only a null is timed.
  const { result, alerted } = await promptWithClocks(t, { perf: { now: () => 5000 }, dateMs: 0, answer: "" });
  assert.equal(result.method, "open");
  assert.ok(!alerted);
});

test("a wall clock that jumps back can't fake a fast null", async (t) => {
  let p = 5000;
  const { exported } = await promptWithClocks(t, { perf: { now: () => (p += 200) }, dateMs: -60_000 });
  assert.ok(!exported, "performance says 200 ms: a cancel, even though Date.now went back a minute");
});

test("an answered prompt opens the tab with any performance", async (t) => {
  for (const perf of [undefined, {}, { now: () => { throw new Error("nope"); } }]) {
    const { result } = await promptWithClocks(t, { perf, dateMs: 300, answer: "SyntheticC3" });
    assert.equal(result.method, "open");
  }
});

test("a suppressed prompt exports no recording, delivered as for an empty answer", async () => {
  const { env, tab, events } = fakeEnv();
  env.document = Object.assign(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }), {
    body: env.document.body, createElement: env.document.createElement,
  });
  promptTakes(env, SUPPRESSED_PROMPT_MS - 1); // null came back at once
  const result = await run(env, "https://bt.example");
  assert.equal(result.method, "open");
  assert.equal(events.filter((e) => e.startsWith("prompt:")).length, 1, "a suppressed prompt is not asked again");
  assert.deepEqual(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media, []);
  assert.ok(!events.some((e) => e.startsWith("alert:")));
});

test("a suppressed prompt with the tab blocked downloads tracklist.json", async () => {
  const { env, events } = noVideoEnv({ blockPopup: true });
  promptTakes(env, 0);
  const result = await run(env, "https://bt.example");
  assert.deepEqual([result.method, result.reason], ["fallback", "popup-blocked"]);
  assert.ok(events.includes("click:tracklist.json"));
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /blocked the new tab.*downloaded as tracklist\.json/s);
  assert.doesNotMatch(alerts[0], /could not ask/);
});

test("a suppressed prompt after a bad answer exports no recording", async () => {
  const { env, tab } = noVideoEnv({ answers: ["nope"] });
  let clock = 1000;
  let calls = 0;
  env.now = () => clock;
  const prompt = env.window.prompt;
  env.window.prompt = (...args) => {
    if (++calls === 1) clock += 2000; // the first was answered by a person
    return prompt(...args);
  };
  assert.equal((await run(env, "https://bt.example")).method, "open");
  assert.deepEqual(JSON.parse(decode(tab.location.href.split("#tracklist=")[1])).media, []);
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

test("a link of exactly MAX_URL_CHARS characters opens; one more falls back as too-long", async () => {
  assert.equal(MAX_URL_CHARS, 200_000); // the largest hand-off verified end to end (ADR-0004 spike)
  const doc = { media: [{ source: "youtube", id: "SyntheticB2" }], tracks: [], noise: noise(20000) };
  const payload = await encodePayload(JSON.stringify(doc));

  const atLimit = fakeEnv();
  const base = baseForLength(payload, MAX_URL_CHARS);
  const ok = await deliver(atLimit.env, atLimit.tab, doc, base);
  assert.equal(ok.method, "open");
  assert.equal(ok.url.length, MAX_URL_CHARS);
  assert.equal(atLimit.tab.location.href, ok.url);

  const over = fakeEnv();
  const tooLong = await deliver(over.env, over.tab, doc, base + "x");
  assert.deepEqual([tooLong.method, tooLong.reason], ["fallback", "too-long"]);
  assert.equal(over.tab.location.href, base + "x/ingest/bookmarklet#paste=too-long");
});

test("run explains a too-long export in its alert", async () => {
  const { env, tab, events } = fakeEnv();
  const rows = Array.from({ length: 400 }, (_, i) =>
    row(SELECTORS, { number: String(i + 1), name: `Synthetic Artist ${i} - ${noise(700, i + 1)}`, cue: `${i}:00` }),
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
  assert.ok(!events.includes("tab.close"));
  const alerts = events.filter((e) => e.startsWith("alert:"));
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /exported 400 rows \(0 w\/, 0 without timestamp\), but the export is too large for a link\./);
  assert.match(alerts[0], /on your clipboard, and it was downloaded as SyntheticB2\.json\. Paste it, or drop the file, on the Ingest screen at https:\/\/bt\.example\/ingest\.$/);
});
