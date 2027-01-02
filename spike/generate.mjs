// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// node generate.mjs <seconds>: the synthetic recording as 16-bit stereo PCM on stdout.
import { second, RATE } from "../packages/server/src/boardtape/api/v1/trial_static/signal.js";
const seconds = Number(process.argv[2]);
for (let k = 0; k < seconds; k++) {
  const x = second(k), out = new Int16Array(RATE * 2);
  for (let i = 0; i < RATE; i++) out[2 * i] = out[2 * i + 1] = Math.round(x[i] * 32000);
  if (!process.stdout.write(Buffer.from(out.buffer))) await new Promise((r) => process.stdout.once("drain", r));
}
