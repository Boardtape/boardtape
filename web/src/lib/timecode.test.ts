// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";

import { formatTimecode, markerOffset } from "./timecode";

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
