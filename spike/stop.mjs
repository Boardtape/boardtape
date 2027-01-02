// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node stop.mjs <engine> <performance> <piece>: Home Assistant's window.stop() while it plays in the frame.
import { open, begin } from "./browser.mjs";
const [engine, id, piece] = process.argv.slice(2);
const { browser, page, version } = await open(engine, { url: "http://127.0.0.1:8199", path: "/" });
await page.waitForTimeout(1500);
const frame = page.frames().find((f) => f.parentFrame());
await begin(frame);
const load = await frame.evaluate(([i, q]) => trial.load(i, q), [id, `?piece=${piece}`]);
const at = () => frame.evaluate(() => { const a = trial.audio; return { t: +a.currentTime.toFixed(1), paused: a.paused, ready: a.readyState, net: a.networkState, error: a.error && [a.error.code, a.error.message], ahead: a.buffered.length ? +(a.buffered.end(a.buffered.length - 1) - a.currentTime).toFixed(0) : 0 }; });
// 8 times as fast, so that what is buffered runs out within the run.
await frame.evaluate(async (r) => { trial.audio.playbackRate = r; await trial.audio.play(); }, Number(process.env.RATE ?? 8));
await page.waitForTimeout(2500);
const before = await at();
await page.evaluate(() => window.stop());
const rows = [];
for (let i = 0; i < 9; i++) { await page.waitForTimeout(3000); rows.push(await at()); }
const back = await frame.evaluate(async () => {
  const a = trial.audio, to = a.currentTime, t0 = performance.now();
  const ok = trial.once(["loadedmetadata", "error"], 8000); a.load(); const got = await ok; a.currentTime = to; a.playbackRate = 1; await a.play().catch((e) => e);
  await new Promise((r) => setTimeout(r, 2500));
  return { got, from: to, now: a.currentTime, error: a.error?.message ?? null, ms: performance.now() - t0 };
});
console.log(`== ${engine} ${version} piece ${piece} load ${JSON.stringify(load)}\nbefore ${JSON.stringify(before)}`);
for (const r of rows) console.log("  after", JSON.stringify(r));
console.log("  load() again:", JSON.stringify(back), "events", JSON.stringify(await frame.evaluate(() => trial.events.filter((e) => !["suspend", "pause", "canplay"].includes(e[1])).slice(-14))));
await browser.close();
