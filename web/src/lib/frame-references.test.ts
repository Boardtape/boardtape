// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import html from "../../index.html?raw";
import cutOpener from "../../public/cut-opener.js?raw";

// ADR-0023 decision 25: inside Home Assistant the UI shares an origin with
// Home Assistant's page, so it could do anything there. Only
// src/lib/home-assistant.ts, and public/cut-opener.js for the opener cut, may
// name window.top or window.parent; this fails on a reference anywhere else in
// the UI's sources, its tests included, or in index.html.
const ALLOWED = new Set(["./home-assistant.ts", "./frame-references.test.ts"]);

const sources = import.meta.glob<string>(["../**/*.{ts,tsx,js,mjs}", "!../api/schema.d.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
});

// window.top, self.parent, globalThis["top"], frames.parent, window?.top; a
// bare top.x or parent.x (the globals: not a property of something else); and
// destructuring one from a global.
const NAMES = "(?:top|parent)";
const GLOBAL = "(?:window|self|globalThis|frames)";
const FRAME_REFERENCE = new RegExp(
  [
    `\\b${GLOBAL}\\s*(?:\\??\\.\\s*${NAMES}\\b|\\[\\s*["'\`]${NAMES}["'\`]\\s*\\])`,
    `(?<![\\w$.]\\s*)\\b${NAMES}\\s*(?:\\??\\.|\\[)`,
    `\\{[^}]*\\b${NAMES}\\b[^}]*\\}\\s*=\\s*${GLOBAL}\\b`,
  ].join("|"),
  "g",
);

function references(text: string): number[] {
  return [...text.matchAll(FRAME_REFERENCE)].map((m) => text.slice(0, m.index).split("\n").length);
}

test.each([
  ["window.top.location", 1],
  ["window.parent.postMessage(x)", 1],
  ["window\n  .top", 1],
  ["window?.top", 1],
  ["self.parent", 1],
  ["globalThis.top", 1],
  ['window["parent"]', 1],
  ["frames.top", 1],
  ["top.location.hash", 1],
  ["parent.postMessage(m, o)", 1],
  ["const { top } = window;", 1],
  ["const { parent: p } = globalThis;", 1],
  // Not Home Assistant's page.
  ["node.parent.id", 0],
  ["style.top = 0", 0],
  ["{ top: 0, left: 0 }", 0],
  ["window.topmost", 0],
  ["win.parent", 0],
  ["// the top of the page", 0],
])("the scan for references to Home Assistant's page: %s", (text, count) => {
  expect(references(text)).toHaveLength(count);
});

test("only the Home Assistant module names window.top or window.parent", () => {
  expect(Object.keys(sources)).toContain("./home-assistant.ts");
  expect(Object.keys(sources)).toContain("../App.tsx");
  expect(references(sources["./home-assistant.ts"]).length).toBeGreaterThan(0);
  const offenders = Object.entries(sources)
    .filter(([file]) => !ALLOWED.has(file))
    .flatMap(([file, text]) => references(text).map((line) => `${file}:${line}`));
  expect(offenders).toEqual([]);
  expect(references(html)).toEqual([]);
});

test("cut-opener.js cuts the opener on this window and, when framed, on Home Assistant's", () => {
  expect(cutOpener).toMatch(/^window\.opener = null;$/m);
  expect(cutOpener).toMatch(/^ {4}window\.top\.opener = null;$/m);
  // Its only other reference is the check that the page is framed.
  expect(references(cutOpener)).toHaveLength(3);
});
