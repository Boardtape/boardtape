// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import html from "../index.html?raw";
import cut from "../public/cut-opener.js?raw";

test("the first script cuts the opener, in <head>, before the app bundle", () => {
  const scripts = [...html.matchAll(/<script\b[^>]*>/g)].map((m) => m[0]);
  expect(scripts[0]).toBe('<script src="/cut-opener.js">'); // classic, not deferred
  expect(html.indexOf(scripts[0])).toBeLessThan(html.indexOf("</head>"));
  expect(cut).toMatch(/^window\.opener = null;$/m);
});
