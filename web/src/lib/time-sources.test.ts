// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

// UI-7: every screen shows a time through components/Time.tsx, which names
// its zone on hover. This finds any other way of writing a time in the UI's
// source: a <time> element, a formatter asked for the time of day or a zone,
// or Date's own ways of writing itself. The screens' tests then check, with
// timesWithoutZone, that each time they show names its zone.

// Where each kind may appear, and why.
const ALLOWED: Record<string, string[]> = {
  // The shared component, and its pure part.
  "<time": ["components/Time.tsx"],
  "time of day or zone": ["lib/time.ts"],
  // A calendar date ("2026-06-01", a performance's date) is not a moment: it
  // has no zone to name, and is written in UTC so no zone moves its day.
  dateStyle: ["lib/time.ts", "routes/archive/performances.ts"],
};

const PATTERNS: [kind: string, pattern: RegExp][] = [
  ["<time", /<time\b/],
  ["time of day or zone", /\b(timeStyle|timeZoneName|hour|minute)\s*:/],
  ["dateStyle", /\bdateStyle\s*:/],
  ["Date writes itself", /\.(toLocaleTimeString|toLocaleDateString|toTimeString|toDateString|toUTCString)\(/],
  ["Date writes itself", /\bDate\([^)]*\)\.toLocaleString\(/],
];

// The UI's sources, by their path below src/, without tests, test helpers
// and the generated API types.
const sources = import.meta.glob<string>(
  ["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../test/**", "!../api/schema.d.ts"],
  { query: "?raw", import: "default", eager: true },
);

// A glob's key is relative to this folder: "./time.ts", "../routes/...".
const below = (key: string) => (key.startsWith("./") ? `lib/${key.slice(2)}` : key.replace(/^\.\.\//, ""));

test("no screen writes a time except through the shared component", () => {
  const files = Object.keys(sources).map(below);
  expect(files).toContain("routes/activity/ActivityScreen.tsx");
  const found: string[] = [];
  for (const [path, text] of Object.entries(sources)) {
    const file = below(path);
    text
      .split("\n")
      .forEach((line: string, i: number) => {
        if (line.trimStart().startsWith("//")) return;
        for (const [kind, pattern] of PATTERNS) {
          if (pattern.test(line) && !(ALLOWED[kind] ?? []).includes(file)) found.push(`${file}:${i + 1}: ${kind}`);
        }
      });
  }
  expect(found).toEqual([]);
});

test("the scan finds what it looks for", () => {
  const hits = (line: string) => PATTERNS.filter(([, p]) => p.test(line)).map(([kind]) => kind);
  expect(hits('<time dateTime="x">')).toEqual(["<time"]);
  expect(hits('new Intl.DateTimeFormat(undefined, { timeStyle: "short" })')).toEqual(["time of day or zone"]);
  expect(hits("new Date(ms).toLocaleString()")).toEqual(["Date writes itself"]);
  expect(hits("when.toLocaleTimeString()")).toEqual(["Date writes itself"]);
  expect(hits('count.toLocaleString("en-GB")')).toEqual([]);
});
