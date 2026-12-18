// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import html from "../index.html?raw";
import cut from "../public/cut-opener.js?raw";

test("the first script cuts the opener, in <head>, before the app bundle", () => {
  // Case-insensitive, so a <SCRIPT> tag can't slip in ahead of it unseen.
  const scripts = [...html.matchAll(/<script\b[^>]*>/gi)].map((m) => m[0]);
  // Classic, not deferred. Vite writes it as ./cut-opener.js in the build (base
  // "./"), and the server serves it under the request's prefix (ADR-0023).
  expect(scripts[0]).toBe('<script src="/cut-opener.js">');
  expect(html.indexOf(scripts[0])).toBeLessThan(html.toLowerCase().indexOf("</head>"));
  expect(cut).toMatch(/^window\.opener = null;$/m);
});
