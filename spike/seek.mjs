// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node seek.mjs <engine> <performance> [query]: where seeks land.
import { open, begin } from "./browser.mjs";
import { hear } from "./hear.mjs";
const [engine, id, query = ""] = process.argv.slice(2);
const { browser, page, version } = await open(engine);
await begin(page);
const load = await page.evaluate(([i, q]) => trial.load(i, q), [id, query]);
const d = load.duration, rows = [];
const places = [0, 61.5, d * 0.25 + 0.123, d * 0.5 + 0.456, d * 0.75 + 0.789, d - 30.5, 1234.567];
let previous = null;
for (const to of places) { rows.push({ ...(await page.evaluate((x) => trial.seek(x), to)), previous }); previous = to + 1.5; }
for (const by of [5, -5, 1, -1]) rows.push(await page.evaluate(async (b) => { await trial.audio.play(); await new Promise((r) => setTimeout(r, 400)); const was = trial.audio.currentTime; return { ...(await trial.seek(was + b, { playing: true, heardFor: 4000 })), previous: was }; }, by));
const end = await page.evaluate(() => [trial.violations, trial.audio.error?.message ?? null]);
await browser.close();
const ms = (x) => (x == null ? "-" : x.toFixed(0));
console.log(`== ${engine} ${version} performance ${id} ${query} load ${JSON.stringify(load)}`);
for (const r of rows) {
  const h = hear(r, { previous: r.previous });
  console.log(`to ${r.to.toFixed(3).padStart(10)}  seeked ${String(r.seekedMs).padStart(5)} ms  shown-asked ${ms((r.shown - r.to) * 1000)}  ` + (h.heard ? `first clean sound at ${ms(h.firstCleanMs)} ms is from shown+${ms(h.landedMs)}  clock-sound ${ms(h.clockMs)} [${h.clockRange?.map(ms)}]  windows ${h.windows} quiet ${h.quiet} unclear ${h.lost}` : "NOTHING HEARD"));
  if (process.env.MAP) console.log("   ", h.map?.slice(0, 40).map((m) => (m[1] == null ? (m[1] === null ? "." : "?") : Math.round((m[1] - m[0] - r.shown) * 1000))).join(" "));
}
console.log("violations, error:", JSON.stringify(end));
