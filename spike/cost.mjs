// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node cost.mjs <performance>: memory and disk reads in the container, idle, playing, and under load.
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { open, begin, state } from "./browser.mjs";
const run = promisify(execFile), id = process.argv[2], sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const probe = async (...a) => { const [rss, anon, disk] = (await run("docker", ["exec", state.container, "python", "/tmp/probe.py", ...a])).stdout.trim().split(" ").map(Number); return { rss, anon, disk }; };
const during = async (name, work) => {
  const from = await probe("evict"); let on = true, top = from;
  const watch = (async () => { while (on) { const p = await probe(); if (p.rss > top.rss) top = p; await sleep(800); } })();
  const note = await work(); on = false; await watch; const to = await probe();
  console.log(`${name}: resident ${from.rss} -> highest ${top.rss} -> ${to.rss} MiB (anonymous ${from.anon} -> ${top.anon} -> ${to.anon}); read from disk ${(to.disk - from.disk).toFixed(1)} MB; ${note}`);
};
await during("idle 8 s", async () => { await sleep(8000); return ""; });
const { browser, page } = await open("chrome"); await begin(page);
for (const [piece, at] of [[2097152, 3000], [0, 8000]]) await during(`Chrome plays 20 s, piece ${piece}`, async () => {
  await page.evaluate(([i, q]) => trial.load(i, q), [id, `?piece=${piece}`]);
  await page.evaluate(async (t) => { trial.audio.currentTime = t; await trial.audio.play(); }, at); await sleep(20000);
  return `played to ${await page.evaluate(() => trial.audio.currentTime.toFixed(1))}`;
});
await browser.close();
for (const [clients, piece] of [[4, 2097152], [4, 0]]) await during(`${clients} clients read as fast as they can for 12 s, piece ${piece}`, async () => {
  let bytes = 0, count = 0; const end = Date.now() + 12000, size = 347445650, waits = [];
  const health = (async () => { while (Date.now() < end) { const t = performance.now(); await (await fetch(state.url + "/api/v1/performances", { headers: { cookie: state.cookie } })).text(); waits.push(performance.now() - t); await sleep(100); } })();
  await Promise.all(Array.from({ length: clients }, async (_, c) => { let at = Math.floor((size / clients) * c);
    while (Date.now() < end) { const gone = new AbortController(); const r = await fetch(`${state.url}/api/v1/performances/${id}/audio?piece=${piece}`, { headers: { cookie: state.cookie, range: `bytes=${at}-` }, signal: gone.signal }); count++;
      for await (const b of r.body) { bytes += b.length; at += b.length; if (Date.now() > end) break; } if (at >= size) at = 0; } }));
  await health; waits.sort((a, b) => a - b);
  return `${(bytes / 12e6).toFixed(0)} MB/s, ${count} requests; the performance list answered in ${waits[waits.length >> 1].toFixed(0)} ms (median), ${waits[Math.floor(waits.length * 0.95)].toFixed(0)} ms (95th percentile)`;
});
