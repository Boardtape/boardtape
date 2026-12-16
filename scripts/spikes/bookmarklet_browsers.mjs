// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Harness for the ADR-0004 "three browsers" spike. It never contacts
 * 1001tracklists: the user runs the bookmarklets there by hand.
 *
 *   node scripts/spikes/bookmarklet_browsers.mjs [--port 8765] [--lan 192.168.1.20]
 *        [--big 200000] [--out DIR]
 *
 * Serves, with the server's own security headers (COOP same-origin, CSP
 * default-src 'self', frame-ancestors 'none'):
 *
 *   /install  draggable bookmarklets: instrumented variants of the production
 *             sources, for http://<lan>:<port> (plain HTTP: COOP is ignored)
 *             and http://localhost:<port> (a secure context: COOP applies)
 *   /ingest   a stand-in for the Phase 1 Ingest screen: reads #tracklist=,
 *             #paste= or #probe= the way the SPA will (gunzip bounded at the
 *             parser's MAX_BYTES, schema check, opener cut, replaceState) and
 *             logs what it saw, never the tracklist itself
 *   /ladder   finds the longest /ingest#tracklist= URL each engine delivers
 *             intact (one click to pre-open the tab, then automatic)
 *   /log      POST: one JSON record per observation, appended to <out>/log.jsonl
 *   /selftest the fallback copy, with a synthetic export, on a local page (a
 *             side check; the ADR's results come from the variants)
 *
 * The instrumented variants wrap window.open / navigator.clipboard, record
 * the user-activation state at the pre-open and, once the hand-off is done,
 * probe the opener's handle on the tab (closed, location) and send the report
 * to /ingest#probe= through that handle; the report is also shown in a box on
 * the page, since sites may silence console.log and Chrome dismisses alerts
 * raised by a background tab.
 *
 * It listens on the LAN address (the spike needs a plain-HTTP origin that is
 * not localhost) and on localhost. A loopback --lan (127.0.0.1, localhost)
 * keeps it on localhost only and drops the plain-HTTP variants, since
 * loopback is a secure context. Anyone on the network can reach it while it
 * runs, so it answers only to its own host names, accepts only small JSON
 * records, caps the log's total size and its connections, and never prints a
 * record's control characters to the terminal. Stop it when done.
 */

import { appendFileSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { networkInterfaces, tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

import { bundle } from "../../clients/bookmarklet/build.mjs";

const SECURITY_HEADERS = {
  "Content-Security-Policy":
    "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
  "Cross-Origin-Opener-Policy": "same-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
};
const HERE = dirname(fileURLToPath(import.meta.url));
const MAX_BYTES = 2 * 1024 * 1024; // packages/server/.../setlist_1001tl/parser.py
const RUN_CALL = "run({ window: window, document: document, location: location, navigator: navigator });";

// ---------------------------------------------------------------- variants

const PRELUDE = String.raw`
var SPIKE = { variant: __VARIANT__, base: BASE, t0: Date.now() };
var spikeTab = null;
var spikeWin = {
  open: function (url, target) {
    if (SPIKE.activationAtOpen === undefined) {
      SPIKE.activationAtOpen = navigator.userActivation ? navigator.userActivation.isActive : "n/a";
    }
    if (SPIKE.simulateBlocked) return null;
    if (!spikeTab) spikeTab = window.open(url, target);
    SPIKE.opened = !!spikeTab;
    return spikeTab;
  },
  alert: function (m) { return window.alert(m); },
  prompt: function (m, d) {
    var t = Date.now();
    var r = window.prompt(m, d);
    SPIKE.promptMs = Date.now() - t;
    SPIKE.activationAfterPrompt = navigator.userActivation ? navigator.userActivation.isActive : "n/a";
    return r;
  },
};
var spikeNav = {
  clipboard: {
    writeText: function (v) {
      SPIKE.focusAtCopy = document.hasFocus();
      SPIKE.activationAtCopy = navigator.userActivation ? navigator.userActivation.isActive : "n/a";
      if (!navigator.clipboard) { SPIKE.clipboardApi = "missing"; return Promise.reject(new Error("no clipboard")); }
      return navigator.clipboard.writeText(v).then(function () { SPIKE.clipboardApi = "ok"; }, function (e) {
        SPIKE.clipboardApi = (e && e.name) + ": " + (e && e.message);
        throw e;
      });
    },
  },
};
function spikeHandle() {
  var h = {};
  try { h.closed = spikeTab ? spikeTab.closed : null; } catch (e) { h.closed = "throws " + e.name; }
  try { h.href = spikeTab ? String(spikeTab.location.href).slice(0, 60) : null; } catch (e) { h.href = "throws " + e.name; }
  return h;
}
// The report also goes into a box on the page itself: the site may silence
// console.log, and Chrome dismisses an alert raised by a background tab.
function spikeShow(text) {
  var box = document.createElement("pre");
  box.textContent = text + "\n(click to close)";
  var s = box.style;
  s.position = "fixed"; s.right = "8px"; s.bottom = "8px"; s.zIndex = "2147483647"; s.maxWidth = "46em";
  s.maxHeight = "80vh"; s.overflow = "auto"; s.margin = "0"; s.padding = "8px"; s.background = "#fff";
  s.color = "#000"; s.border = "3px solid #c00"; s.font = "12px/1.3 monospace"; s.whiteSpace = "pre-wrap";
  box.addEventListener("click", function () { box.remove(); });
  document.body.appendChild(box);
}
function spikeRun() {
  return run({ window: spikeWin, document: document, location: location, navigator: spikeNav }).then(function (result) {
    SPIKE.result = result && { method: result.method, reason: result.reason, downloaded: result.downloaded,
      copied: result.copied,
      urlChars: result.url ? result.url.length : null, error: result.error };
    SPIKE.handleAtDelivery = spikeHandle();
    return new Promise(function (r) { setTimeout(r, 3000); });
  }).then(function () {
    SPIKE.handleAfter3s = spikeHandle();
    SPIKE.ms = Date.now() - SPIKE.t0;
    SPIKE.sent = navigate(spikeTab, BASE + "/ingest#probe=" + encodeURIComponent(JSON.stringify(SPIKE)));
  }).catch(function (e) {
    SPIKE.probeError = String(e);
  }).then(function () {
    SPIKE.ua = navigator.userAgent.replace(/^Mozilla\/5\.0 /, "");
    spikeShow("Boardtape spike report: " + JSON.stringify(SPIKE, null, 1));
  });
}
function spikeExtraIds() {
  var real = findYouTubeIds;
  findYouTubeIds = function (d) {
    var found = real(d);
    return found.concat(["BTspike0002"], found.length ? [] : ["BTspike0003"]);
  };
}
`;

/** name -> [bookmark title, what it answers, body run after the prelude] */
export const VARIANTS = {
  open: ["BT open", "Q1, Q5, Q6: the production flow, plus a handle probe", "spikeRun();"],
  "prompt-first": [
    "BT prompt>open",
    "Q2: a forced 'several videos' prompt, then the pre-open (today's order)",
    "spikeExtraIds(); spikeRun();",
  ],
  "open-first": [
    "BT open>prompt",
    "Q2: pre-open first, then the same prompt",
    "spikeWin.open('about:blank', '_blank'); spikeExtraIds(); spikeRun();",
  ],
  fallback: [
    "BT fallback",
    "Q3: forced too-long after the pre-open (clipboard while the new tab has focus)",
    "MAX_URL_CHARS = 1; spikeRun();",
  ],
  blocked: [
    "BT blocked",
    "Q3: simulated popup blocker (no tab; clipboard while the page keeps focus)",
    "SPIKE.simulateBlocked = true; spikeRun();",
  ],
  big: [
    "BT big",
    "Q4: the real export padded with __BIG__ random characters, end to end",
    String.raw`MAX_URL_CHARS = Infinity;
var spikeBuild = buildExport;
buildExport = function () {
  var doc = spikeBuild.apply(null, arguments);
  var abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  var bytes = new Uint8Array(__BIG__);
  for (var i = 0; i < bytes.length; i += 65536) crypto.getRandomValues(bytes.subarray(i, i + 65536));
  var out = [];
  for (var j = 0; j < bytes.length; j += 8192) {
    out.push(String.fromCharCode.apply(null, Array.prototype.map.call(bytes.subarray(j, j + 8192), function (b) {
      return abc.charCodeAt(b & 63);
    })));
  }
  doc._spike_padding = out.join("");
  return doc;
};
spikeRun();`,
  ],
};

const encode = (s) =>
  encodeURIComponent(s).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);

export function variant(base, name, big) {
  const code = bundle(base);
  const parts = code.split(RUN_CALL);
  if (parts.length !== 2) throw new Error("build.mjs changed: run call not found exactly once");
  const body = PRELUDE.replace("__VARIANT__", JSON.stringify(name)) + VARIANTS[name][2].replaceAll("__BIG__", String(big));
  return "javascript:" + encode(`void(${parts.join(body)}\n)`);
}

// ---------------------------------------------------------------- pages

const CSS = `body{font:15px/1.45 system-ui,sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem;background:#fff;color:#111}
code,pre{font:13px ui-monospace,monospace}pre{white-space:pre-wrap;word-break:break-all;background:#f3f3f3;padding:.6rem}
a.bm{display:inline-block;padding:.3rem .7rem;border:1px solid #333;border-radius:4px;text-decoration:none;margin:.2rem 0}
.ok{color:#05620f}.bad{color:#a40000}textarea{width:100%;height:5rem}`;

const page = (title, body, script) => `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>${title}</title>
<link rel="stylesheet" href="/spike.css"></head><body>${body}${script ? `<script src="${script}"></script>` : ""}</body></html>`;

const INGEST_JS = String.raw`"use strict";
(function () {
  var MAX_BYTES = ${MAX_BYTES};
  var openerAtLoad = window.opener !== null;
  if (openerAtLoad) window.opener = null; // what the SPA does on load
  var out = document.getElementById("out");
  function show(rec) {
    var pre = document.createElement("pre");
    pre.textContent = JSON.stringify(rec, null, 1);
    out.prepend(pre);
  }
  function post(rec) {
    return fetch("/log", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(rec) });
  }
  async function inflate(b64) {
    var bin = atob(b64.replace(/-/g, "+").replace(/_/g, "/"));
    var bytes = Uint8Array.from(bin, function (c) { return c.charCodeAt(0); });
    var reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip")).getReader();
    var chunks = [], total = 0;
    for (;;) {
      var r = await reader.read();
      if (r.done) break;
      total += r.value.length;
      if (total > MAX_BYTES) { reader.cancel(); throw new Error("over MAX_BYTES"); }
      chunks.push(r.value);
    }
    var all = new Uint8Array(total), at = 0;
    chunks.forEach(function (c) { all.set(c, at); at += c.length; });
    return new TextDecoder().decode(all);
  }
  function ladderExpected(n) {
    var abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    var bytes = new Uint8Array(n), x = n >>> 0 || 1;
    for (var i = 0; i < n; i++) { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; bytes[i] = abc.charCodeAt(x & 63); }
    return new TextDecoder("latin1").decode(bytes);
  }
  async function handle(how) {
    var hash = location.hash;
    var q = new URLSearchParams(location.search);
    var rec = { page: "ingest", how: how, origin: location.origin, secure: isSecureContext,
      openerAtLoad: openerAtLoad, urlChars: location.href.length, hashChars: hash.length };
    if (q.get("rung")) {
      rec.kind = "ladder"; rec.run = q.get("run"); rec.rung = Number(q.get("rung"));
      rec.intact = hash.slice("#tracklist=".length) === ladderExpected(rec.rung);
    } else if (hash.indexOf("#tracklist=") === 0) {
      rec.kind = "tracklist";
      try {
        var doc = JSON.parse(await inflate(hash.slice("#tracklist=".length)));
        rec.schema = doc.schema;
        rec.tracks = Array.isArray(doc.tracks) ? doc.tracks.length : null;
        rec.youtubeIdValid = /^[A-Za-z0-9_-]{11}$/.test(doc.youtube_id || "");
        if (doc._spike_padding) rec.paddingChars = doc._spike_padding.length;
        rec.ok = doc.schema === "superset.tracklist/1" && rec.tracks !== null;
      } catch (e) { rec.ok = false; rec.error = String(e); }
    } else if (hash.indexOf("#paste") === 0) {
      rec.kind = "paste";
      try { rec.reason = decodeURIComponent(hash.slice("#paste=".length)); } catch (e) { rec.error = String(e); }
    } else if (hash.indexOf("#probe=") === 0) {
      rec.kind = "probe";
      try { rec.probe = JSON.parse(decodeURIComponent(hash.slice("#probe=".length))); } catch (e) { rec.error = String(e); }
    } else { rec.kind = hash ? "other" : "empty"; }
    if (hash) history.replaceState(null, "", location.pathname + location.search);
    rec.ua = navigator.userAgent;
    show(rec);
    await post(rec);
  }
  document.getElementById("paste").addEventListener("input", function (e) {
    var v = e.target.value, rec = { page: "ingest", kind: "pasted", chars: v.length };
    try { var d = JSON.parse(v); rec.schema = d.schema; rec.tracks = d.tracks && d.tracks.length; } catch (err) { rec.parses = false; }
    rec.ua = navigator.userAgent;
    e.target.value = "";
    show(rec); post(rec);
  });
  window.addEventListener("hashchange", function () { handle("hashchange"); });
  handle("load");
})();`;

const LADDER_JS = String.raw`"use strict";
(function () {
  var log = document.getElementById("out");
  function say(s) { log.textContent += s + "\n"; }
  function gen(n) {
    var abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    var bytes = new Uint8Array(n), x = n >>> 0 || 1;
    for (var i = 0; i < n; i++) { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; bytes[i] = abc.charCodeAt(x & 63); }
    return new TextDecoder("latin1").decode(bytes);
  }
  var sleep = function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };
  var run = Math.random().toString(36).slice(2);
  async function tryRung(tab, n) {
    var url = location.origin + "/ingest?rung=" + n + "&run=" + run + "#tracklist=" + gen(n);
    var res = { n: n, urlChars: url.length };
    try { tab.location.href = url; } catch (e) { res.ok = false; res.error = e.name + ": " + e.message; return res; }
    for (var t = 0; t < 40; t++) {
      await sleep(250);
      var got = await (await fetch("/log?run=" + run + "&rung=" + n)).json();
      if (got.length) { res.ok = !!got[0].intact; res.receivedHashChars = got[0].hashChars; return res; }
    }
    try { res.tabHref = String(tab.location.href).slice(0, 80); } catch (e) { res.tabHref = "throws " + e.name; }
    res.ok = false; res.error = "no report within 10 s";
    return res;
  }
  document.getElementById("start").addEventListener("click", async function () {
    var tab = window.open("about:blank", "_blank");
    if (!tab) { say("popup blocked"); return; }
    var results = [], lo = 0, hi = 0;
    for (var n = 16384; n <= 64 * 1048576; n *= 2) {
      var r = await tryRung(tab, n); results.push(r);
      say(JSON.stringify(r));
      if (r.ok) lo = n; else { hi = n; break; }
    }
    while (hi && hi - lo > Math.max(2048, lo / 256)) {
      var mid = Math.floor((lo + hi) / 2), m = await tryRung(tab, mid); results.push(m);
      say(JSON.stringify(m));
      if (m.ok) lo = mid; else hi = mid;
    }
    var summary = { page: "ladder", run: run, maxOkFragment: lo, minFailFragment: hi || null,
      prefixChars: (location.origin + "/ingest?rung=&run=" + run + "#tracklist=").length,
      results: results, ua: navigator.userAgent };
    say("done: largest intact fragment " + lo + (hi ? ", first failure " + hi : " (no failure up to 64 Mi)"));
    await fetch("/log", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(summary) });
    try { tab.close(); } catch (e) {}
  });
})();`;

// /selftest: the hand-off's fallback copy, with a synthetic export, on a local
// page (for automated engines: Playwright clicks are trusted user gestures).
const SELFTEST_JS = String.raw`import { copyText, encodePayload, preopen } from "/handoff.js";
var doc = { schema: "superset.tracklist/1", youtube_id: "BTspike0001", tracks: [] };
for (var i = 0; i < 300; i++) doc.tracks.push({ row: i, number: String(i + 1), artist: "Synthetic Artist " + i, title: "Synthetic Title " + i, timestamp: null });
var json = JSON.stringify(doc, null, 2);
async function attempt(withTab) {
  var rec = { page: "selftest", withTab: withTab, ua: navigator.userAgent };
  var tab = withTab ? preopen(window) : null;
  rec.opened = !!tab;
  await encodePayload(json); // the same async gap as deliver()
  rec.focusAtCopy = document.hasFocus();
  rec.activationAtCopy = navigator.userActivation ? navigator.userActivation.isActive : "n/a";
  try { await navigator.clipboard.writeText(json); rec.clipboardApi = "ok"; } catch (e) { rec.clipboardApi = e.name + ": " + e.message; }
  rec.copyText = await copyText({ navigator: { clipboard: { writeText: function () { return Promise.reject(new Error("skip")); } } }, document: document }, json);
  try { rec.readBack = (await navigator.clipboard.readText()).length === json.length; } catch (e) { rec.readBack = e.name; }
  if (tab) tab.close();
  await fetch("/log", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(rec) });
  document.getElementById("out").textContent += JSON.stringify(rec) + "\n";
}
document.getElementById("tab").addEventListener("click", function () { attempt(true); });
document.getElementById("notab").addEventListener("click", function () { attempt(false); });`;

// ---------------------------------------------------------------- server

/** The first external IPv4 address, and its interface (it may be a VPN's). */
function lanAddress() {
  for (const [name, list] of Object.entries(networkInterfaces())) {
    for (const a of list ?? []) if (a.family === "IPv4" && !a.internal) return { address: a.address, name };
  }
  return null;
}

const isLoopback = (host) => /^(127\.\d+\.\d+\.\d+|::1|\[::1\]|localhost)$/i.test(host);

function installPage(bases, big) {
  const rows = [];
  for (const [label, base, names] of bases) {
    rows.push(`<h2>${label}: <code>${base}</code></h2><ul>`);
    for (const name of names) {
      const [title, what] = VARIANTS[name];
      const href = variant(base, name, big).replaceAll('"', "%22");
      const suffix = base.includes("localhost") ? " (localhost)" : "";
      rows.push(`<li><a class="bm" href="${href}">${title}${suffix}</a> ${what.replace("__BIG__", String(big))}</li>`);
    }
    rows.push("</ul>");
  }
  return page(
    "Boardtape spike: install",
    `<h1>Boardtape bookmarklet spike</h1><p>Drag each button to the bookmarks / favourites bar.
     Run them only on a 1001tracklists tracklist page. Every variant except <b>BT blocked</b> opens a new tab.</p>
     ${rows.join("\n")}<p>Fragment-length ladder: <a href="/ladder">/ladder</a>. Stand-in Ingest screen:
     <a href="/ingest">/ingest</a>.</p>`,
  );
}

/**
 * Records are a few hundred bytes (a ladder summary a few kB), and the log is
 * a one-off spike's: these bound what a device on the network can make the
 * harness hold in memory or write to disk.
 */
const MAX_RECORD_BYTES = 16 * 1024;
const MAX_LOG_BYTES = 4 * 1024 * 1024;
const MAX_CONNECTIONS = 32;
const MAX_CONSOLE_CHARS = 300;

/** For the terminal: no escape sequences from a posted record. */
function printable(value) {
  return String(value).replace(/[\u0000-\u001f\u007f-\u009f]/g, "?");
}

function main() {
  const { values } = parseArgs({
    options: {
      port: { type: "string", default: "8765" },
      lan: { type: "string" },
      big: { type: "string", default: "200000" },
      out: { type: "string", default: join(tmpdir(), "boardtape-spike") },
    },
  });
  const port = Number(values.port);
  const found = values.lan ? { address: values.lan, name: "--lan" } : lanAddress();
  if (!found) throw new Error("no LAN address found; pass --lan");
  const localOnly = isLoopback(found.address);
  const lan = localOnly ? "127.0.0.1" : found.address;
  const big = Number(values.big);
  const lanBase = `http://${lan}:${port}`;
  const localBase = `http://localhost:${port}`;
  mkdirSync(values.out, { recursive: true });
  const logFile = join(values.out, "log.jsonl");
  // Only what GET /log needs, not whole records.
  const ladder = [];
  let logBytes = 0;

  const bases = [
    ...(localOnly ? [] : [["Plain HTTP (COOP ignored)", lanBase, Object.keys(VARIANTS)]]),
    ["localhost (secure context: COOP applies)", localBase, ["open"]],
  ];
  for (const [, base, names] of bases) {
    for (const name of names) {
      const host = base.includes("localhost") ? "localhost" : "lan";
      writeFileSync(join(values.out, `${name}-${host}.txt`), variant(base, name, big) + "\n");
    }
  }
  const install = installPage(bases, big);
  const routes = {
    "/install": ["text/html", install],
    "/ingest": ["text/html", page("Boardtape spike: ingest", `<h1>Ingest (spike stand-in)</h1>
      <p>Paste the clipboard here to check what the fallback copied (only its length is logged):</p>
      <textarea id="paste"></textarea><div id="out"></div>`, "/ingest.js")],
    "/ingest.js": ["text/javascript", INGEST_JS],
    "/ladder": ["text/html", page("Boardtape spike: ladder", `<h1>Fragment-length ladder</h1>
      <p>Click once; a tab opens and is navigated to longer and longer <code>/ingest#tracklist=</code> URLs.
      Leave it alone until "done" appears (up to a few minutes).</p>
      <button id="start">Start</button><pre id="out"></pre>`, "/ladder.js")],
    "/ladder.js": ["text/javascript", LADDER_JS],
    "/selftest": ["text/html", page("Boardtape spike: selftest", `<h1>Fallback copy self-test</h1>
      <button id="tab">After a pre-open</button> <button id="notab">Without a tab</button><pre id="out"></pre>`)
      .replace("</body>", '<script type="module" src="/selftest.js"></script></body>')],
    "/selftest.js": ["text/javascript", SELFTEST_JS],
    "/handoff.js": ["text/javascript", readFileSync(join(HERE, "../../clients/bookmarklet/src/handoff.js"), "utf8")],
    "/spike.css": ["text/css", CSS],
  };

  const hosts = new Set([`${lan}:${port}`, `localhost:${port}`, `127.0.0.1:${port}`]);
  const handler = (req, res) => {
    const url = new URL(req.url, "http://x");
    for (const [k, v] of Object.entries(SECURITY_HEADERS)) res.setHeader(k, v);
    // Only the harness's own names: a rebound DNS name gets nothing.
    if (!hosts.has(req.headers.host ?? "")) {
      res.writeHead(421).end();
      req.resume();
      return;
    }
    if (req.method === "POST" && url.pathname === "/log") {
      // Only the harness's own pages may log. A JSON content type makes any
      // cross-site request need a CORS preflight, which the 404 below refuses.
      // (The Origin header can't be checked: with Referrer-Policy no-referrer,
      // a same-origin POST sends "Origin: null".)
      const type = (req.headers["content-type"] ?? "").split(";")[0].trim();
      if (type !== "application/json") {
        res.writeHead(403).end();
        req.resume();
        return;
      }
      const chunks = [];
      let size = 0;
      req.on("data", (c) => {
        size += c.length;
        if (size > MAX_RECORD_BYTES) req.destroy();
        else chunks.push(c);
      });
      req.on("end", () => {
        try {
          let rec;
          try {
            rec = JSON.parse(Buffer.concat(chunks).toString("utf8"));
          } catch {
            rec = null;
          }
          if (rec === null || typeof rec !== "object" || Array.isArray(rec)) {
            res.writeHead(400).end();
            return;
          }
          rec.at = new Date().toISOString();
          const line = JSON.stringify(rec) + "\n";
          const lineBytes = Buffer.byteLength(line); // bytes on disk, not UTF-16 units
          if (logBytes + lineBytes > MAX_LOG_BYTES) {
            res.writeHead(507).end();
            return;
          }
          logBytes += lineBytes;
          appendFileSync(logFile, line);
          if (rec.kind === "ladder") {
            const { run, rung, intact, hashChars } = rec;
            ladder.push({ run, rung, intact, hashChars });
          }
          const { results, ua, ...brief } = rec;
          const text = printable(JSON.stringify(brief)).slice(0, MAX_CONSOLE_CHARS);
          // A fixed format: a record can't smuggle in %s or %o directives.
          console.log("%s | %s", text, printable(ua ?? "").slice(-60));
          res.writeHead(204).end();
        } catch (error) {
          console.error("log record failed:", printable(error));
          if (!res.headersSent) res.writeHead(500).end();
        }
      });
      return;
    }
    if (req.method === "GET" && url.pathname === "/log") {
      const run = url.searchParams.get("run");
      const rung = Number(url.searchParams.get("rung"));
      const hits = ladder.filter((r) => r.run === run && r.rung === rung);
      res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(hits));
      return;
    }
    if (url.pathname === "/") {
      res.writeHead(302, { Location: "/install" }).end();
      return;
    }
    const route = routes[url.pathname];
    if (req.method !== "GET" || !route) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { "Content-Type": `${route[0]}; charset=utf-8` }).end(route[1]);
  };
  // The LAN address and loopback only, not every interface.
  for (const address of new Set([lan, "127.0.0.1"])) {
    const server = createServer({ requestTimeout: 10_000, headersTimeout: 5_000 }, handler);
    server.maxConnections = MAX_CONNECTIONS;
    server
      .on("error", (error) => {
        console.error(`cannot listen on ${address}:${port}: ${error.code ?? error.message}`);
        process.exit(1);
      })
      .listen(port, address);
  }
  const where = localOnly ? `${localBase} only` : `${lanBase} (${found.name}) and ${localBase}`;
  console.log(`spike harness on ${where}; install page: ${localBase}/install; log: ${logFile}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) main();
