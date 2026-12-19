// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { archivePerformanceOf, archivePerformancePath, pageOf } from "../../router/routes";
import {
  attentionText,
  dateText,
  durationText,
  fileStatusName,
  performanceTitle,
  problemText,
  renditionName,
  sizeText,
  stateName,
  STATES,
  webAddress,
} from "./performances";

test("a performance has its own address below the Archive", () => {
  expect(archivePerformancePath(12)).toBe("archive/12");
  expect(archivePerformanceOf("archive/12")).toBe(12);
  expect(pageOf("archive/12")).toBe("archive");
  for (const path of ["archive", "archive/0", "archive/01", "archive/x", "archive/12/files"]) {
    expect(archivePerformanceOf(path)).toBeNull();
  }
  expect(pageOf("archive/x")).toBe("not-found");
});

test("every PIPE-1 state has a name, and one this version does not know is shown as it came", () => {
  expect(STATES.map((s) => stateName(s).label)).toEqual([
    "Queued",
    "Downloading",
    "Processing",
    "Published",
    "Needs attention",
    "Deleted",
  ]);
  expect(stateName("synthetic_new_state")).toEqual({ label: "synthetic_new_state", tone: "neutral" });
  expect(stateName("toString").label).toBe("toString");
  expect(fileStatusName("missing").label).toBe("Missing");
  expect(renditionName("cue")).toBe("CUE sheet");
  expect(renditionName("synthetic_rendition")).toBe("synthetic_rendition");
});

test("needs attention says whether its step failed or was cancelled (PIPE-1)", () => {
  expect(attentionText({ kind: "pipeline.download", status: "failed" })).toBe("Download failed");
  expect(attentionText({ kind: "pipeline.download", status: "cancelled" })).toBe("Download was cancelled");
});

test("the five problems of ARC-5 have five names and five next steps", () => {
  const codes = ["files_missing", "files_changed", "path_conflict", "storage_unreachable", "notification_failed"];
  const texts = codes.map(problemText);
  expect(new Set(texts.map((t) => t.title)).size).toBe(5);
  expect(new Set(texts.map((t) => t.next)).size).toBe(5);
  expect(problemText("synthetic_future").title).toBe("synthetic_future");
});

test("a date stays on its day in every time zone", () => {
  expect(dateText("2026-01-01")).toContain("2026");
  expect(dateText("2026-01-01")).toContain("1");
  expect(dateText(null)).toBeNull();
  expect(dateText("not a date")).toBe("not a date");
});

test("durations are timecodes, sizes are in the largest whole unit", () => {
  expect(durationText(3_723_000)).toBe("1:02:03");
  expect(durationText(59_999)).toBe("0:59");
  expect(durationText(null)).toBeNull();
  expect(sizeText(999)).toMatch(/^999 bytes$/);
  expect(sizeText(123_456_789)).toMatch(/^123[.,]5 MB$/);
});

test("only a web address becomes a link", () => {
  expect(webAddress("https://media.example.test/watch/1")).toBe("https://media.example.test/watch/1");
  expect(webAddress("http://media.example.test/a")).toBe("http://media.example.test/a");
  for (const value of ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "not a url", null]) {
    expect(webAddress(value)).toBeNull();
  }
});

test("an untitled performance is named by its id", () => {
  expect(performanceTitle({ id: 3, title: null })).toBe("Untitled performance 3");
  expect(performanceTitle({ id: 3, title: "Synthetic Set" })).toBe("Synthetic Set");
});
