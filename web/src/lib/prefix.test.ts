// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { PREFIX_META, parsePrefix, readPrefix, url } from "./prefix";

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

test("the prefix is the server's meta value, or empty", () => {
  expect(parsePrefix(INGRESS)).toBe(INGRESS);
  expect(parsePrefix("")).toBe("");
  expect(parsePrefix(null)).toBe("");
  expect(parsePrefix(undefined)).toBe("");
});

test.each([
  "//attacker.example",
  "https://attacker.example",
  "/api/hassio_ingress/x/",
  "api/hassio_ingress/x",
  "/a/../b",
  "/a%2fb",
  "/a b",
  "/a?b",
  "/a#b",
])("a prefix of another shape is ignored: %s", (value) => {
  expect(parsePrefix(value)).toBe("");
});

test("readPrefix reads the meta element", () => {
  const doc = {
    querySelector: (selector: string) =>
      selector === `meta[name="${PREFIX_META}"]` ? ({ content: INGRESS } as HTMLMetaElement) : null,
  };
  expect(readPrefix(doc as Pick<Document, "querySelector">)).toBe(INGRESS);
  expect(readPrefix({ querySelector: () => null } as Pick<Document, "querySelector">)).toBe("");
});

test("url puts an app path under the prefix", () => {
  expect(url("/api/v1/system/health", INGRESS)).toBe(`${INGRESS}/api/v1/system/health`);
  expect(url("/api/v1/system/health", "")).toBe("/api/v1/system/health");
  expect(() => url("//attacker.example" as `/${string}`, "")).toThrow();
});

// No root-absolute URL of the UI's own (ADR-0023 decision 8): every string that
// starts with "/" is an argument to url(), or the path of a call to the
// generated API client (api().GET("/api/v1/...")), whose methods accept only
// the schema's paths and put each under the same prefix (src/api/client.ts). A
// literal such as fetch("/api/...") would leave the app inside Home Assistant.
// src/api/schema.d.ts is skipped: generated types, whose keys are those paths.
// So is src/lib/server-paths.ts, which holds the paths on the server's
// filesystem the UI offers (a library's folder) and nothing else: no URL.
// Tests are skipped (.test.ts, and .test.tsx for those that render): they name
// the addresses they expect.
const sources = import.meta.glob<string>(
  ["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!./prefix.ts", "!./server-paths.ts", "!../api/schema.d.ts"],
  { query: "?raw", import: "default", eager: true },
);

const ROOT_ABSOLUTE =
  /(?<!(?:\burl|\.(?:GET|PUT|POST|DELETE|OPTIONS|HEAD|PATCH|TRACE))\(\s*)(["'`])\/(?![/*])/g;

test.each([
  ['fetch("/api/v1/system/health")', 1],
  ["const a = '/x';", 1],
  ["`/x/${id}`", 1],
  ['GET("/api/v1/system/health")', 1],
  ['url("/api/v1/system/health")', 0],
  ['api().GET("/api/v1/system/health")', 0],
  ['client.POST(\n  "/api/v1/jobs",', 0],
  ['"//comment-like"', 0],
])("the scan for root-absolute URLs: %s", (text, count) => {
  expect([...text.matchAll(ROOT_ABSOLUTE)]).toHaveLength(count);
});

test("the UI's sources have no root-absolute URL outside url()", () => {
  expect(Object.keys(sources)).toContain("../App.tsx");
  expect(Object.keys(sources)).not.toContain("./server-paths.ts");
  expect(Object.keys(sources)).toContain("../api/client.ts");
  const offenders = Object.entries(sources).flatMap(([file, text]) =>
    [...text.matchAll(ROOT_ABSOLUTE)].map((m) => {
      const line = text.slice(0, m.index).split("\n").length;
      return `${file}:${line}`;
    }),
  );
  expect(offenders).toEqual([]);
});
