// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";

import { tracklistContent } from "../test-support";
import { editOf, moved, problemsOf, rowsOf, sameRows, type EditorRow } from "./rows";

// The editor's rules, one by one (SET-5), and how its rows go to and from the server.

function rows(...timecodes: string[]): EditorRow[] {
  return timecodes.map((timecode, i) => ({ key: `k${i}`, fromPosition: i, timecode, artist: "A", title: `T${i}` }));
}

function codes(found: Map<string, { code: string }>): [string, string][] {
  return [...found].map(([key, problem]) => [key, problem.code]);
}

describe("problemsOf", () => {
  it("passes rows in time order, before the end, in every accepted form", () => {
    expect(codes(problemsOf(rows("0", "0:45", "1:30", "1:02:03", "62:33"), 4 * 3_600_000))).toEqual([]);
  });

  it("marks a timecode that cannot be read", () => {
    expect(codes(problemsOf(rows("0:00", "soon", "1:60"), 60_000))).toEqual([
      ["k1", "timecode.unreadable"],
      ["k2", "timecode.unreadable"],
    ]);
  });

  it("marks a timecode at or past the end of the recording", () => {
    const found = problemsOf(rows("0:00", "0:59", "1:00", "1:30"), 60_000);
    expect(codes(found)).toEqual([
      ["k2", "timecode.beyond_end"],
      ["k3", "timecode.beyond_end"],
    ]);
    expect(found.get("k2")?.message).toBe("This is not before the end of the recording, at 1:00.");
  });

  it("marks nothing past the end while the recording's length is not known", () => {
    expect(codes(problemsOf(rows("0:00", "9:00:00"), null))).toEqual([]);
  });

  it("marks a row earlier than the timed row before it, on that row", () => {
    const found = problemsOf(rows("0:00", "0:30", "", "0:20", "0:30", "0:40"), 60_000);
    expect(codes(found)).toEqual([["k3", "timecode.out_of_order"]]);
    expect(found.get("k3")?.message).toBe("This is earlier than row 2, at 0:30.");
  });

  it("compares with the last valid row, as the server does", () => {
    // Row 2 is past the end, so row 3 is compared with row 1.
    expect(codes(problemsOf(rows("0:10", "5:00", "0:20"), 60_000))).toEqual([["k1", "timecode.beyond_end"]]);
  });

  it("takes a blank timecode, or a marker for none, as no time", () => {
    expect(codes(problemsOf(rows("0:10", "", "?", "[?]", "0:20"), 60_000))).toEqual([]);
  });
});

describe("rows to and from the server", () => {
  it("shows a time that came without its own text so that it reads back the same", () => {
    const content = tracklistContent([["0:05", "A", "One"]]);
    content.rows[0] = { ...content.rows[0]!, timecode: null, start_ms: 4500 };
    expect(rowsOf(content).map((r) => r.timecode)).toEqual(["0:04.5"]);
  });

  it("sends each row in order with the original row it is", () => {
    const edit = editOf([
      { key: "a", fromPosition: 2, timecode: " 0:10 ", artist: "A", title: "" },
      { key: "b", fromPosition: null, timecode: "", artist: "", title: "New" },
    ]);
    expect(edit).toEqual({
      rows: [
        { from_position: 2, timecode: " 0:10 ", artist: "A", title: null },
        { from_position: null, timecode: null, artist: null, title: "New" },
      ],
    });
  });

  it("tells a changed edit from the original", () => {
    const original = rows("0:00", "0:10");
    expect(sameRows(original, original.map((r) => ({ ...r, timecode: ` ${r.timecode}` })))).toBe(true);
    expect(sameRows(original, moved(original, 0, 1))).toBe(false);
    expect(sameRows(original, original.slice(1))).toBe(false);
  });

  it("moves a row and keeps the rest in order", () => {
    expect(moved(["a", "b", "c"], 2, 0)).toEqual(["c", "a", "b"]);
    expect(moved(["a", "b", "c"], 0, 1)).toEqual(["b", "a", "c"]);
    expect(moved(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
  });
});
