// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The segmented meter's arithmetic (ProgressMeter).

export const SEGMENTS = 16;

export function litSegments(fraction: number): number {
  if (!Number.isFinite(fraction)) return 0;
  const clamped = Math.min(1, Math.max(0, fraction));
  // Any progress at all lights one segment; only a finished job lights all.
  return clamped === 0 ? 0 : clamped === 1 ? SEGMENTS : Math.min(SEGMENTS - 1, Math.max(1, Math.round(clamped * SEGMENTS)));
}
