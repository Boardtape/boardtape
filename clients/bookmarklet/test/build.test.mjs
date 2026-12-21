// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { gunzipSync } from "node:zlib";

import { USAGE, build, bundle, destination, parseCli, template } from "../build.mjs";
import { SELECTORS } from "../src/extract.js";
import { ingestUrl } from "../src/handoff.js";
import { LOCATION, fakeEnv, tracklistPage } from "./fake-dom.mjs";

const BASE = "https://boardtape.example.net";

test("built URL is a single encoded javascript: line", () => {
  const url = build(BASE);
  assert.ok(url.startsWith("javascript:void%28"));
  assert.ok(!/[\s]/.test(url));
  const decoded = decodeURIComponent(url.slice("javascript:".length));
  assert.ok(decoded.includes("boardtape.tracklist/1"));
  assert.ok(decoded.includes(BASE) && !decoded.includes("__BOARDTAPE_BASE__"));
  assert.ok(!/^\s*(import|export)\b/m.test(decoded));
  new vm.Script(decoded); // parses
});

// The server's generator reads the same list (packages/server/tests/test_bookmarklet.py).
const ADDRESSES = JSON.parse(readFileSync(new URL("./addresses.json", import.meta.url), "utf8"));

test("the shared list: each accepted address opens where it says", () => {
  for (const { origin, path, opens } of ADDRESSES.accepted) {
    const name = JSON.stringify({ origin, path });
    assert.equal(ingestUrl(destination(origin, path ?? undefined), "x"), `${opens}#tracklist=x`, name);
    const decoded = decodeURIComponent(build(origin, path ?? undefined).slice("javascript:".length));
    assert.ok(decoded.includes(`var BASE = ${JSON.stringify(destination(origin, path ?? undefined))};`), name);
    new vm.Script(decoded);
  }
});

test("the shared list: each refused address builds nothing", () => {
  for (const { origin, path } of ADDRESSES.refused) {
    assert.throws(() => build(origin, path ?? undefined), /^Error: invalid (base URL|path): /, JSON.stringify({ origin, path }));
  }
});

test("the template is the link with only its placeholder left to fill in", () => {
  const link = template();
  const [before, after, ...rest] = link.split("%22__BOARDTAPE_BASE__%22");
  assert.deepEqual(rest, []);
  assert.ok(!/\s/.test(link));
  assert.equal(build(BASE, "/app/boardtape"), `${before}${encodeURIComponent(JSON.stringify(`${BASE}/app/boardtape`))}${after}`);
});

test("a hostile base can't inject code, even via comments", () => {
  for (const base of [
    "http://a*/globalThis.PWNED=1;/*",
    "http://a/*/globalThis.PWNED=1;/*",
    "http://a/${globalThis.PWNED=1}",
    "http://a/`+(globalThis.PWNED=1)+`",
  ]) {
    assert.throws(() => bundle(base), /invalid base URL/, base);
  }
  // What is accepted is substituted as a JSON string literal, never as code.
  const code = bundle("http://[::1]:8000");
  assert.ok(code.includes('var BASE = "http://[::1]:8000";'));
});

test("CLI: --base is required, both spellings work, unknown args are errors", () => {
  const built = { base: "https://bt.example", path: undefined };
  assert.deepEqual(parseCli(["--base", "https://bt.example"]), built);
  assert.deepEqual(parseCli(["--base=https://bt.example"]), built);
  assert.deepEqual(parseCli(["--", "--base", "https://bt.example"]), built);
  assert.deepEqual(parseCli(["--base", "https://bt.example", "--path", "/boardtape"]), { ...built, path: "/boardtape" });
  assert.throws(() => parseCli(["--path", "/boardtape"]), /--base is required/);
  assert.throws(() => parseCli(["--template", "x", "--base", "https://bt.example"]), /takes no --base/);
  assert.throws(() => parseCli(["--template="]), /needs a file name/);
  assert.throws(() => parseCli([]), /--base is required/);
  assert.throws(() => parseCli(["--base="]), /--base is required/);
  assert.throws(() => parseCli(["--base"]), /argument missing/);
  assert.throws(() => parseCli(["--base", "https://bt.example", "--bsae", "x"]), /Unknown option/);
  assert.throws(() => parseCli(["https://bt.example"]), /positional/);
});

test("CLI exits non-zero with usage instead of building for a default host", () => {
  const script = fileURLToPath(new URL("../build.mjs", import.meta.url));
  for (const args of [[], ["--base", "http://192.0.2.10:8000/boardtape"], ["--base", BASE, "--path", ""], ["--frobnicate"]]) {
    const r = spawnSync(process.execPath, [script, ...args], { encoding: "utf8" });
    assert.equal(r.status, 2, args.join(" "));
    assert.ok(r.stderr.includes(USAGE), r.stderr);
    assert.equal(r.stdout, "");
  }
});

test("CLI: --template writes the link the server's package holds", (t) => {
  const folder = mkdtempSync(join(tmpdir(), "boardtape-bookmarklet-"));
  t.after(() => rmSync(folder, { recursive: true }));
  const file = join(folder, "new", "bookmarklet.txt");
  const script = fileURLToPath(new URL("../build.mjs", import.meta.url));
  const r = spawnSync(process.execPath, [script, "--template", file], { encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(readFileSync(file, "utf8"), `${template()}\n`);
});

test("the shipped javascript: URL runs end to end in a sandbox", async () => {
  const { env, tab, events } = fakeEnv();
  const document = Object.assign(tracklistPage(SELECTORS), {
    body: env.document.body,
    createElement: env.document.createElement,
  });
  const ctx = vm.createContext({
    window: env.window, document, location: LOCATION, navigator: env.navigator,
    Blob, CompressionStream, Response, URL, btoa, setTimeout, console,
  });
  // Exactly what the browser evaluates: the percent-decoded bookmark URL.
  vm.runInContext(decodeURIComponent(build(BASE).slice("javascript:".length)), ctx);
  assert.deepEqual(events, ["open:about:blank:_blank"]); // synchronous pre-open
  for (let i = 0; i < 50 && tab.location.href === "about:blank"; i++) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.ok(tab.location.href.startsWith(`${BASE}/ingest#tracklist=`));
  const payload = tab.location.href.split("#tracklist=")[1].replace(/-/g, "+").replace(/_/g, "/");
  const doc = JSON.parse(gunzipSync(Buffer.from(payload, "base64")).toString("utf8"));
  assert.equal(doc.schema, "boardtape.tracklist/1");
  assert.equal(doc.media[0].id, "SyntheticB2");
  assert.equal(doc.tracks.length, 4);
});

test("the shipped javascript: URL exports no recording on an empty answer", async () => {
  const { env, tab, events } = fakeEnv({ answers: [""] });
  const document = Object.assign(tracklistPage(SELECTORS, { videoIds: [] }), {
    body: env.document.body,
    createElement: env.document.createElement,
  });
  const ctx = vm.createContext({
    window: env.window, document, location: LOCATION, navigator: env.navigator,
    Blob, CompressionStream, Response, URL, btoa, setTimeout, console, Date, performance,
  });
  vm.runInContext(decodeURIComponent(build(BASE).slice("javascript:".length)), ctx);
  assert.ok(events[0].includes("or leave it empty to choose the performance in Boardtape."), events[0]);
  for (let i = 0; i < 50 && tab.location.href === "about:blank"; i++) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.ok(tab.location.href.startsWith(`${BASE}/ingest#tracklist=`));
  const payload = tab.location.href.split("#tracklist=")[1].replace(/-/g, "+").replace(/_/g, "/");
  const doc = JSON.parse(gunzipSync(Buffer.from(payload, "base64")).toString("utf8"));
  assert.equal(doc.schema, "boardtape.tracklist/1");
  assert.deepEqual(doc.media, []);
  assert.deepEqual(Object.keys(doc), ["schema", "media", "source_url", "set_title", "dj", "extracted_at", "tracks"]);
  assert.equal(doc.tracks.length, 4);
});
