// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, expect, test, vi } from "vitest";

import type { LibraryOut, PerformanceDetail, PerformanceSummary } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, choose, click, field, queryText, render, servePage, settle, timesWithoutZone, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { SEARCH_DELAY_MS } from "./ArchiveScreen";
import { archiveServer, detail, library, performance, type ArchiveServer } from "./test-support";

// The Archive screen against an in-memory server (ARC-1 to ARC-3, ARC-5,
// ARC-6): the list with its search, filters and paging, the empty archive,
// a performance's read-only page with its problems, and the accessibility
// scan of each.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

let server: ArchiveServer;
let session: ReturnType<typeof mockServer>;

beforeAll(() => servePage(PREFIX));
afterEach(() => {
  unmount();
  homeAssistant.inside = false;
});

interface Options {
  performances?: PerformanceSummary[];
  details?: PerformanceDetail[];
  libraries?: LibraryOut[];
  // Every performance route answers this status from the start.
  refuse?: number;
  // A player, of the plugin named.
  player?: string;
}

async function open(path: `/${string}`, { performances = [], refuse, player, ...rest }: Options = {}) {
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  if (player) session.state.instances.push({ id: 1, kind: "player", plugin: player, name: "Synthetic Player", config: {} });
  server = archiveServer(performances, { ...rest, fallback: session.fetch, prefix: PREFIX });
  server.refuse = refuse ?? null;
  window.history.replaceState(null, "", url(path));
  await render(<App fetch={server.fetch} />);
}

function rows(): string[][] {
  return [...document.querySelectorAll(".archive-list tbody tr")].map((tr) =>
    [...tr.querySelectorAll("td .data-table-value, td.data-table-empty")].map((td) => td.textContent?.trim() ?? ""),
  );
}

function listRequests(): string[] {
  return server.requests.filter((r) => r.startsWith("GET /api/v1/performances?"));
}

function checkbox(label: string): HTMLInputElement {
  return byText<HTMLLabelElement>(".archive-check", label).querySelector("input")!;
}

async function waitForSearch() {
  await new Promise((resolve) => setTimeout(resolve, SEARCH_DELAY_MS + 50));
  await settle();
}

test("the list shows each performance's title, performer, date, duration, state and library, newest first", async () => {
  await open("/archive", {
    performances: [
      performance(1),
      performance(2, {
        title: null,
        performer: null,
        performed_on: null,
        duration_ms: null,
        state: "needs_attention",
        attention: { job_id: 77, kind: "pipeline.download", status: "failed" },
      }),
    ],
  });

  expect(listRequests()).toEqual(["GET /api/v1/performances?limit=50"]);
  expect(rows().map((r) => r.slice(0, 6))).toEqual([
    ["Untitled performance 2", "Not known", "Not known", "Not known", "Needs attentionDownload failed: job 77", "Synthetic Library 1"],
    ["Synthetic Set 1", "Synthetic Artist A", expect.stringContaining("2026"), "1:02:03", "Published", "Synthetic Library 1"],
  ]);
  // Timecodes use the mono face with tabular numerals (ARC-6).
  const duration = [...document.querySelectorAll(".archive-list tbody tr")][1].querySelectorAll("td")[3];
  expect(duration.classList.contains("tc")).toBe(true);
  // PIPE-1: needs attention names the failed step and links to its job.
  const job = byText<HTMLAnchorElement>(".archive-list a", "job 77");
  expect(job.getAttribute("href")).toBe(url("/activity/77"));
  // The title opens the performance's own page.
  expect(byText<HTMLAnchorElement>(".archive-list a", "Synthetic Set 1").getAttribute("href")).toBe(url("/archive/1"));
  // UI-7: each time names its zone.
  expect(timesWithoutZone(2)).toEqual([]);
  expect(await violations()).toEqual([]);
});

test("a performance held by a cancel names the step as cancelled, in the list and on its page (PIPE-1)", async () => {
  await open("/archive", {
    performances: [
      performance(3, {
        state: "needs_attention",
        attention: { job_id: 91, kind: "pipeline.download", status: "cancelled" },
      }),
    ],
  });
  expect(rows()[0][4]).toBe("Needs attentionDownload was cancelled: job 91");
  expect(byText<HTMLAnchorElement>(".archive-list a", "job 91").getAttribute("href")).toBe(url("/activity/91"));

  await open("/archive/3", {
    details: [
      detail(3, {
        state: "needs_attention",
        attention: { job_id: 91, kind: "pipeline.download", status: "cancelled" },
      }),
    ],
  });
  const note = document.querySelector(".archive-performance .archive-state-note")!;
  expect(note.textContent).toBe("Download was cancelled. See job 91 to retry it.");
  expect(byText<HTMLAnchorElement>("a", "job 91").getAttribute("href")).toBe(url("/activity/91"));
  expect(await violations()).toEqual([]);
});

test("a long title is shown in full, to wrap rather than be cut (ARC-6)", async () => {
  const title = `Synthetic ${"Very Long ".repeat(30)}Set`;
  await open("/archive", { performances: [performance(1, { title })] });
  expect(byText(".archive-list a", title).textContent).toBe(title);
});

// The empty archive's steps, by their links.
function steps(): [string, string | null][] {
  return [...document.querySelectorAll(".first-steps-list a")].map((a) => [a.textContent ?? "", a.getAttribute("href")]);
}

test("an empty archive offers Ingest (ARC-2)", async () => {
  await open("/archive");
  const empty = document.querySelector(".archive-empty")!;
  expect(empty.textContent).toContain("The archive is empty.");
  expect(steps()).toEqual([
    ["Add a recording", url("/ingest")],
    ["Connect Music Assistant", url("/settings/players")],
  ]);
  expect(empty.textContent).toContain("Optional: to listen to your recordings there.");
  expect(document.querySelector('[role="search"]')).toBeNull();
  expect(document.querySelector(".archive-list table")).toBeNull();
  expect(queryText("button", "Show deleted performances")).toBeUndefined();
  expect(await violations()).toEqual([]);
  await click(byText("a", "Add a recording"));
  expect(window.location.pathname).toBe(url("/ingest"));
});

test.each([
  ["outside Home Assistant", false, "/setup/library"],
  ["inside Home Assistant", true, "/settings/libraries/new"],
] as const)("%s, an empty archive with no library starts with creating one", async (_where, inside, address) => {
  homeAssistant.inside = inside;
  await open("/archive", { libraries: [] });
  expect(steps()).toEqual([
    ["Create a library", url(address)],
    ["Add a recording", url("/ingest")],
    ["Connect Music Assistant", url("/settings/players")],
  ]);
  expect(document.querySelector(".archive-empty-import")).not.toBeNull();
  expect(await violations()).toEqual([]);
});

test("an empty archive with a player does not ask for one", async () => {
  await open("/archive", { player: "webhook" });
  expect(steps().map(([text]) => text)).toEqual(["Add a recording"]);
});

test("an archive with a set and no player says how to listen in Music Assistant", async () => {
  await open("/archive", { performances: [performance(1)] });
  const line = document.querySelector(".first-steps-player")!;
  expect(line.textContent).toBe("To listen in Music Assistant, connect it under Settings, Players.");
  expect(line.querySelector("a")!.getAttribute("href")).toBe(url("/settings/players"));
  expect(await violations()).toEqual([]);

  unmount();
  await open("/archive", { performances: [performance(1)], player: "music_assistant" });
  expect(rows()).toHaveLength(1);
  expect(document.querySelector(".first-steps-player")).toBeNull();
});

test("an archive whose performances are all deleted still leads to them", async () => {
  await open("/archive", { performances: [performance(1, { state: "deleted" })] });
  expect(steps().map(([text]) => text)).toContain("Add a recording");

  await click(byText("button", "Show deleted performances"));
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 1"]);
  expect(checkbox("Deleted").checked).toBe(true);
  expect(document.activeElement).toBe(document.querySelector(".archive-list"));

  // The filters stay once they are open, so clearing them is not a dead end.
  await click(byText("button", "Clear the search and filters"));
  expect(checkbox("Deleted").checked).toBe(false);
  expect(steps().map(([text]) => text)).toContain("Add a recording");
});

test("an empty archive explains import-dir (ARC-2)", async () => {
  await open("/archive");
  const sentence = document.querySelector(".archive-empty-import")!;
  expect(sentence.textContent).toContain("boardtape import-dir");
  expect(sentence.textContent).toContain("Title [id].m4a");
  expect(sentence.textContent).toContain("import root");
  expect(await violations()).toEqual([]);
});

test("inside Home Assistant, an empty archive names the share folder and no command (ARC-2, HA-2)", async () => {
  homeAssistant.inside = true;
  await open("/archive");
  const sentence = document.querySelector(".archive-empty-import")!.textContent ?? "";
  expect(sentence).toContain("Title [id].m4a");
  expect(sentence).toContain("Home Assistant's share folder");
  expect(sentence).toContain("Samba share app");
  expect(sentence).toContain("import them on the Ingest screen");
  expect(sentence).not.toContain("boardtape");
  expect(sentence).not.toContain("import-dir");
  expect(sentence).not.toContain("import root");
  expect(await violations()).toEqual([]);
});

test("the state filter asks the server, and deleted performances are shown only when chosen", async () => {
  await open("/archive", {
    performances: [performance(1), performance(2, { state: "queued" }), performance(3, { state: "deleted" })],
  });
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2", "Synthetic Set 1"]);

  await click(checkbox("Queued"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&state=queued");
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2"]);

  await click(checkbox("Deleted"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&state=queued&state=deleted");
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 3", "Synthetic Set 2"]);

  await click(checkbox("Queued"));
  await click(checkbox("Deleted"));
  await click(checkbox("Downloading"));
  expect(rows()).toEqual([["No performances match these filters."]]);

  await click(byText("button", "Clear the search and filters"));
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2", "Synthetic Set 1"]);
  expect(queryText("button", "Clear the search and filters")).toBeUndefined();
});

test("the search waits for typing to pause, and Enter searches at once", async () => {
  await open("/archive", {
    performances: [
      performance(1, { title: "Sunrise Synthetic Session" }),
      performance(2, { performer: "DJ Sunrise Synthetic" }),
      performance(3, { title: "Evening Synthetic Session" }),
    ],
  });
  const search = document.getElementById("archive-search") as HTMLInputElement;

  await type(search, "sun");
  await type(search, "sunrise");
  await settle();
  expect(listRequests()).toEqual(["GET /api/v1/performances?limit=50"]);
  await waitForSearch();
  expect(listRequests()).toEqual(["GET /api/v1/performances?limit=50", "GET /api/v1/performances?limit=50&q=sunrise"]);
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2", "Sunrise Synthetic Session"]);

  await type(search, "evening");
  await act(async () => search.form!.requestSubmit());
  await settle();
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&q=evening");
  expect(rows().map((r) => r[0])).toEqual(["Evening Synthetic Session"]);
  // The pause after typing asks for nothing more.
  await waitForSearch();
  expect(listRequests().filter((r) => r.endsWith("q=evening"))).toHaveLength(1);
});

test("with one library there is no library filter; with more, it filters (LIB-4)", async () => {
  await open("/archive", { performances: [performance(1)] });
  expect(document.getElementById("archive-library")).toBeNull();

  await open("/archive", {
    libraries: [library(1), library(2)],
    performances: [performance(1), performance(2, { library: { id: 2, name: "Synthetic Library 2" } })],
  });
  const select = document.getElementById("archive-library") as HTMLSelectElement;
  expect([...select.options].map((o) => o.textContent)).toEqual(["All libraries", "Synthetic Library 1", "Synthetic Library 2"]);
  await choose(select, "2");
  await settle();
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&library_id=2");
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2"]);
});

test("the list pages: more performances come after the first fifty", async () => {
  await open("/archive", { performances: Array.from({ length: 60 }, (_, i) => performance(i + 1)) });
  expect(rows()).toHaveLength(50);
  expect(rows()[0][0]).toBe("Synthetic Set 60");

  await click(byText("button", "Show more performances"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&cursor=50");
  expect(rows()).toHaveLength(60);
  expect(rows().at(-1)![0]).toBe("Synthetic Set 1");
  expect(queryText("button", "Show more performances")).toBeUndefined();
});

test("the list can be sorted by the date performed, with the undated last, and the search, filters and paging keep it", async () => {
  await open("/archive", {
    performances: [
      performance(1, { performed_on: "2026-06-01" }),
      performance(2, { performed_on: null, title: "Undated Synthetic Set" }),
      performance(3, { performed_on: "2026-03-01" }),
      ...Array.from({ length: 50 }, (_, i) => performance(10 + i, { performed_on: "2025-01-01", state: "queued" })),
    ],
  });
  const caption = () => document.querySelector(".archive-list caption")?.textContent;
  const sort = document.getElementById("archive-sort") as HTMLSelectElement;
  // Date added stays the default, and is not named in the request.
  expect(sort.value).toBe("added");
  expect(caption()).toBe("Performances, newest added first");
  expect(listRequests()).toEqual(["GET /api/v1/performances?limit=50"]);

  await choose(sort, "performed");
  await settle();
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&sort=performed");
  expect(caption()).toBe("Performances, newest performed first, then those with no date");
  expect(rows().slice(0, 2).map((r) => r[0])).toEqual(["Synthetic Set 1", "Synthetic Set 3"]);

  // The next page is asked for in the same order, and ends with the undated.
  await click(byText("button", "Show more performances"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&cursor=50&sort=performed");
  expect(rows().at(-1)![0]).toBe("Undated Synthetic Set");

  await click(checkbox("Queued"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&state=queued&sort=performed");
  // Clearing the filters keeps the order: it is not a filter.
  await click(byText("button", "Clear the search and filters"));
  expect(sort.value).toBe("performed");
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50&sort=performed");
  expect(await violations()).toEqual([]);

  await choose(sort, "added");
  await settle();
  expect(listRequests().at(-1)).toBe("GET /api/v1/performances?limit=50");
});

test("a list the server refuses for a signed-out session asks for the session again", async () => {
  await open("/archive", { performances: [performance(1)] });
  const before = session.requests.filter((r) => r === "GET api/v1/auth/session").length;
  server.refuse = 401;
  session.state.signedIn = null;
  await click(checkbox("Queued"));
  expect(session.requests.filter((r) => r === "GET api/v1/auth/session").length).toBe(before + 1);
});

test("a list refused because the session ended is asked for again once signed in (#505)", async () => {
  await open("/archive", { performances: [performance(1), performance(2, { state: "queued" })] });
  server.refuse = 401;
  session.state.signedIn = null;
  await click(checkbox("Queued"));
  expect(byText("h1", "Sign in")).toBeDefined();
  expect(window.location.pathname).toBe(url("/archive"));

  server.refuse = null;
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(byText("button", "Sign in"));
  await settle();
  expect(queryText("h1", "Sign in")).toBeUndefined();
  expect(checkbox("Queued").checked).toBe(true);
  expect(rows().map((r) => r[0])).toEqual(["Synthetic Set 2"]);
});

test("inside Home Assistant, an archive refused because the session ended says so and offers to reload (HA-8, #506)", async () => {
  homeAssistant.inside = true;
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, homeAssistantUser: "Synthetic Person" });
  server = archiveServer([performance(1)], { fallback: session.fetch, prefix: PREFIX });
  server.refuse = 401;
  window.history.replaceState(null, "", url("/archive"));
  await render(<App fetch={server.fetch} />);
  const alert = document.querySelector('[role="alert"]');
  expect(alert?.textContent).toContain("Your Home Assistant session has ended.");
  expect(byText("button", "Reload the page")).toBeDefined();
  expect(await violations()).toEqual([]);
});

test("a list that fails to load says so", async () => {
  await open("/archive", { refuse: 500 });
  expect(rows()[0][0]).toContain("The archive could not be loaded. Refused.");
});

// ------------------------------------------------------------------ one performance

test("a performance's page shows its metadata, source, tracklists, chapter plan, publication and jobs (ARC-3)", async () => {
  await open("/archive/5", { performances: [performance(5)], details: [detail(5)] });

  expect(document.querySelector("h1")?.textContent).toBe("Synthetic Set 5");
  expect(document.title).toBe("Synthetic Set 5 - Boardtape");
  expect(server.requests).toContain("GET /api/v1/performances/5");
  const text = document.querySelector(".archive-performance")!.textContent!;
  for (const expected of [
    "Synthetic Artist A",
    "1:02:03",
    "Synthetic Library 1",
    "synthetic (item)",
    "synthetic-item-5",
    "Downloaded",
    "synthetic-import",
    "First Track",
    "Synthetic Artist D - No Time: no timestamp",
    "Synthetic Artist A/2026-06-01 Synthetic Set/Synthetic Artist A - Synthetic Set.m4a",
    "Unchanged",
    "123.5 MB",
    "Synthetic Player",
    "Delivered",
  ]) {
    expect(text).toContain(expected);
  }
  // The latest jobs name each job's kind in words.
  const jobs = document.querySelector('[aria-labelledby="archive-jobs"]')!.textContent;
  expect(jobs).toContain("Publish");
  expect(jobs).not.toContain("pipeline.publish");
  // The source link is the stored address, opened apart from Boardtape.
  const source = byText<HTMLAnchorElement>("a", "https://media.example.test/watch/5");
  expect(source.getAttribute("href")).toBe("https://media.example.test/watch/5");
  expect(source.getAttribute("rel")).toBe("noopener noreferrer");
  // Chapter start times are timecodes in tabular numerals.
  const start = byText("td", /1:01:01/);
  expect(start.classList.contains("tc")).toBe(true);
  // Nothing is wrong, so nothing asks for attention.
  expect(document.querySelector(".archive-problems")).toBeNull();
  expect(byText<HTMLAnchorElement>("a", "Job 301").getAttribute("href")).toBe(url("/activity/301"));
  expect(await violations()).toEqual([]);

  await click(byText("a", "Back to the Archive"));
  expect(window.location.pathname).toBe(url("/archive"));
  expect(rows()[0][0]).toBe("Synthetic Set 5");
});

test("each tracklist is shown with its provider, when it was imported, its row count and whether it is timed (SET-1)", async () => {
  const base = detail(5);
  const [imported] = base.tracklists;
  const pasted = {
    ...imported,
    id: 99,
    provider: "synthetic-paste",
    origin: "import" as const,
    is_active: false,
    row_count: 12,
    timed_rows: 0,
    timed: false,
    created_at: new Date(Date.parse(imported.created_at) + 3_600_000).toISOString(),
  };
  await open("/archive/5", { performances: [performance(5)], details: [detail(5, { tracklists: [imported, pasted] })] });
  const table = document.querySelector('[aria-labelledby="archive-tracklists"] table')!;
  const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent?.trim());
  const cellsOf = (tr: Element) =>
    Object.fromEntries([...tr.querySelectorAll("td")].map((td, i) => [headers[i], td.querySelector(".data-table-value")?.textContent?.trim()]));
  const [first, second] = [...table.querySelectorAll("tbody tr")].map(cellsOf);
  expect(first).toMatchObject({ Provider: "synthetic-import", Rows: "3", Timed: "3 of 3" });
  expect(second).toMatchObject({ Provider: "synthetic-paste", Rows: "12", Timed: "0 of 12" });
  const imports = [...table.querySelectorAll("tbody tr")].map((tr) => Date.parse(tr.querySelector("time")?.dateTime ?? ""));
  expect(imports).toEqual([Date.parse(imported.created_at), Date.parse(pasted.created_at)]);
  expect(timesWithoutZone(2)).toEqual([]);
});

test("a long path in the library is shown in full, in the style that wraps it anywhere (ARC-6)", async () => {
  const long = `Synthetic Artist A/${"Very Long Folder Name/".repeat(12)}${"Synthetic".repeat(20)}.m4a`;
  const base = detail(5);
  const files = base.publication!.files.map((f) => ({ ...f, key: long }));
  await open("/archive/5", {
    performances: [performance(5)],
    details: [detail(5, { publication: { ...base.publication!, files } })],
  });
  const shown = [...document.querySelectorAll(".archive-path")].find((el) => el.textContent?.startsWith("Synthetic Artist A/Very"));
  expect(shown?.textContent).toBe(long);
});

test("the five problems of ARC-5 are each named, with what they concern and their own next step", async () => {
  await open("/archive/5", {
    details: [
      detail(5, {
        state: "needs_attention",
        attention: { job_id: 88, kind: "pipeline.render", status: "failed" },
        problems: [
          { code: "files_missing", items: ["Synthetic Artist A/a.cue"], message: null },
          { code: "files_changed", items: ["Synthetic Artist A/cover.jpg"], message: null },
          { code: "path_conflict", items: ["Synthetic Artist A/b.m4a"], message: null },
          { code: "storage_unreachable", items: ["Synthetic Storage"], message: "The folder is not mounted." },
          { code: "notification_failed", items: ["Synthetic Player"], message: "The player refused the request." },
          { code: "synthetic_future_problem", items: [], message: null },
        ],
      }),
    ],
  });

  const problems = [...document.querySelectorAll(".archive-problem")];
  expect(problems.map((p) => p.querySelector("h3")?.textContent)).toEqual([
    "Missing files",
    "Changed files",
    "Path conflict",
    "Storage unreachable",
    "Notification failed",
    // A problem this version does not know is shown as it came.
    "synthetic_future_problem",
  ]);
  const nextSteps = problems.slice(0, 5).map((p) => p.querySelector("p")?.textContent);
  expect(new Set(nextSteps).size).toBe(5);
  expect(problems[0].textContent).toContain("Synthetic Artist A/a.cue");
  expect(problems[3].textContent).toContain("The folder is not mounted.");
  expect(problems[4].textContent).toContain("Synthetic Player");
  // PIPE-1: the failed step and its job.
  expect(byText<HTMLAnchorElement>("a", "job 88").getAttribute("href")).toBe(url("/activity/88"));
  expect(document.querySelector(".archive-performance .archive-state-note")!.textContent).toBe(
    "Make files failed. See job 88 for why, and to retry it.",
  );
  expect(await violations()).toEqual([]);
});

test("a performance not yet published says what it has not got", async () => {
  await open("/archive/6", {
    details: [
      detail(6, {
        state: "queued",
        title: null,
        recordings: [],
        tracklists: [],
        chapter_plan: {
          available: false,
          reason: "No tracklist is active.",
          tracklist_id: null,
          duration_ms: null,
          chapters: [],
          skipped: [],
        },
        publication: null,
        jobs: [],
      }),
    ],
  });
  expect(document.querySelector("h1")?.textContent).toBe("Untitled performance 6");
  const text = document.querySelector(".archive-performance")!.textContent!;
  for (const expected of ["No recording yet.", "No tracklist yet.", "No chapters. No tracklist is active.", "Not published yet.", "No jobs yet."]) {
    expect(text).toContain(expected);
  }
  expect(await violations()).toEqual([]);
});

test("a stored source address that is not a web address is shown, never linked", async () => {
  const base = detail(7);
  await open("/archive/7", {
    details: [detail(7, { recordings: [{ ...base.recordings[0], source_url: "javascript:alert(1)" }] })],
  });
  expect(queryText("a", "javascript:alert(1)")).toBeUndefined();
  expect(document.querySelector(".archive-performance")!.textContent).toContain("javascript:alert(1)");
});

test("a performance that does not exist says so, with the way back", async () => {
  await open("/archive/404");
  expect(document.querySelector("h1")?.textContent).toBe("Performance not found");
  expect(document.querySelector(".archive-performance")!.textContent).toContain("There is no performance 404.");
  expect(byText<HTMLAnchorElement>("a", "Back to the Archive").getAttribute("href")).toBe(url("/archive"));
  expect(await violations()).toEqual([]);
});

test("a performance that fails to load can be tried again", async () => {
  await open("/archive/8", { details: [detail(8)], refuse: 500 });
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("The performance could not be loaded. Refused.");
  expect(await violations()).toEqual([]);
  server.refuse = null;
  await click(byText("button", "Try again"));
  expect(document.querySelector("h1")?.textContent).toBe("Synthetic Set 8");
});

test("a tracklist with one timed row of 16 says so, not that it is timed (#450)", async () => {
  const base = detail(5);
  const [imported] = base.tracklists;
  const partly = { ...imported, row_count: 16, timed_rows: 1, timed: true };
  await open("/archive/5", { performances: [performance(5)], details: [detail(5, { tracklists: [partly] })] });
  const table = document.querySelector('[aria-labelledby="archive-tracklists"] table')!;
  const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent?.trim());
  const cells = [...table.querySelectorAll("tbody tr td")].map((td) => td.querySelector(".data-table-value")?.textContent?.trim());
  expect(cells[headers.indexOf("Timed")]).toBe("1 of 16");
});
