// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";

import { editableTimecode, formatTimecode, markerOffset, readTimecode, toFrames } from "./timecode";

describe("formatTimecode", () => {
  it("formats under and over an hour", () => {
    expect(formatTimecode(0)).toBe("0:00");
    expect(formatTimecode(65)).toBe("1:05");
    expect(formatTimecode(3753.9)).toBe("1:02:33");
    expect(formatTimecode(9828)).toBe("2:43:48");
  });

  it("rejects invalid input", () => {
    expect(() => formatTimecode(-1)).toThrow(RangeError);
    expect(() => formatTimecode(Number.NaN)).toThrow(RangeError);
  });
});

describe("markerOffset", () => {
  it("clamps to the ruler", () => {
    expect(markerOffset(30, 60)).toBe(50);
    expect(markerOffset(90, 60)).toBe(100);
    expect(markerOffset(5, 0)).toBe(0);
    expect(markerOffset(-5, 60)).toBe(0);
  });

  it("returns 0 for non-finite input instead of NaN", () => {
    expect(markerOffset(Number.NaN, 60)).toBe(0);
    expect(markerOffset(30, Number.NaN)).toBe(0);
    expect(markerOffset(Number.POSITIVE_INFINITY, 60)).toBe(0);
    expect(markerOffset(Number.NEGATIVE_INFINITY, 60)).toBe(0);
    expect(markerOffset(30, Number.POSITIVE_INFINITY)).toBe(0);
    expect(markerOffset(30, -60)).toBe(0);
  });
});

describe("readTimecode", () => {
  const ms = (text: string) => {
    const read = readTimecode(text);
    return read.kind === "time" ? read.ms : read.kind;
  };

  it("reads H:MM:SS, MM:SS and seconds (SET-4)", () => {
    expect(ms("1:02:03")).toBe(3_723_000);
    expect(ms("01:02:03")).toBe(3_723_000);
    expect(ms("4:05")).toBe(245_000);
    expect(ms("62:33")).toBe(3_753_000);
    expect(ms("75")).toBe(75_000);
    expect(ms("4.5")).toBe(4500);
    expect(ms("2:00:00.5")).toBe(7_200_500);
    expect(ms("  0:30 ")).toBe(30_000);
    expect(ms("[0:30]")).toBe(30_000);
  });

  it("takes blank and the markers for no timecode as none", () => {
    for (const text of ["", "   ", "?", "[?]", "n/a", "TBA", "--"]) expect(ms(text)).toBe("none");
  });

  it("cannot read anything else", () => {
    for (const text of ["soon", "1:2:3:4", "1:60", "1:60:00", "-5", "1:-5", "1,5", "1:5a", "١٢", "9".repeat(33)]) {
      expect(ms(text)).toBe("unreadable");
    }
    expect(ms("1000:00:00")).toBe(3_600_000_000);
    expect(ms("1000:00:01")).toBe("unreadable");
  });

  it("gives back what editableTimecode wrote", () => {
    for (const value of [0, 4500, 65_000, 3_723_000, 7_200_250]) expect(ms(editableTimecode(value))).toBe(value);
    expect(editableTimecode(4500)).toBe("0:04.5");
    expect(editableTimecode(3_723_000)).toBe("1:02:03");
  });

  it("rounds to CUE frames as the planner does", () => {
    expect(toFrames(0)).toBe(0);
    expect(toFrames(1000)).toBe(75);
    expect(toFrames(1_800_000)).toBe(135_000);
    expect(toFrames(1_799_995)).toBe(135_000);
  });
});
