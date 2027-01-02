// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// From one capture (trial.seek): where in the recording the sound was, over time.
import { second, RATE } from "../packages/server/src/boardtape/api/v1/trial_static/signal.js";
const cache = new Map();
const known = (k) => { if (k < 0) return new Float32Array(RATE); if (!cache.has(k)) cache.set(k, second(k)); return cache.get(k); };
const at = (i) => known(Math.floor(i / RATE))[((i % RATE) + RATE) % RATE];
function score(x, from, n, lag) { let a = 0, b = 0, c = 0; for (let i = 0; i < n; i++) { const k = at(lag + i), h = x[from + i]; a += h * k; b += h * h; c += k * k; } return a / Math.sqrt(b * c + 1e-9); }
// The best lag within `span` seconds of `near` (seconds): a short look, then all of the window.
function find(x, from, near, span, n = 2048) {
  const lo = Math.max(0, Math.round((near - span) * RATE)), hi = Math.round((near + span) * RATE);
  const ref = Float32Array.from({ length: hi - lo + n }, (_, i) => at(lo + i));
  let best = { score: 0, at: null };
  for (let lag = 0; lag < hi - lo; lag++) {
    let a = 0; for (let i = 0; i < 256; i++) a += x[from + 64 + i] * ref[lag + 64 + i];
    if (a < 256 * 32000 * 0.02) continue;
    const s = score(x, from, n, lo + lag); if (s > best.score) best = { score: s, at: (lo + lag) / RATE };
  }
  return best;
}
export function hear(r, { span = 2, previous = null } = {}) {
  if (!r.pcm) return { heard: false };
  const x = new Int16Array(new Uint8Array(Buffer.from(r.pcm, "base64")).buffer);
  const step = 1024, n = 2048, map = [];
  let good = null;
  for (let w = 0; w + n < x.length; w += step) {
    const t = w / RATE;
    if (!x.subarray(w, w + n).some((v) => Math.abs(v) > 300)) { map.push([t, null]); continue; }
    let f = good ? find(x, w, good.at + t - good.t, 0.2) : { score: 0 };
    if (f.score < 0.9 && map.length % 4 === 0) { f = find(x, w, r.shown + t, span); if (f.score < 0.9 && previous != null) f = find(x, w, previous, span); }
    if (f.score >= 0.9) good = { t, at: f.at };
    map.push([t, f.score >= 0.9 ? f.at : undefined]);
  }
  const clean = map.filter((m) => m[1] != null);
  // What the page shows beside what is heard, whenever both are known.
  const offsets = [];
  for (const [c, shown] of r.clock) {
    const near = clean.reduce((a, b) => (Math.abs(b[0] + r.base - c) < Math.abs(a[0] + r.base - c) ? b : a), clean[0] ?? [9e9]);
    if (Math.abs(near[0] + r.base - c) < 0.05 && c - r.base > 0.5) offsets.push(shown - (near[1] + (c - r.base - near[0])));
  }
  offsets.sort((a, b) => a - b);
  const firstNew = clean.find((m) => Math.abs(m[1] - r.shown) < 1.5);
  return {
    heard: clean.length > 0, lost: map.filter((m) => m[1] === undefined).length, quiet: map.filter((m) => m[1] === null).length, windows: map.length,
    firstCleanMs: firstNew && firstNew[0] * 1000, landedMs: firstNew && (firstNew[1] - r.shown) * 1000,
    clockMs: offsets.length ? offsets[offsets.length >> 1] * 1000 : null, clockRange: offsets.length ? [offsets[0] * 1000, offsets.at(-1) * 1000] : null, map,
  };
}
