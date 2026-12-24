// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { isDarkBackground, luminance } from "./scheme";

test("a background's luminance is read from each form a browser gives a computed colour in", () => {
  expect(luminance("rgb(255, 255, 255)")).toBeCloseTo(1, 5);
  expect(luminance("rgb(0, 0, 0)")).toBe(0);
  expect(luminance("rgb(250, 250, 250)")).toBeCloseTo(0.956, 3);
  expect(luminance("rgba(17, 17, 17, 0.9)")).toBeCloseTo(0.0056, 4);
  expect(luminance("rgb(17 17 17 / 90%)")).toBeCloseTo(0.0056, 4);
  expect(luminance("color(srgb 1 1 1)")).toBeCloseTo(1, 5);
  expect(luminance("color(srgb-linear 0.5 0.5 0.5)")).toBeCloseTo(0.5, 5);
  expect(luminance("color(xyz-d65 0.2 0.3 0.4)")).toBeCloseTo(0.3, 5);
  expect(luminance("oklch(0.5 0.1 200)")).toBeCloseTo(0.125, 5);
  expect(luminance("oklab(50% 0 0)")).toBeCloseTo(0.125, 5);
  expect(luminance("lab(100 0 0)")).toBeCloseTo(1, 5);
  expect(luminance("lch(none 0 0)")).toBe(0);
});

test("a colour that cannot be read, or is more than half transparent, gives no luminance", () => {
  for (const colour of ["", "#ffffff", "transparent", "hsl(0 0% 50%)", "rgba(0, 0, 0, 0)", "rgb(0 0 0 / 0.4)", "color(rec2020 1 1 1)", "rgb(1, 2)", "color-mix(in srgb, red, blue)"]) {
    expect(luminance(colour), colour).toBeNull();
  }
});

test("Home Assistant's default backgrounds read as light and dark, and an unreadable one as neither", () => {
  expect(isDarkBackground("rgb(250, 250, 250)")).toBe(false);
  expect(isDarkBackground("rgb(17, 17, 17)")).toBe(true);
  // The synthetic themes' backgrounds, and a mid grey either side of the middle.
  expect(isDarkBackground("rgb(251, 247, 239)")).toBe(false);
  expect(isDarkBackground("rgb(20, 17, 12)")).toBe(true);
  expect(isDarkBackground("rgb(117, 117, 117)")).toBe(true);
  expect(isDarkBackground("rgb(119, 119, 119)")).toBe(false);
  expect(isDarkBackground("rgba(0, 0, 0, 0)")).toBeNull();
});
