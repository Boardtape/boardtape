// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/** Seconds -> "H:MM:SS" (or "M:SS" under an hour) for display in tabular numerals. */
export function formatTimecode(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) throw new RangeError(`invalid seconds: ${seconds}`);
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** Position of a marker on a ruler, as a percentage clamped to [0, 100]; 0 for non-finite input. */
export function markerOffset(seconds: number, duration: number): number {
  if (!Number.isFinite(seconds) || !Number.isFinite(duration) || duration <= 0) return 0;
  return Math.min(100, Math.max(0, (seconds / duration) * 100));
}

// What an operator typed as a timecode (SET-4), read as the server reads it
// (boardtape.chapters.timecode.parse_timestamp): seconds ("75", "4.5"),
// MM:SS with minutes past 59 ("62:33"), or H:MM:SS, with fractional seconds
// allowed. Blank, or a marker for "no timecode" such as "?" or "[?]", is no
// timecode. Anything else, or anything past 1000 hours, cannot be read.
export type ReadTimecode = { kind: "none" } | { kind: "time"; ms: number } | { kind: "unreadable" };

// Markers 1001tracklists, or a person, uses for "no timecode".
const MISSING = new Set(["", "?", "??", "[?]", "-", "--", "n/a", "na", "null", "none", "tba"]);
const WHOLE = /^[0-9]+$/;
const SECONDS = /^[0-9]+(?:\.[0-9]+)?$/;
// Longer than any real timecode; the server refuses longer text the same way.
const MAX_LENGTH = 32;
// The latest timecode the server accepts: 1000 hours.
export const MAX_TIMECODE_MS = 1000 * 3600 * 1000;

const UNREADABLE: ReadTimecode = { kind: "unreadable" };

export function readTimecode(input: string): ReadTimecode {
  let text = input.trim();
  if (MISSING.has(text.toLowerCase())) return { kind: "none" };
  if (text.startsWith("[") && text.endsWith("]")) {
    text = text.slice(1, -1).trim();
    if (MISSING.has(text.toLowerCase())) return { kind: "none" };
  }
  if (text.length > MAX_LENGTH) return UNREADABLE;
  const parts = text.split(":");
  if (parts.length > 3) return UNREADABLE;
  const last = parts[parts.length - 1]!;
  const head = parts.slice(0, -1);
  if (!SECONDS.test(last) || !head.every((p) => WHOLE.test(p))) return UNREADABLE;
  const seconds = Number(last);
  let total: number;
  if (head.length === 0) total = seconds;
  else if (seconds >= 60) return UNREADABLE;
  else if (head.length === 1) total = Number(head[0]) * 60 + seconds;
  else {
    const minutes = Number(head[1]);
    if (minutes >= 60) return UNREADABLE;
    total = Number(head[0]) * 3600 + minutes * 60 + seconds;
  }
  const ms = Math.round(total * 1000);
  if (!Number.isFinite(ms) || ms > MAX_TIMECODE_MS) return UNREADABLE;
  return { kind: "time", ms };
}

// Milliseconds -> the text the editor shows for a time that came without text
// that reads as it: "H:MM:SS" (or "M:SS"), with the fraction of a second when
// there is one, so that reading it back gives the same time.
export function editableTimecode(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) throw new RangeError(`invalid milliseconds: ${ms}`);
  const whole = formatTimecode(Math.floor(ms / 1000));
  const fraction = Math.round(ms) % 1000;
  return fraction === 0 ? whole : `${whole}.${String(fraction).padStart(3, "0").replace(/0+$/, "")}`;
}

// CUE frames per second: the planner compares times in frames.
const FRAMES_PER_SECOND = 75;

// Milliseconds -> the CUE frame the planner rounds them to (half up).
export function toFrames(ms: number): number {
  return Math.floor((ms * FRAMES_PER_SECOND) / 1000 + 0.5);
}
