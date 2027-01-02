// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// STATE=... node signout.mjs <engine> <performance> <piece>: signs out of Boardtape while audio plays.
import { open, begin, state } from "./browser.mjs";
const [engine, id, piece] = process.argv.slice(2);
const { browser, context, page, version } = await open(engine);
await context.clearCookies();
const headers = { origin: state.url };
const login = await context.request.post(`${state.url}/api/v1/auth/sign-in`, { headers, data: { username: state.who.username, password: state.who.password } });
if (!login.ok()) throw new Error(`login ${login.status()}`);
await page.goto(`${state.url}/api/v1/trial/page.html`);
await begin(page);
const tag = `out-${engine}-${piece}-${Math.random()}`;
await page.evaluate(([i, q]) => trial.load(i, q), [id, `?piece=${piece}&tag=${tag}`]);
await page.evaluate(async () => { trial.audio.playbackRate = 8; await trial.audio.play(); });
await page.waitForTimeout(3000);
const out = await context.request.post(`${state.url}/api/v1/auth/sign-out`, { headers });
const t0 = Date.now() / 1000, rows = [];
const log = async () => (await (await fetch(`${state.url}/api/v1/performances/${id}/audio/log`, { headers: { cookie: state.cookie } })).json()).filter((e) => e.tag === tag);
const sent0 = (await log()).reduce((a, e) => a + e.sent, 0);
for (let i = 0; i < 11; i++) {
  await page.waitForTimeout(3000);
  rows.push(await page.evaluate(() => { const a = trial.audio; return `${a.currentTime.toFixed(0)}s ready ${a.readyState}${a.error ? ` error ${a.error.code}` : ""}`; }));
}
const l = await log();
console.log(`== ${engine} ${version} piece ${piece}: logout ${out.status()}; sent before ${(sent0 / 1e6).toFixed(1)} MB, after signing out ${((l.reduce((a, e) => a + e.sent, 0) - sent0) / 1e6).toFixed(1)} MB; still open: ${l.filter((e) => e.ended === null).length}; begun after: ${l.filter((e) => e.t0 > t0).length}\n  ${rows.join(" | ")}\n  ${JSON.stringify(await page.evaluate(() => trial.events.filter((e) => ["error", "waiting", "stalled"].includes(e[1])).slice(-5)))}`);
await browser.close();
