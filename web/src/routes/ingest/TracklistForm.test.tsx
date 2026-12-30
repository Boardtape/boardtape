// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import type { LibraryOut } from "../../api/schema";
import { App } from "../../App";
import { HANDOFF_KEY } from "../../lib/handoff";
import { url } from "../../lib/prefix";
import { byText, choose, click, describedError, field, queryText, render, servePage, settle, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { ingestServer, library } from "./test-support";
import { TRACKLIST_DRAFT_KEY } from "./tracklist-draft";
import { IMPORT_POLL_MS, SEARCH_DELAY_MS } from "./TracklistForm";
import { CUE_SHEET, exportOf, IMPORT_JOB, tracklistServer, type TracklistServer } from "./tracklist-test-support";

// The tracklist half of the Ingest screen against an in-memory server (work
// package 5.5; ING-6 to ING-11, ING-13, ARC-4): the bookmarklet's hand-off
// read from the address and cleared from it, each #paste= reason explained,
// a file chosen or text pasted, the preview row by row, a performance picked
// or an address entered when the tracklist names none, the refusals, one
// confirmation, and a draft that survives a session that ended. All data is
// synthetic.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

let server: TracklistServer;
let session: ReturnType<typeof mockServer>;

beforeAll(() => servePage(PREFIX));
beforeEach(() => window.sessionStorage.clear());
afterEach(() => unmount());

async function open({ at = "/ingest", libraries = [library(1)] }: { at?: `/${string}`; libraries?: LibraryOut[] } = {}) {
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  const ingest = ingestServer({ libraries, fallback: session.fetch, prefix: PREFIX });
  server = tracklistServer({ fallback: ingest.fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url(at));
  await render(<App fetch={server.fetch} />);
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(check: () => boolean, within = 3000) {
  const deadline = Date.now() + within;
  while (!check()) {
    if (Date.now() > deadline) throw new Error(`not so within ${within} ms:\n${document.body.textContent}`);
    await sleep(25);
    await settle(1);
  }
}

function text(): string {
  return document.querySelector("main")?.textContent ?? "";
}

function section(): HTMLElement {
  return document.querySelector<HTMLElement>("section.ingest-tracklist")!;
}

function button(name: string | RegExp): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", name);
}

// As the bookmarklet encodes it (clients/bookmarklet/src/handoff.js).
async function payloadOf(doc: unknown): Promise<string> {
  const source = new ReadableStream<BufferSource>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(JSON.stringify(doc)));
      controller.close();
    },
  });
  const reader = source.pipeThrough(new CompressionStream("gzip")).getReader();
  let binary = "";
  for (let next = await reader.read(); !next.done; next = await reader.read()) {
    binary += String.fromCharCode(...next.value);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// The page loaded again in the same tab: what session storage still holds comes back.
async function reload() {
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);
  await settle();
}

const MISMATCH = "This tracklist names a different recording from the performance you chose.";

function cells(): string[][] {
  return [...section().querySelectorAll("tbody tr")].map((tr) =>
    [...tr.querySelectorAll(".data-table-value")].map((td) => td.textContent ?? ""),
  );
}

async function pick(file: File) {
  const input = field("Tracklist file");
  await act(async () => {
    Object.defineProperty(input, "files", { value: [file], configurable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await settle();
}

async function pasteText(value: string) {
  const area = document.getElementById("ingest-tracklist-paste") as HTMLTextAreaElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(area, value);
    area.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await click(button("Read the pasted tracklist"));
}

test("the hand-off is read from the address, cleared from it, and previewed; nothing is sent until the operator confirms", async () => {
  const payload = await payloadOf(exportOf());
  await open({ at: `/ingest#tracklist=${payload}` });
  // ING-6: gone from the address, and from storage once read.
  expect(window.location.hash).toBe("");
  expect(window.location.pathname).toBe(`${PREFIX}/ingest`);
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  expect(window.sessionStorage.getItem(HANDOFF_KEY)).toBeNull();

  // ING-8: the provider, set title, performer, the recording it names, and every row.
  expect(text()).toContain("A tracklist from the bookmarklet.");
  const facts = Object.fromEntries(
    [...section().querySelectorAll(".ingest-row")].map((r) => [r.querySelector("dt")?.textContent, r.querySelector("dd")?.textContent]),
  );
  expect(facts).toMatchObject({
    Provider: "1001tracklists",
    "Set title": "Synthetic Artist - Closing Set",
    Performer: "Synthetic DJ",
    "Recording it names": "https://fake.invalid/item/SyntheticC3",
    Rows: "4",
    Chapters: "2",
  });
  expect(cells()).toEqual([
    ["1", "01", "0:00", "Synthetic One", "First Tune", "Chapter 1", ""],
    ["2", "w/", "None", "Synthetic Two", "Over It", "Merged into chapter 1: played with the row before", ""],
    ["3", "02", "0:04", "Synthetic Three", "<b>Second</b> Tune", "Chapter 2", ""],
    ["4", "03", "None", "Synthetic Four", "Unplaced", "Skipped no timestamp", ""],
  ]);
  // Shown as text, never as markup.
  expect(section().querySelector("b")).toBeNull();
  // ING-9: the recording it names is in the library.
  expect(text()).toContain("It is for Synthetic Artist - Closing Set");

  // ING-11: previewing sent the draft, and queued nothing.
  expect(server.posted.map((p) => p.route)).toEqual(["preview"]);
  expect(await violations()).toEqual([]);

  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => text().includes("Tracklist sent"));
  expect(server.posted.map((p) => p.route)).toEqual(["preview", "submit"]);
  const sent = server.posted[1].body;
  expect(sent.performance_id).toBeNull();
  expect(sent.url).toBeNull();
  expect(JSON.parse(atob(sent.content!))).toEqual(exportOf());
  // ING-12: its import job and the performance.
  await until(() => text().includes("Its chapters are being published again."));
  expect(byText("a", "Import tracklist").getAttribute("href")).toBe(`${PREFIX}/activity/${IMPORT_JOB}`);
  // The words before the job name no state, so they still hold beside "Succeeded".
  expect(text()).toContain("Its job: ");
  expect(text()).not.toContain("is queued");
  expect(byText("a", "Synthetic Artist - Closing Set").getAttribute("href")).toBe(`${PREFIX}/archive/7`);
  // The draft is done with, and a reload cannot bring it back or send it again.
  expect(window.sessionStorage.getItem(TRACKLIST_DRAFT_KEY)).toBeNull();
  expect(window.sessionStorage.getItem(HANDOFF_KEY)).toBeNull();
  const sends = server.posted.length;
  await reload();
  await sleep(50);
  await settle();
  expect(document.querySelector("h1")?.textContent).toBe("Ingest");
  expect(section().querySelector(".ingest-preview")).toBeNull();
  expect(text()).not.toContain("Synthetic One");
  expect(server.posted).toHaveLength(sends);
});

test.each([
  ["popup-blocked", "Your browser blocked the tab the bookmarklet tried to open"],
  ["tab-closed", "The tab the bookmarklet opened was closed before the tracklist could be handed over."],
  ["no-compression", "This browser cannot pack the tracklist small enough to hand it over in the address."],
  ["too-long", "The tracklist is too long to hand over in the address."],
  ["error", "Something went wrong in the bookmarklet as it handed the tracklist over."],
  ["unheard-of", "The bookmarklet could not hand the tracklist over."],
])("#paste=%s is explained, the downloaded file first and the paste box second (ING-7)", async (reason, why) => {
  await open({ at: `/ingest#paste=${reason}` });
  expect(window.location.hash).toBe("");
  const notice = section().querySelector(".ingest-fell-back")!;
  const said = notice.textContent ?? "";
  expect(said).toContain(why);
  expect(said.indexOf("Use the file it downloaded")).toBeGreaterThan(-1);
  expect(said.indexOf("Use the file it downloaded")).toBeLessThan(said.indexOf("paste it in the box below"));
  expect(said.includes("click the bookmarklet again")).toBe(reason === "popup-blocked");
  expect(server.posted).toEqual([]);
});

test("the tracklist has its own area apart from the address, and a file dropped there is read; nothing is sent until the operator confirms (ING-1)", async () => {
  await open();
  const address = document.querySelector<HTMLElement>("section.ingest-url")!;
  const tracklist = section();
  // Two sections, each with its own heading, neither inside the other.
  expect(address.querySelector("h2")?.textContent).toBe("Add from an address");
  expect(tracklist.querySelector("h2")?.textContent).toBe("Attach a tracklist");
  expect(address.contains(tracklist) || tracklist.contains(address)).toBe(false);
  expect(address.contains(field("Address"))).toBe(true);
  expect(tracklist.contains(field("Address"))).toBe(false);
  expect(tracklist.contains(field("Tracklist file"))).toBe(true);
  expect(tracklist.contains(document.getElementById("ingest-tracklist-paste"))).toBe(true);

  // Dragged over, the drop area says so; dropped, the file is read as a picked one is.
  const area = tracklist.querySelector<HTMLElement>(".ingest-drop")!;
  const file = new File([CUE_SHEET], "dropped-sheet.cue", { type: "" });
  const dragged = (type: string) => {
    const event = new Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(event, "dataTransfer", { value: { files: [file], types: ["Files"] } });
    return event;
  };
  await act(async () => {
    area.dispatchEvent(dragged("dragover"));
  });
  expect(area.hasAttribute("data-dragging")).toBe(true);
  await act(async () => {
    area.dispatchEvent(dragged("drop"));
  });
  await settle();
  await until(() => text().includes("dropped-sheet.cue, from a file."));
  expect(area.hasAttribute("data-dragging")).toBe(false);
  expect(server.posted.map((p) => p.route)).toEqual(["preview"]);
  expect(server.posted[0].body).toMatchObject({ filename: "dropped-sheet.cue" });
  expect(await violations()).toEqual([]);
});

test("a file dropped anywhere on the screen is read, as the fall-back's text says; dragged text is left to the browser (ING-7, #510)", async () => {
  await open();
  const area = section().querySelector<HTMLElement>(".ingest-drop")!;
  const address = document.querySelector<HTMLElement>("section.ingest-url")!;
  const file = new File([CUE_SHEET], "dropped-elsewhere.cue", { type: "" });
  const dragged = (type: string, carried: "file" | "text") => {
    const event = new Event(type, { bubbles: true, cancelable: true });
    const dataTransfer = carried === "file" ? { files: [file], types: ["Files"] } : { files: [], types: ["text/plain"] };
    Object.defineProperty(event, "dataTransfer", { value: dataTransfer });
    return event;
  };
  const send = async (target: HTMLElement, event: Event) => {
    await act(async () => {
      target.dispatchEvent(event);
    });
    return event;
  };

  // Text dragged into a field is the browser's to handle: nothing is cancelled, nothing read.
  const overText = await send(field("Address"), dragged("dragover", "text"));
  const droppedText = await send(field("Address"), dragged("drop", "text"));
  expect([overText.defaultPrevented, droppedText.defaultPrevented]).toEqual([false, false]);
  expect(area.hasAttribute("data-dragging")).toBe(false);

  // A file over the other half of the screen: the browser may not open it in place of Boardtape.
  const over = await send(address, dragged("dragover", "file"));
  expect(over.defaultPrevented).toBe(true);
  expect(area.hasAttribute("data-dragging")).toBe(true);
  const dropped = await send(address, dragged("drop", "file"));
  expect(dropped.defaultPrevented).toBe(true);
  await settle();
  await until(() => text().includes("dropped-elsewhere.cue, from a file."));
  expect(area.hasAttribute("data-dragging")).toBe(false);
  expect(server.posted.map((p) => p.route)).toEqual(["preview"]);
  expect(server.posted[0].body).toMatchObject({ filename: "dropped-elsewhere.cue" });
});

test("a hand-off over the parser's limits is refused before anything is shown or sent (ING-6, ING-10)", async () => {
  const tracks = Array.from({ length: 1001 }, (_, i) => ({ number: String(i + 1), title: `Synthetic Tune ${i}` }));
  const payload = await payloadOf(exportOf({ tracks }));
  await open({ at: `/ingest#tracklist=${payload}` });
  await until(() => text().includes("The tracklist from the bookmarklet was not read."));
  expect(text()).toContain("The tracklist has too many rows. It has 1,001 rows, and the limit is 1,000.");
  // It says nothing of the downloaded file but that it may be worth a try.
  expect(text()).toContain("If the bookmarklet downloaded a file as well, try that");
  expect(server.posted).toEqual([]);
});

test("a hand-off cut short on its way is damaged (ING-10)", async () => {
  const payload = await payloadOf(exportOf());
  await open({ at: `/ingest#tracklist=${payload.slice(0, payload.length - 20)}` });
  await until(() => text().includes("The tracklist from the bookmarklet was not read."));
  expect(text()).toContain("The tracklist is damaged: it was cut short or changed on its way here.");
  expect(server.posted).toEqual([]);
});

test("a file that is not a tracklist is refused in words that name both kinds Boardtape reads (ING-10)", async () => {
  await open();
  await pick(new File(["0:00 Synthetic One - First Tune\n"], "notes.txt", { type: "text/plain" }));
  await until(() => text().includes("The tracklist was not read."));
  expect(text()).toContain("This is not a tracklist Boardtape can read.");
  expect(text()).toContain("and a CUE sheet");
  expect(server.posted.map((p) => [p.route, p.body.filename, p.body.media_type])).toEqual([["preview", "notes.txt", "text/plain"]]);
  expect(section().querySelector(".ingest-preview")).toBeNull();
});

test("a file over 2 MiB is refused without being read or sent", async () => {
  await open();
  await pick(new File([new Uint8Array(2 * 1024 * 1024 + 1)], "huge.json", { type: "application/json" }));
  await until(() => text().includes("huge.json was not read."));
  expect(text()).toContain("The tracklist is too large. It is 2,097,153 bytes, and the limit is 2 MiB.");
  expect(server.posted).toEqual([]);
});

test("a CUE sheet that names no recording asks for the performance, and a picked one is sent with it (ING-9, ING-14)", async () => {
  await open();
  await pick(new File([CUE_SHEET], "hand-sheet.cue", { type: "" }));
  await until(() => text().includes("The tracklist does not say which recording it is for."));
  expect(text()).toContain("hand-sheet.cue, from a file.");
  expect(button("Attach the tracklist").disabled).toBe(true);

  // Search the library's performances, and choose one.
  await type(field("Find a performance"), "opening");
  await sleep(SEARCH_DELAY_MS + 25);
  await settle();
  expect(queryText("button", "Choose performance Synthetic Artist - Closing Set")).toBeUndefined();
  await click(button("Choose performance Synthetic Artist - Opening Set"));
  await until(() => text().includes("You chose Synthetic Artist - Opening Set"));
  expect(server.posted.at(-1)?.body.performance_id).toBe(8);
  // It names no recording, so there is nothing to differ from (ING-9).
  expect(text()).not.toContain(MISMATCH);

  await click(button("Attach to Synthetic Artist - Opening Set"));
  await until(() => text().includes("Tracklist sent"));
  expect(server.posted.at(-1)).toMatchObject({ route: "submit", body: { performance_id: 8, filename: "hand-sheet.cue" } });
});

const NO_PERFORMER = "This tracklist names no performer. Unless you have set one yourself, the set is credited to the recording's uploader";

test("a tracklist that names no performer says who the set is credited to, and one that names one does not (PUB-5, #617)", async () => {
  await open();
  await pasteText(JSON.stringify(exportOf({ dj: null })));
  await until(() => text().includes("The rows"));
  expect(section().textContent).toContain("PerformerNot given");
  expect(text()).toContain(NO_PERFORMER);
  expect(await violations()).toEqual([]);

  await click(button("Discard"));
  await pasteText(JSON.stringify(exportOf({ dj: "Synthetic Artist" })));
  await until(() => text().includes("The rows"));
  expect(section().textContent).toContain("PerformerSynthetic Artist");
  expect(text()).not.toContain(NO_PERFORMER);
});

test("the section says before a tracklist is read that it can bring its recording (#616)", async () => {
  await open();
  expect(section().textContent).toContain("give the recording's address, and Boardtape adds it with the tracklist");
});

test("pasted text with an address for its recording adds the recording (ING-9)", async () => {
  await open();
  await pasteText(JSON.stringify(exportOf({ media: [] })));
  await until(() => text().includes("The tracklist does not say which recording it is for."));
  expect(text()).toContain("A tracklist pasted.");
  // What kind of address, with an example (#616).
  const address = field("Or the address of its recording");
  expect(document.getElementById(address.getAttribute("aria-describedby")!)?.textContent).toContain("such as a YouTube video's address");
  await type(address, "https://fake.invalid/item/SyntheticN9");
  await click(button("Use this address"));
  await until(() => text().includes("Attaching the tracklist adds it"));
  expect(server.posted.at(-1)?.body).toMatchObject({ performance_id: null, url: "https://fake.invalid/item/SyntheticN9" });
  expect(button("Add the recording and attach the tracklist").disabled).toBe(false);
});

test("Discard empties the draft and sends nothing", async () => {
  await open();
  await pasteText(JSON.stringify(exportOf()));
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  await click(button("Discard"));
  expect(section().querySelector(".ingest-preview")).toBeNull();
  expect(window.sessionStorage.getItem(TRACKLIST_DRAFT_KEY)).toBeNull();
  expect(server.posted.map((p) => p.route)).toEqual(["preview"]);
  // A reload cannot bring back what was discarded.
  await reload();
  await sleep(50);
  await settle();
  expect(document.querySelector("h1")?.textContent).toBe("Ingest");
  expect(section().querySelector(".ingest-preview")).toBeNull();
  expect(server.posted.map((p) => p.route)).toEqual(["preview"]);
});

test("a discarded hand-off is gone from storage too, so a reload cannot bring it back", async () => {
  const payload = await payloadOf(exportOf());
  await open({ at: `/ingest#tracklist=${payload}` });
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  await click(button("Discard"));
  expect(window.sessionStorage.getItem(HANDOFF_KEY)).toBeNull();
  expect(window.sessionStorage.getItem(TRACKLIST_DRAFT_KEY)).toBeNull();
  await reload();
  await sleep(50);
  await settle();
  expect(section().querySelector(".ingest-preview")).toBeNull();
  expect(text()).not.toContain("A tracklist from the bookmarklet.");
});

test("a server that does not answer the submission keeps the draft on screen (ING-13)", async () => {
  await open();
  await pasteText(JSON.stringify(exportOf()));
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  server.refuseSubmit = 0;
  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => text().includes("The tracklist was not attached."));
  expect(text()).toContain("The tracklist is still here");
  expect(button("Attach to Synthetic Artist - Closing Set").disabled).toBe(false);
});

test("a request for the import's state that gets no answer is asked again, until the import has run (#507)", async () => {
  await open();
  await pasteText(JSON.stringify(exportOf()));
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  // The network drops for a moment: the first two requests for the job fail.
  server.jobUnanswered = 2;
  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => text().includes("Tracklist sent"));
  await until(() => text().includes("Its state could not be read just now"));
  // Asked again after a second, then after two.
  await until(() => text().includes("Its chapters are being published again."), IMPORT_POLL_MS * 5);
  expect(server.jobRequests).toBe(3);
  expect(text()).not.toContain("Its state could not be read just now");
}, 10_000);

test("a session that ended keeps the draft, and signing in again brings it back (ING-13)", async () => {
  const payload = await payloadOf(exportOf());
  await open({ at: `/ingest#tracklist=${payload}` });
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));

  server.refuseSubmit = 401;
  session.state.signedIn = null;
  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => document.querySelector("h1")?.textContent === "Sign in");

  server.refuseSubmit = null;
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(button("Sign in"));
  await until(() => document.querySelector("h1")?.textContent === "Ingest");
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  expect(text()).toContain("A tracklist from the bookmarklet.");
  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => text().includes("Tracklist sent"));
});

test("a hand-off that arrives signed out waits through the sign-in page (ING-6, ING-13)", async () => {
  const payload = await payloadOf(exportOf());
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: null });
  server = tracklistServer({ fallback: ingestServer({ fallback: session.fetch, prefix: PREFIX }).fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url(`/ingest#tracklist=${payload}`));
  // As main.tsx does, before the app renders.
  const { takeHandoff } = await import("../../lib/handoff");
  takeHandoff();
  expect(window.location.hash).toBe("");
  await render(<App fetch={server.fetch} />);
  await until(() => document.querySelector("h1")?.textContent === "Sign in");
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(button("Sign in"));
  await until(() => document.querySelector("h1")?.textContent === "Ingest");
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
});

test("Attach a tracklist opens the screen with the performance chosen, at the screen's own address (ARC-4)", async () => {
  await open({ at: "/ingest/attach/8" });
  await until(() => window.location.pathname === `${PREFIX}/ingest`);
  await pick(new File([JSON.stringify(exportOf())], "SyntheticC3.json", { type: "application/json" }));
  // The performance chosen wins over the recording the tracklist names, and
  // the preview says the two differ, without blocking the confirmation.
  await until(() => text().includes("You chose Synthetic Artist - Opening Set"));
  expect(server.posted.at(-1)?.body).toMatchObject({ performance_id: 8, filename: "SyntheticC3.json" });
  await until(() => text().includes(MISMATCH));
  expect(button("Attach to Synthetic Artist - Opening Set").disabled).toBe(false);
  await click(button("Clear my choice"));
  await until(() => text().includes("It is for Synthetic Artist - Closing Set"));
});

test("with more than one library, the tracklist's library is chosen apart", async () => {
  await open({ libraries: [library(1), library(2)] });
  await pasteText(JSON.stringify(exportOf()));
  expect(text()).toContain("Choose the library it is for.");
  const picker = document.getElementById("ingest-tracklist-library") as HTMLSelectElement;
  expect(describedError(picker)).toBe("Choose the library the tracklist is for.");
  expect(server.posted).toEqual([]);
  await choose(picker, "1");
  expect(describedError(picker)).toBeNull();
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
});

test.each<[string, string, Record<string, unknown>]>([
  ["names the chosen performance's own recording", "/ingest/attach/7", {}],
  ["names a recording in no performance of the library", "/ingest/attach/8", { media: [{ source: "fake", id: "SyntheticZ9" }] }],
  ["names no recording", "/ingest/attach/8", { media: [] }],
])("no warning when the tracklist %s (ING-9)", async (_, at, fields) => {
  await open({ at: at as `/${string}` });
  await until(() => window.location.pathname === `${PREFIX}/ingest`);
  await pasteText(JSON.stringify(exportOf(fields)));
  await until(() => text().includes("You chose "));
  await sleep(50);
  await settle();
  expect(text()).not.toContain(MISMATCH);
  expect(byText<HTMLButtonElement>("button", /^Attach to /).disabled).toBe(false);
});

// SET-2: an export whose first row alone has a time gives one chapter.
function oneTimedRow(): Record<string, unknown> {
  return exportOf({
    tracks: [
      { row: 0, number: "01", artist: "Synthetic One", title: "First Tune", label: null, timestamp: "0:00" },
      ...[1, 2, 3].map((i) => ({ row: i, number: `0${i + 1}`, artist: `Synthetic ${i}`, title: `Untimed ${i}`, label: null, timestamp: null })),
    ],
  });
}

const YOUTUBE_CHAPTERS = { active_chapters: 14, active_tracklist_id: 31, active_origin: "source_chapters", active_provider: "youtube" };
const ASKED = "This tracklist gives 1 chapter; the set's YouTube chapters give 14.";

function submits() {
  return server.posted.filter((p) => p.route === "submit").map((p) => p.body);
}

test("a tracklist with fewer chapters than the set's YouTube chapters says so with both counts, and keeping them sends that answer (SET-2)", async () => {
  await open();
  server.active = YOUTUBE_CHAPTERS;
  await pasteText(JSON.stringify(oneTimedRow()));
  await until(() => text().includes(ASKED));
  const group = document.querySelector<HTMLElement>(".ingest-fewer")!;
  expect(group.getAttribute("role")).toBe("group");
  expect(group.querySelector('[role="status"]')?.textContent).toBe(ASKED);
  expect(text()).toContain("Keep the YouTube chapters, or use this tracklist?");
  // The confirm is the answer: no plain Attach, and no promise of a republish yet.
  expect(queryText("button", "Attach to Synthetic Artist - Closing Set")).toBeUndefined();
  expect(text()).not.toContain("Its chapters are published again with this tracklist.");
  expect(await violations()).toEqual([]);
  // ING-11: nothing sent until the operator answers.
  expect(submits()).toEqual([]);

  await click(button("Keep the YouTube chapters"));
  await until(() => text().includes("Tracklist sent"));
  expect(submits().map((b) => b.fewer_chapters)).toEqual([{ choice: "keep_active", active_tracklist_id: 31 }]);
  await until(() => text().includes("The set's YouTube chapters stay active, and nothing is published again."));
  await until(() => text().includes("Succeeded"));
  expect(text()).not.toContain("Its chapters are being published again.");
  // Announced where the result is.
  expect(document.querySelector('.ingest-added [role="status"]')?.textContent).toContain("stay active");
});

test("using the tracklist instead sends that answer, and its chapters are published again (SET-2)", async () => {
  await open();
  server.active = YOUTUBE_CHAPTERS;
  await pasteText(JSON.stringify(oneTimedRow()));
  await until(() => text().includes(ASKED));
  await click(button("Use this tracklist"));
  await until(() => text().includes("Its chapters are being published again."));
  expect(submits().map((b) => b.fewer_chapters)).toEqual([{ choice: "use_import", active_tracklist_id: 31 }]);
  expect(text()).not.toContain("stay active");
});

test("a tracklist imported before is named as such in the question (SET-2)", async () => {
  await open();
  server.active = { active_chapters: 2, active_tracklist_id: 12, active_origin: "import", active_provider: "1001tracklists" };
  await pasteText(JSON.stringify(oneTimedRow()));
  await until(() => text().includes("This tracklist gives 1 chapter; the tracklist imported before gives 2 chapters."));
  await click(button("Keep the tracklist imported before"));
  await until(() => text().includes("The tracklist imported before stays active"));
  expect(text()).toContain("stored beside it");
});

test("a tracklist with as many chapters is confirmed as before, with no question (SET-2)", async () => {
  await open();
  server.active = { ...YOUTUBE_CHAPTERS, active_chapters: 2 };
  await pasteText(JSON.stringify(exportOf()));
  await until(() => text().includes("Attach to Synthetic Artist - Closing Set"));
  expect(document.querySelector(".ingest-fewer")).toBeNull();
  await click(button("Attach to Synthetic Artist - Closing Set"));
  await until(() => text().includes("Tracklist sent"));
  expect(submits().map((b) => b.fewer_chapters)).toEqual([null]);
});

test("when the active tracklist changed before the confirm, the screen previews again and asks anew (SET-2, ING-11)", async () => {
  await open();
  server.active = YOUTUBE_CHAPTERS;
  await pasteText(JSON.stringify(oneTimedRow()));
  await until(() => text().includes(ASKED));
  // Meanwhile, the set's chapters were read again.
  server.active = { ...YOUTUBE_CHAPTERS, active_chapters: 9, active_tracklist_id: 32 };
  await click(button("Keep the YouTube chapters"));
  await until(() => text().includes("The performance's active tracklist changed since the tracklist was previewed."));
  await until(() => text().includes("This tracklist gives 1 chapter; the set's YouTube chapters give 9."));
  expect(text()).not.toContain("Tracklist sent");
  await click(button("Keep the YouTube chapters"));
  await until(() => text().includes("Tracklist sent"));
  expect(submits().map((b) => b.fewer_chapters?.active_tracklist_id)).toEqual([31, 32]);
});
