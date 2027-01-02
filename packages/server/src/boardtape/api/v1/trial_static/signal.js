// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// The synthetic recording: noise whose every second is made from that second's
// number, so any fraction of a second heard says where in the recording it is.
export const RATE = 44100;
export function second(k) {
  let a = (Math.imul(k + 1, 2654435761) ^ 0x5bd1e995) >>> 0;
  const out = new Float32Array(RATE);
  let low = 0;
  for (let i = 0; i < RATE; i++) {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    const r = (((t ^ (t >>> 14)) >>> 0) / 4294967296) * 2 - 1;
    low += 0.35 * (r - low);
    out[i] = low;
  }
  return out;
}
// Where in the recording `heard` (samples) starts, near `near` seconds: the lag
// with the highest normalized correlation within `span` seconds.
export function locate(heard, near, span, length = 4096) {
  const from = Math.max(0, Math.floor(near - span));
  const count = Math.ceil(2 * span) + 2;
  const known = new Float32Array(count * RATE);
  for (let k = 0; k < count; k++) known.set(second(from + k), k * RATE);
  const piece = heard.subarray(0, length);
  let energy = 0;
  for (const x of piece) energy += x * x;
  let running = 0;
  for (let i = 0; i < piece.length; i++) running += known[i] * known[i];
  let best = { score: -1, at: 0 };
  // A coarse look at part of the piece first, then all of it where that looks right.
  const coarse = Math.min(512, piece.length);
  let pe = 0;
  for (let i = 0; i < coarse; i++) pe += piece[i] * piece[i];
  let ke = 0;
  for (let i = 0; i < coarse; i++) ke += known[i] * known[i];
  for (let lag = 0; lag + piece.length < known.length; lag++) {
    let sum = 0;
    for (let i = 0; i < coarse; i++) sum += piece[i] * known[lag + i];
    if (sum / Math.sqrt(pe * ke + 1e-12) > 0.3) {
      let full = 0, e = 0;
      for (let i = 0; i < piece.length; i++) { full += piece[i] * known[lag + i]; e += known[lag + i] ** 2; }
      const score = full / Math.sqrt(energy * e + 1e-12);
      if (score > best.score) best = { score, at: from + lag / RATE };
    }
    ke += known[lag + coarse] ** 2 - known[lag] ** 2;
  }
  return best;
}
