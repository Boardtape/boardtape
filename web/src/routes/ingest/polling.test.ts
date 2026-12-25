// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { delayBeforeAsking, oneMore, RETRY_MAX_MS } from "./polling";

test("requests that succeed are a steady second apart", () => {
  expect(delayBeforeAsking(1000, 0)).toBe(1000);
});

test("after each failure in a row the wait doubles, up to a limit", () => {
  expect([1, 2, 3, 4, 5, 6, 40].map((failures) => delayBeforeAsking(1000, failures))).toEqual([
    1000,
    2000,
    4000,
    8000,
    RETRY_MAX_MS,
    RETRY_MAX_MS,
    RETRY_MAX_MS,
  ]);
});

test("failures are counted for one job, and start again for another", () => {
  const twice = oneMore(oneMore(null, 4), 4);
  expect(twice).toEqual({ id: 4, times: 2 });
  expect(oneMore(twice, 5)).toEqual({ id: 5, times: 1 });
});
