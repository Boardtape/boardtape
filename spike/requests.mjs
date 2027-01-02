// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node requests.mjs <engine> <performance> <piece> [cache]: what the browser asks for.
import { open, begin, state } from "./browser.mjs";
const [engine, id, piece, cache = "private, no-store"] = process.argv.slice(2);
const { browser, page, version } = await open(engine);
await begin(page);
const tag = `${engine}-${piece}-${Math.random()}`;
const r = await page.evaluate(async ([i, q]) => {
  const wait = (ms) => new Promise((d) => setTimeout(d, ms)), marks = [];
  const mark = (what) => marks.push([Date.now() / 1000, what]);
  mark("load"); const load = await trial.load(i, q);
  await wait(2000); mark("play"); await trial.audio.play(); await wait(15000);
  const first = trial.audio.currentTime;
  const ahead = trial.audio.buffered.length ? trial.audio.buffered.end(trial.audio.buffered.length - 1) - first : null;
  mark("seek"); trial.audio.currentTime = trial.audio.duration / 2; await wait(9000);
  const second = trial.audio.currentTime - trial.audio.duration / 2;
  mark("pause"); trial.audio.pause(); await wait(3000); mark("end");
  return { load, first, ahead, second, marks, events: trial.events.filter((e) => ["waiting", "stalled", "error", "abort"].includes(e[1])), error: trial.audio.error?.message ?? null };
}, [id, `?piece=${piece}&tag=${tag}&cache=${encodeURIComponent(cache)}`]);
await browser.close();
const log = (await (await fetch(`${state.url}/api/v1/performances/${id}/audio/log`, { headers: { cookie: state.cookie } })).json()).filter((e) => e.tag === tag);
const mb = (x) => (x / 1e6).toFixed(2);
console.log(`== ${engine} ${version} performance ${id} piece ${piece} cache "${cache}": ${log.length} requests, ${mb(log.reduce((a, e) => a + e.sent, 0))} MB sent; played ${r.first.toFixed(1)} s of 15, then ${r.second.toFixed(1)} s of 9; buffered ahead ${r.ahead?.toFixed(0)} s; error ${r.error}; ${JSON.stringify(r.events.slice(0, 6))}`);
for (const e of log.slice(0, 14)) { const at = r.marks.findLast((m) => m[0] <= e.t0 + 0.02) ?? r.marks[0]; console.log(`  ${at[1]}+${(e.t0 - at[0]).toFixed(1)}s ${e.range ?? "no range"} -> ${e.status} ${mb(e.length)} MB, sent ${mb(e.sent)} over ${((e.t1 ?? 0) - e.t0).toFixed(1)}s ${e.ended} if-range:${e.if_range ? "yes" : "no"}`); }
