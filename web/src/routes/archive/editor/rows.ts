// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The chapter editor's rows and the rules it checks as the operator types
// (SET-4, SET-5). The rules are the server's (api/v1/tracklists.py), so the
// marks here are what saving would refuse: a timecode that cannot be read,
// one that is not before the end of the recording, and one earlier than the
// timed row before it. Times are compared in CUE frames, as the planner does.

import type { DraftTracklist, EditedRow } from "../../../api/schema";
import { editableTimecode, formatTimecode, readTimecode, toFrames } from "../../../lib/timecode";

export interface EditorRow {
  // Stable while the row moves, for React and for focus.
  key: string;
  // The row of the tracklist edited that this one is; null when added here.
  fromPosition: number | null;
  timecode: string;
  artist: string;
  title: string;
}

export type ProblemCode = "timecode.unreadable" | "timecode.beyond_end" | "timecode.out_of_order";

export interface RowProblem {
  code: ProblemCode | string;
  message: string;
}

let counter = 0;

export function newKey(): string {
  counter += 1;
  return `row-${counter}`;
}

export function blankRow(): EditorRow {
  return { key: newKey(), fromPosition: null, timecode: "", artist: "", title: "" };
}

// The text the editor shows for a row's time. It is the tracklist's own where
// that reads as the row's time, or where the row has no time. Otherwise it is
// written so that it reads back as the same time: a time may come without text,
// and a CUE sheet's text is MM:SS:FF, which would read as H:MM:SS (#492).
function timecodeOf({ timecode, start_ms }: DraftTracklist["rows"][number]): string {
  if (start_ms === null) return timecode ?? "";
  const read = readTimecode(timecode ?? "");
  return timecode !== null && read.kind === "time" && read.ms === start_ms ? timecode : editableTimecode(start_ms);
}

// The tracklist's rows as the editor holds them.
export function rowsOf(content: DraftTracklist): EditorRow[] {
  return content.rows.map((row) => ({
    key: newKey(),
    fromPosition: row.position,
    timecode: timecodeOf(row),
    artist: row.artist ?? "",
    title: row.title ?? "",
  }));
}

// The edit as the server takes it.
export function editOf(rows: readonly EditorRow[]): { rows: EditedRow[] } {
  return {
    rows: rows.map((row) => ({
      from_position: row.fromPosition,
      timecode: row.timecode.trim() === "" ? null : row.timecode,
      artist: row.artist.trim() === "" ? null : row.artist,
      title: row.title.trim() === "" ? null : row.title,
    })),
  };
}

// Whether two lists of rows say the same.
export function sameRows(a: readonly EditorRow[], b: readonly EditorRow[]): boolean {
  return (
    a.length === b.length &&
    a.every((row, i) => {
      const other = b[i]!;
      return (
        row.fromPosition === other.fromPosition &&
        row.timecode.trim() === other.timecode.trim() &&
        row.artist.trim() === other.artist.trim() &&
        row.title.trim() === other.title.trim()
      );
    })
  );
}

// What is wrong with each row, by its key (SET-5). `durationMs` is the
// recording's length, or null while it is not known: then no timecode is
// past its end.
export function problemsOf(rows: readonly EditorRow[], durationMs: number | null): Map<string, RowProblem> {
  const problems = new Map<string, RowProblem>();
  const endFrames = durationMs !== null && durationMs > 0 ? toFrames(durationMs) : null;
  let previous: { frames: number; number: number; text: string } | null = null;
  rows.forEach((row, index) => {
    const read = readTimecode(row.timecode);
    if (read.kind === "none") return;
    if (read.kind === "unreadable") {
      problems.set(row.key, {
        code: "timecode.unreadable",
        message: "This is not a timecode. Use H:MM:SS, MM:SS or seconds.",
      });
      return;
    }
    const frames = toFrames(read.ms);
    if (endFrames !== null && frames >= endFrames) {
      problems.set(row.key, {
        code: "timecode.beyond_end",
        message: `This is not before the end of the recording, at ${formatTimecode(Math.floor(durationMs! / 1000))}.`,
      });
      return;
    }
    if (previous !== null && frames < previous.frames) {
      problems.set(row.key, {
        code: "timecode.out_of_order",
        message: `This is earlier than row ${previous.number}, at ${previous.text}.`,
      });
      return;
    }
    previous = { frames, number: index + 1, text: row.timecode.trim() };
  });
  return problems;
}

// Move the row at `from` to `to`, keeping the others in order.
export function moved<T>(rows: readonly T[], from: number, to: number): T[] {
  if (to < 0 || to >= rows.length || from === to) return [...rows];
  const next = [...rows];
  const [row] = next.splice(from, 1);
  next.splice(to, 0, row!);
  return next;
}
