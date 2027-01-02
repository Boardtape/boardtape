// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// node import.mjs <state.json> [directory]: import what is there; each file's performance and time.
import { readFileSync } from "node:fs";
const s = JSON.parse(readFileSync(process.argv[2]));
const call = async (method, path, body) => {
  const r = await fetch(s.url + path, { method, headers: { "content-type": "application/json", cookie: s.cookie, origin: s.url }, body: body && JSON.stringify(body) });
  const text = await r.text(); if (!r.ok) throw new Error(`${path} ${r.status} ${text}`); return JSON.parse(text);
};
const t0 = Date.now();
const q = await call("POST", `/api/v1/libraries/${s.library}/ingest/imports`, { root: s.share, directory: process.argv[3] ?? "." });
for (const i of q.queued) {
  let p; do { await new Promise((r) => setTimeout(r, 250)); p = await call("GET", `/api/v1/performances/${i.performance_id}`); } while (!["published", "needs_attention"].includes(p.state));
  console.log(i.performance_id, p.state, p.duration_ms, ((Date.now() - t0) / 1000).toFixed(1) + " s", i.path);
}
if (!q.queued.length) console.log(JSON.stringify(q.report.skipped.map((x) => x.reason)));
