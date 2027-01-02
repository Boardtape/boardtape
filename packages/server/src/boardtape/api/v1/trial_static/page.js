// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { RATE } from "./signal.js";

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const t = { events: [], violations: [] };
window.trial = t;
document.addEventListener("securitypolicyviolation", (e) => t.violations.push(`${e.effectiveDirective} ${e.blockedURI}`));

document.getElementById("start").addEventListener("click", () => { t.ready = t.begin(); });

// Sound goes to the tap and then to a gain of 0: nothing is heard.
t.begin = async () => {
  t.ctx = new AudioContext({ sampleRate: RATE });
  await t.ctx.resume();
  await t.ctx.audioWorklet.addModule("tap.js");
  t.tap = new AudioWorkletNode(t.ctx, "tap", { channelCount: 1, channelCountMode: "explicit" });
  const quiet = t.ctx.createGain();
  quiet.gain.value = 0;
  t.tap.connect(quiet).connect(t.ctx.destination);
  document.getElementById("state").textContent = `ready at ${t.ctx.sampleRate}`;
  return t.ctx.sampleRate;
};
t.once = (names, ms = 30000) => new Promise((done) => {
  const el = t.audio, timer = setTimeout(() => end("timeout"), ms);
  const hear = (e) => end(e.type);
  const end = (what) => { clearTimeout(timer); names.forEach((n) => el.removeEventListener(n, hear)); done(what); };
  names.forEach((n) => el.addEventListener(n, hear));
});
t.url = (id, query = "") => `../performances/${id}/audio${query}`;
t.load = async (id, query = "", preload = "metadata") => {
  t.audio?.pause();
  t.audio?.removeAttribute("src");
  t.audio = new Audio();
  t.events = [];
  for (const n of ["loadedmetadata", "canplay", "playing", "waiting", "stalled", "suspend", "abort", "error", "emptied", "ended", "pause", "seeking", "seeked"])
    t.audio.addEventListener(n, () => t.events.push([Math.round(performance.now()), n, +t.audio.currentTime.toFixed(2)]));
  t.ctx.createMediaElementSource(t.audio).connect(t.tap);
  const began = performance.now();
  t.audio.preload = preload;
  t.audio.src = t.url(id, query);
  const got = await t.once(["loadedmetadata", "error"], 60000);
  return { got, ms: Math.round(performance.now() - began), duration: t.audio.duration, error: t.audio.error?.message };
};
// Seeks while paused, plays, and finds from the sound where it started.
t.seek = async (to, { playing = false, heardFor = 1500, span = 3 } = {}) => {
  const a = t.audio;
  if (!playing && !a.paused) { a.pause(); await wait(100); }
  const blocks = [], clock = [];
  const t0 = performance.now();
  const sought = t.once(["seeked", "error"]);
  a.currentTime = to;
  const result = await sought;
  const seekedMs = performance.now() - t0;
  const shown = a.currentTime;
  await wait(playing ? 0 : 60);
  t.tap.port.onmessage = (e) => blocks.push(e.data);
  t.tap.port.postMessage(true);
  const p0 = performance.now();
  await a.play();
  while (performance.now() - p0 < heardFor + 4000 && a.currentTime < shown + heardFor / 1000) {
    clock.push([t.ctx.currentTime, a.currentTime]);
    await wait(25);
  }
  t.tap.port.postMessage(false);
  await wait(50);
  if (!playing) a.pause();
  const first = blocks.findIndex((b) => b.data.some((x) => Math.abs(x) > 1e-4));
  if (first < 0) return { to, result, seekedMs, shown, heard: null };
  // Frames the audio clock skipped stay silent here, so time in `samples` is the clock's.
  const base = blocks[first].frame, last = blocks.at(-1).frame + 128;
  const samples = new Int16Array(last - base);
  for (const b of blocks.slice(first)) for (let i = 0; i < b.data.length; i++) samples[b.frame - base + i] = b.data[i] * 32000;
  const bytes = new Uint8Array(samples.buffer);
  let text = "";
  for (let i = 0; i < bytes.length; i += 32768) text += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return { to, result, seekedMs: Math.round(seekedMs), shown, base: base / RATE, clock, pcm: btoa(text) };
};
// The same check with the analysis in the page, for where no script drives the browser:
// seeks, and says where the sound heard half a second and more later really was.
t.check = async (id, query, places) => {
  const { locate } = await import("./signal.js");
  const load = await t.load(id, query), rows = [];
  for (const to of places) {
    const r = await t.seek(to, { heardFor: 2500 });
    if (!r.pcm) { rows.push({ to, heard: false }); continue; }
    const raw = Uint8Array.from(atob(r.pcm), (c) => c.charCodeAt(0));
    const x = Float32Array.from(new Int16Array(raw.buffer), (v) => v / 32000);
    const out = { to, seekedMs: r.seekedMs, shownMinusAsked: Math.round((r.shown - to) * 1000) };
    for (const s of [0, 2]) {
      const from = Math.round(s * RATE), f = locate(x.subarray(from), r.shown + s, 2);
      const c = r.base + s, near = r.clock.reduce((a, b) => (Math.abs(b[0] - c) < Math.abs(a[0] - c) ? b : a));
      out[`at${s}s`] = { score: +f.score.toFixed(2), soundMinusSeek: Math.round((f.at - s - r.shown) * 1000), clockMinusSound: Math.round((near[1] + c - near[0] - f.at) * 1000) };
    }
    rows.push(out);
  }
  return { load, rows, error: t.audio.error?.message ?? null, violations: t.violations };
};
// ?auto=<performance>: everything from one tap, with the result as text on the page.
const auto = new URLSearchParams(location.search).get("auto");
if (auto) document.getElementById("start").addEventListener("click", async () => {
  await t.ready;
  const say = (x) => { document.getElementById("state").textContent = x; };
  say("running");
  try { say("RESULT " + JSON.stringify(await t.check(auto, "?piece=2097152&tag=auto", [0, 61.5, 5400.456, 10769.5, 1234.567]))); } catch (e) { say("FAILED " + e); }
});
