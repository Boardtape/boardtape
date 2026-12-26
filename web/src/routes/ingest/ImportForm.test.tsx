// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import type { ImportQueued, ImportReport, ImportRoots } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import type { Fetch } from "../../session/http";
import { byText, choose, click, describedError, field, render, servePage, settle, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { ingestServer, job, library } from "./test-support";

// The local import half of the Ingest screen (work package 6.7, ING-15): the
// import roots are read only when asked for, a scan is the dry run with a
// reason for each skipped file (IMP-2), and importing queues one job per file
// (IMP-3), with nothing queued twice (IMP-5). All data is synthetic.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };
const ROOT = "/import";
const CLOSING = "Synthetic Channel/Synthetic Artist - Closing Set [SyntheticI1].m4a";

interface ImportServer {
  roots: ImportRoots;
  requests: string[];
  bodies: Record<string, unknown>[];
  queued: boolean;
  fetch: Fetch;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function report(queued: boolean, directory = "."): ImportReport {
  return {
    library_id: 1,
    root: ROOT,
    directory,
    accepted: queued
      ? []
      : [
          {
            path: CLOSING,
            source: "youtube",
            source_id: "SyntheticI1",
            title: "Synthetic Artist - Closing Set",
            performer: "Synthetic Channel",
          },
        ],
    skipped: [
      ...(queued
        ? [
            {
              path: CLOSING,
              reason: "queued",
              message: "It is in the library already, and its jobs are still queued or running.",
              performance_id: 41,
            },
          ]
        : []),
      { path: "notes.txt", reason: "unsupported_type", message: "Not an .m4a file.", performance_id: null },
    ],
  };
}

// The import routes over the ingest routes' mock (test-support.ts).
function importServer(roots: ImportRoots, libraries = [library(1)]): ImportServer {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  const ingest = ingestServer({ libraries, fallback: session.fetch, prefix: PREFIX });
  const server: ImportServer = {
    roots,
    requests: [],
    bodies: [],
    queued: false,
    fetch: async (input, init) => {
      const path = new URL(input, "http://mock.test").pathname.slice(PREFIX.length).replace(/^\/+/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      const body = typeof init?.body === "string" && init.body ? (JSON.parse(init.body) as Record<string, unknown>) : {};
      if (path === "api/v1/ingest/import-roots") {
        server.requests.push(`${method} /${path}`);
        return json(200, server.roots);
      }
      const scan = /^api\/v1\/libraries\/(\d+)\/ingest\/imports(\/scan)?$/.exec(path);
      if (!scan) return ingest.fetch(input, init);
      server.requests.push(`${method} /${path}`);
      server.bodies.push(body);
      const directory = String(body.directory ?? ".");
      if (directory === "../outside") {
        const message = "/outside is not a folder inside the import root.";
        return json(422, {
          code: "import.root_invalid",
          message,
          hint: "Give the folder relative to the root, without '..'.",
          retryable: false,
          fields: [{ location: "body", field: "directory", message, code: "import.root_invalid" }],
        });
      }
      if (scan[2]) return json(200, report(server.queued, directory));
      const answer: ImportQueued = server.queued
        ? { report: report(true, directory), queued: [], failed: [] }
        : {
            report: { ...report(false, directory), accepted: report(false).accepted },
            queued: [
              {
                path: CLOSING,
                performance_id: 41,
                job: job(901, { kind: "pipeline.import", performance_id: 41 }),
              },
            ],
            failed: [],
          };
      server.queued = true;
      return json(200, answer);
    },
  };
  return server;
}

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

let server: ImportServer;

beforeAll(() => servePage(PREFIX));
beforeEach(() => window.sessionStorage.clear());
afterEach(() => {
  unmount();
  homeAssistant.inside = false;
});

const sleep = (ms: number) =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });

function section(): string {
  return document.querySelector(".ingest-import")?.textContent ?? "";
}

function button(name: string): HTMLButtonElement {
  return byText<HTMLButtonElement>(".ingest-import button", name);
}

async function open(roots: ImportRoots = { roots: [{ path: ROOT }], hint: null }, libraries = [library(1)]) {
  server = importServer(roots, libraries);
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);
  await settle();
}

async function findRoots() {
  await click(button("Find the import roots"));
  await settle();
}

test("opening Ingest asks nothing about import roots until asked (ING-15)", async () => {
  await open();
  expect(section()).toContain("Import files from a folder");
  expect(section()).toContain("boardtape import-dir");
  expect(section()).not.toContain("share folder");
  expect(server.requests).toEqual([]);
  await findRoots();
  expect(server.requests).toEqual(["GET /api/v1/ingest/import-roots"]);
  expect(section()).toContain(`Import root: ${ROOT}`);
  expect(await violations()).toEqual([]);
});

test("inside Home Assistant, the import section names the share folder and no command (ING-15, HA-2)", async () => {
  homeAssistant.inside = true;
  await open({ roots: [{ path: "/share" }], hint: null });
  expect(section()).toContain("Home Assistant's share folder");
  expect(section()).toContain("Samba share app");
  expect(section()).toContain("Title [id].m4a");
  expect(section()).not.toContain("boardtape import-dir");
  expect(section()).not.toContain("command line");
  await findRoots();
  expect(section()).toContain("Import root: /share");
  expect(await violations()).toEqual([]);
});

test("with no import root, the screen says how to set one up", async () => {
  await open({ roots: [], hint: "Local import is off. Set imports.roots (BOARDTAPE__IMPORTS__ROOTS)." });
  await findRoots();
  expect(section()).toContain("Local import is off. Set imports.roots");
  expect([...document.querySelectorAll(".ingest-import button")].map((b) => b.textContent)).toEqual([]);
});

test("a scan is the dry run: what would be imported, and why the rest is skipped (IMP-2)", async () => {
  await open();
  await findRoots();
  await type(field("Folder"), "Synthetic Channel");
  await click(button("Scan"));
  await settle();
  expect(server.bodies).toEqual([{ root: ROOT, directory: "Synthetic Channel" }]);
  const shown = document.querySelector(".ingest-import-report")!.textContent ?? "";
  expect(shown).toContain(`What importing ${ROOT}/Synthetic Channel would do`);
  expect(shown).toContain("Would import 1 file");
  expect(shown).toContain(`${CLOSING}a new performance, “Synthetic Artist - Closing Set” by Synthetic Channel`);
  expect(shown).toContain("notes.txtNot an .m4a file.");
  expect(server.requests.some((r) => r.endsWith("/ingest/imports"))).toBe(false);
  expect(await violations()).toEqual([]);
});

test("importing queues the files' jobs, and again queues nothing (IMP-3, IMP-5)", async () => {
  await open();
  await findRoots();
  await click(button("Scan"));
  await settle();
  await click(button("Import 1 file into Synthetic Library 1"));
  await settle();
  expect(server.bodies.at(-1)).toEqual({ root: ROOT, directory: "." });
  const queued = document.querySelector(".ingest-import-report")!;
  expect(queued.textContent).toContain("Queued 1 import into Synthetic Library 1");
  expect(byText<HTMLAnchorElement>(".ingest-import-jobs a", "Job 901").getAttribute("href")).toBe(url("/activity/901"));

  await click(button("Scan"));
  await settle();
  const again = document.querySelector(".ingest-import-report")!.textContent ?? "";
  expect(again).toContain("No file would be imported.");
  expect(again).toContain("It is in the library already, and its jobs are still queued or running.");
  expect(again).toContain("Nothing to import.");
});

test("with two libraries, a scan asks for one on its field, and goes there (UI-3, #521)", async () => {
  await open(undefined, [library(1), library(2)]);
  await findRoots();
  await click(button("Scan"));
  const picker = document.querySelector<HTMLSelectElement>("#ingest-import-library")!;
  expect(describedError(picker)).toBe("Choose the library to import into.");
  expect(document.activeElement).toBe(picker);
  expect(server.bodies).toEqual([]);
  await choose(picker, "2");
  expect(describedError(picker)).toBeNull();
  await click(button("Scan"));
  await settle();
  expect(server.requests.at(-1)).toBe("POST /api/v1/libraries/2/ingest/imports/scan");
});

test("a folder outside the root is refused on its field", async () => {
  await open();
  await findRoots();
  await type(field("Folder"), "../outside");
  await click(button("Scan"));
  await settle();
  await sleep(10);
  expect(document.querySelector(".ingest-import")!.textContent).toContain(
    "/outside is not a folder inside the import root.",
  );
  expect(field("Folder").getAttribute("aria-invalid")).toBe("true");
  expect(document.querySelector(".ingest-import-report")).toBeNull();
});
