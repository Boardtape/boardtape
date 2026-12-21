// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { shownTime } from "./time";

// UI-7: a moment stored in UTC, shown in a zone with that zone named.

test("a moment is written in the zone it is shown in, and names it", () => {
  expect(shownTime("2026-06-01T00:00:00Z", { timeZone: "Asia/Tokyo", locale: "en-GB" })).toEqual({
    utc: "2026-06-01T00:00:00Z",
    text: "1 Jun 2026, 09:00:00",
    zone: "Japan Standard Time (Asia/Tokyo)",
  });
});

test("the zone is named as it is at that moment, in summer and in winter", () => {
  const at = (value: string) => shownTime(value, { timeZone: "America/New_York", locale: "en-GB" });
  expect(at("2026-07-01T12:00:00Z")).toMatchObject({ text: "1 Jul 2026, 08:00:00", zone: "Eastern Daylight Time (America/New_York)" });
  expect(at("2026-01-01T12:00:00Z")).toMatchObject({ text: "1 Jan 2026, 07:00:00", zone: "Eastern Standard Time (America/New_York)" });
});

test("a time on its own, an offset other than UTC's, and milliseconds", () => {
  const shown = shownTime("2026-06-01T09:00:00+09:00", { timeOnly: true, timeZone: "America/New_York", locale: "en-GB" });
  expect(shown).toEqual({ utc: "2026-06-01T00:00:00.000Z", text: "20:00:00", zone: "Eastern Daylight Time (America/New_York)" });
  expect(shownTime(Date.UTC(2026, 5, 1), { timeZone: "UTC", locale: "en-GB" })).toEqual({
    utc: "2026-06-01T00:00:00.000Z",
    text: "1 Jun 2026, 00:00:00",
    zone: "Coordinated Universal Time (UTC)",
  });
});

test("what is not a moment is not shown as one", () => {
  expect(shownTime("not a time")).toBeNull();
});
