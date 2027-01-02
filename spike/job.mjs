// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node job.mjs <performance>: how long an import takes, quiet, while Chrome plays, and under load.
import { open, begin, state } from "./browser.mjs";
const id = process.argv[2], headers = { cookie: state.cookie, origin: state.url, "content-type": "application/json" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const get = async (p) => (await fetch(state.url + p, { headers })).json();
const job = async (dir) => {
  const q = await (await fetch(`${state.url}/api/v1/libraries/${state.library}/ingest/imports`, { method: "POST", headers, body: JSON.stringify({ root: state.share, directory: dir }) })).json();
  const pid = q.queued[0].performance_id; let p;
  do { await sleep(200); p = await get(`/api/v1/performances/${pid}`); } while (!["published", "needs_attention"].includes(p.state));
  const jobs = (await get("/api/v1/jobs?limit=50")).items.filter((j) => j.performance_id === pid);
  const t = (k) => jobs.map((j) => Date.parse(j[k]));
  return { state: p.state, all: (Math.max(...t("finished_at")) - Math.min(...t("started_at"))) / 1000, work: jobs.reduce((a, j) => a + Date.parse(j.finished_at) - Date.parse(j.started_at), 0) / 1000 };
};
const { browser, page } = await open("chrome"); await begin(page);
await page.evaluate(([i, q]) => trial.load(i, q), [id, "?piece=2097152"]);
const out = { q: [], p: [], s: [] }, waits = [];
// node job.mjs <performance> <folder>...: q, p or s is the folder name's first letter.
for (const dir of process.argv.slice(3)) {
  const arm = { a: "p", b: "p" }[dir[0]] ?? dir[0], n = Number(dir[1]);
  let on = true; const clients = [];
  if (arm === "p") await page.evaluate(async (t) => { trial.audio.currentTime = t; await trial.audio.play(); }, 2000 * n);
  if (arm === "s") for (let c = 0; c < 4; c++) clients.push((async () => { let at = c * 8e7; while (on) { await (await fetch(`${state.url}/api/v1/performances/${id}/audio?piece=2097152`, { headers: { ...headers, range: `bytes=${at}-` } })).arrayBuffer(); at = (at + 2097152) % 34e7; } })());
  const was = await page.evaluate(() => [trial.audio.currentTime, performance.now()]);
  out[arm].push(await job(dir));
  if (arm === "p") waits.push(await page.evaluate(([t, p]) => +((performance.now() - p) / 1000 - (trial.audio.currentTime - t)).toFixed(2), was));
  on = false; await Promise.all(clients); await page.evaluate(() => trial.audio.pause()); await sleep(300);
}
await browser.close();
for (const [k, name] of [["q", "quiet"], ["p", "Chrome playing"], ["s", "4 clients flat out"]]) console.log(name, out[k].map((r) => `${r.state} ${r.all.toFixed(2)} s (jobs ${r.work.toFixed(2)})`).join(", "));
console.log("playback fell behind by (s):", waits.join(", "));
