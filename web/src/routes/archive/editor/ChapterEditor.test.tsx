// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test, vi } from "vitest";

import type { DraftTracklist, EditedRow } from "../../../api/schema";
import { App } from "../../../App";
import { url } from "../../../lib/prefix";
import { readTimecode } from "../../../lib/timecode";
import { byText, click, field, queryText, render, servePage, settle, type, unmount, violations } from "../../../test/dom";
import { mockServer } from "../../../test/mock-server";
import { archiveServer, detail, tracklistContent, type ArchiveServer } from "../test-support";
import { PREVIEW_DELAY_MS } from "./ChapterEditor";

// The chapter editor against an in-memory server (SET-4 to SET-7): the active
// tracklist's rows, each rule marked on its row as the operator types, saving
// refused while a row is invalid, edits kept through a failed save, adding,
// deleting and moving rows, the plan preview from the server, a saved edit,
// the warning on closing the tab with unsaved edits, and the accessibility
// scan. From the performance's page: opening the editor
// and switching the active tracklist (ARC-4).

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };
const PERFORMANCE = 5;
const ACTIVE = 25; // detail(5)'s active tracklist
// detail(5)'s recording is 1:02:03 long.

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../../lib/home-assistant", async (original) => ({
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

const ROWS: [string | null, string | null, string | null][] = [
  ["0:00", "Synthetic Artist B", "First Track"],
  ["4:30", "Synthetic Artist C", "Second Track"],
  [null, "Synthetic Artist D", "No Time"],
];

async function open(
  path: `/${string}` = `/archive/${PERFORMANCE}/editor`,
  content: DraftTracklist = tracklistContent(ROWS),
) {
  session = mockServer({
    prefix: PREFIX,
    administrator: ADMIN,
    signedIn: ADMIN.username,
    homeAssistantUser: homeAssistant.inside ? "Synthetic Person" : null,
  });
  server = archiveServer([], {
    details: [detail(PERFORMANCE)],
    contents: [[ACTIVE, content]],
    // Looked up at each call, so that a test can make the server stop answering.
    fallback: (input, init) => session.fetch(input, init),
    prefix: PREFIX,
  });
  window.history.replaceState(null, "", url(path));
  held = null;
  await render(
    <App
      fetch={async (input, init) => {
        const method = init?.method ?? "GET";
        if (held?.wanted(method, String(input))) await held.until;
        return server.fetch(input, init);
      }}
    />,
  );
}

// A request that gets no answer until the test lets it: for what happens meanwhile.
let held: { wanted(method: string, address: string): boolean; until: Promise<void> } | null = null;

function hold(wanted: (method: string, address: string) => boolean): () => Promise<void> {
  let release = () => {};
  const mine = { wanted, until: new Promise<void>((resolve) => (release = resolve)) };
  held = mine;
  return async () => {
    if (held === mine) held = null;
    release();
    await settle();
  };
}

function input(what: "Timecode" | "Artist" | "Title", row: number): HTMLInputElement {
  const label = byText<HTMLLabelElement>("label", `${what} of row ${row}`);
  return document.getElementById(label.htmlFor) as HTMLInputElement;
}

function values(): string[][] {
  return [...document.querySelectorAll(".editor-rows tbody tr")].map((tr) =>
    [...tr.querySelectorAll("input")].map((i) => i.value),
  );
}

function errorOf(row: number): string | null {
  const timecode = input("Timecode", row);
  const id = timecode.getAttribute("aria-describedby");
  return id ? (document.getElementById(id)?.textContent?.replace(/^Error: /, "") ?? null) : null;
}

function planColumn(): string[] {
  return [...document.querySelectorAll(".editor-rows tbody tr")].map(
    (tr) => tr.querySelectorAll("td")[4]?.querySelector(".data-table-value")?.textContent?.trim() ?? "",
  );
}

function button(name: string): HTMLButtonElement {
  const found = [...document.querySelectorAll("button")].find(
    (b) => b.getAttribute("aria-label") === name || b.textContent?.trim() === name,
  );
  if (!found) throw new Error(`no button ${name}`);
  return found;
}

async function waitForPreview() {
  await new Promise((resolve) => setTimeout(resolve, PREVIEW_DELAY_MS + 50));
  await settle();
}

// Presses Save as a keyboard does: with the focus on it.
async function pressSave() {
  button("Save the edit").focus();
  await click(button("Save the edit"));
}

// #530: the report stands right after the buttons, and Save still has the focus.
function expectReportBesideSave(report: Element | null) {
  const save = button("Save the edit");
  expect(report).not.toBeNull();
  expect(save.closest(".form-actions")?.nextElementSibling?.contains(report)).toBe(true);
  expect(document.activeElement).toBe(save);
}

function saves() {
  return server.posted.filter((p) => p.path.endsWith("/edits"));
}

function previews() {
  return server.posted.filter((p) => p.path.endsWith("/edits/preview"));
}

test("the editor shows the active tracklist as rows of timecode, artist and title, with the plan beside them", async () => {
  await open();
  expect(document.querySelector("h1")?.textContent).toBe("Edit chapters: Synthetic Set 5");
  expect(values()).toEqual([
    ["0:00", "Synthetic Artist B", "First Track"],
    ["4:30", "Synthetic Artist C", "Second Track"],
    ["", "Synthetic Artist D", "No Time"],
  ]);
  expect(planColumn()).toEqual(["Chapter 1 from 0:00", "Chapter 2 from 4:30", "Skipped no timestamp"]);
  expect(queryText(".editor-plan caption", "2 chapters")).toBeDefined();
  expect(previews()).toEqual([]); // the tracklist's own plan came with it
  expect(button("Save the edit").disabled).toBe(true);
  expect(await violations()).toEqual([]);
});

test("a timecode that cannot be read is marked on its row as the operator types", async () => {
  await open();
  await type(input("Timecode", 2), "soon");
  expect(errorOf(2)).toBe("This is not a timecode. Use H:MM:SS, MM:SS or seconds.");
  expect(input("Timecode", 2).getAttribute("aria-invalid")).toBe("true");
  expect(errorOf(1)).toBeNull();
  await type(input("Timecode", 2), "4:31");
  expect(errorOf(2)).toBeNull();
});

test("a timecode beyond the recording's duration is marked on its row", async () => {
  await open();
  await type(input("Timecode", 3), "1:02:03");
  expect(errorOf(3)).toBe("This is not before the end of the recording, at 1:02:03.");
  await type(input("Timecode", 3), "1:02:02");
  expect(errorOf(3)).toBeNull();
});

test("a row out of time order is marked, on the row that goes back in time", async () => {
  await open();
  await type(input("Timecode", 3), "2:00");
  expect(errorOf(3)).toBe("This is earlier than row 2, at 4:30.");
  expect(errorOf(2)).toBeNull();
  expect(await violations()).toEqual([]);
});

test("saving is refused while any row is invalid, and nothing is sent", async () => {
  await open();
  await type(input("Timecode", 2), "soon");
  await pressSave();
  expect(saves()).toEqual([]);
  const summary = document.querySelector(".error-summary");
  expect(summary?.textContent).toContain("The edit was not saved: correct the rows marked first.");
  expect(summary?.textContent).toContain("Row 2: This is not a timecode.");
  expect(summary?.querySelector("a")?.getAttribute("href")).toBe(`#${input("Timecode", 2).id}`);
  expectReportBesideSave(summary);
  expect(values()[1]).toEqual(["soon", "Synthetic Artist C", "Second Track"]);
});

test("rows are added, deleted and moved, and the edit is saved in their new order", async () => {
  await open();
  await click(button("Move row 3 up"));
  expect(values().map((r) => r[2])).toEqual(["First Track", "No Time", "Second Track"]);
  expect(document.activeElement).toBe(button("Move row 2 up"));
  await click(button("Delete row 1"));
  expect(values().map((r) => r[2])).toEqual(["No Time", "Second Track"]);
  await click(button("Add a row"));
  expect(document.activeElement).toBe(input("Timecode", 3));
  await type(input("Timecode", 3), "10:00");
  await type(input("Artist", 3), "Synthetic Artist E");
  await type(input("Title", 3), "Added Track");
  await type(input("Timecode", 1), "0:00");
  await click(button("Save the edit"));

  expect(saves()).toHaveLength(1);
  const sent = saves()[0]!.body as { rows: EditedRow[] };
  expect(sent.rows).toEqual([
    { from_position: 2, timecode: "0:00", artist: "Synthetic Artist D", title: "No Time" },
    { from_position: 1, timecode: "4:30", artist: "Synthetic Artist C", title: "Second Track" },
    { from_position: null, timecode: "10:00", artist: "Synthetic Artist E", title: "Added Track" },
  ]);
  expect(saves()[0]!.path).toBe(`api/v1/performances/${PERFORMANCE}/tracklists/${ACTIVE}/edits`);
});

// A phone's keypad for numbers has no colon on iOS, so no H:MM:SS or MM:SS
// could be typed. No test sees the keypad: this holds what asks for it.
test("a timecode field asks a phone for its full keyboard, which has a colon (SET-4, #522)", async () => {
  await open();
  await click(button("Add a row"));
  for (const row of [1, 4]) {
    expect(input("Timecode", row).type).toBe("text");
    expect(["", "text"]).toContain(input("Timecode", row).getAttribute("inputmode") ?? "");
  }
});

test("editing only a title of a tracklist from a CUE sheet leaves its times as they were (SET-4, SET-5)", async () => {
  // A CUE sheet's times are MM:SS:FF. Read as H:MM:SS, the third is past the
  // end of the recording, and the last cannot be read.
  const content = tracklistContent([
    ["0:00", "Synthetic Artist B", "First Track"],
    ["0:30", "Synthetic Artist C", "Second Track"],
    ["2:00", "Synthetic Artist D", "Third Track"],
    ["2:30.96", "Synthetic Artist E", "Fourth Track"],
  ]);
  ["00:00:00", "00:30:00", "02:00:00", "02:30:72"].forEach((timecode, i) => {
    content.rows[i] = { ...content.rows[i]!, timecode };
  });
  await open(undefined, content);
  expect(values().map((r) => r[0])).toEqual(["00:00:00", "0:30", "2:00", "2:30.96"]);
  await type(input("Title", 2), "Second Track (edited)");
  expect([1, 2, 3, 4].map(errorOf)).toEqual([null, null, null, null]);
  await click(button("Save the edit"));

  expect(saves()).toHaveLength(1);
  const sent = saves()[0]!.body as { rows: EditedRow[] };
  expect(sent.rows.map((r) => readTimecode(r.timecode ?? ""))).toEqual(
    [0, 30_000, 120_000, 150_960].map((ms) => ({ kind: "time", ms })),
  );
});

test("the plan beside the rows is the server's, for the rows as they are now", async () => {
  await open();
  await type(input("Timecode", 3), "4:30");
  expect(document.querySelector(".editor-plan-state")?.textContent).toBe("Updating the plan for your changes.");
  await waitForPreview();
  expect(previews()).toHaveLength(1);
  expect(planColumn()).toEqual(["Chapter 1 from 0:00", "Chapter 2 from 4:30", "Merged into chapter 2: same time as row 2"]);
  expect(document.querySelector(".editor-plan-state")?.textContent).toBe("The plan your edit gives.");
});

test("a problem only the server finds is marked on its row", async () => {
  await open();
  server.previewProblems = [
    { field: "rows.0.timecode", message: "More than 33 rows would share one chapter.", code: "tracklist.group_too_large" },
  ];
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  expect(errorOf(1)).toBe("More than 33 rows would share one chapter.");
  // Once the row changes, the problem the server named for it no longer holds,
  // and saving is not refused for it before the next preview comes.
  server.previewProblems = [];
  await type(input("Timecode", 1), "0:01");
  expect(errorOf(1)).toBeNull();
  await click(button("Save the edit"));
  expect(saves()).toHaveLength(1);
});

test("a failed save keeps every edit, and marks what the server refused on its row", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  server.refuseSave = {
    status: 422,
    body: {
      code: "tracklist.edit_invalid",
      message: "The edit has rows to correct before it can be saved.",
      hint: "Correct the rows marked, then save again.",
      retryable: false,
      fields: [{ location: "body", field: "rows.1.timecode", message: "Refused by the server.", code: "timecode.beyond_end" }],
    },
  };
  await click(button("Save the edit"));
  expect(saves()).toHaveLength(1);
  expect(errorOf(2)).toBe("Refused by the server.");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);

  server.refuseSave = {
    status: 503,
    body: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
  };
  await type(input("Timecode", 2), "4:31");
  await pressSave();
  expect(document.querySelector(".error-summary")?.textContent).toContain("The server is busy. Try again.");
  expectReportBesideSave(document.querySelector(".error-summary"));
  expect(values()).toEqual([
    ["0:00", "Synthetic Artist B", "First Track (edited)"],
    ["4:31", "Synthetic Artist C", "Second Track"],
    ["", "Synthetic Artist D", "No Time"],
  ]);
  expect(button("Save the edit").disabled).toBe(false);
});

test("a saved edit becomes the tracklist the editor starts from, and names its republish", async () => {
  await open();
  await type(input("Title", 2), "Second Track (edited)");
  await pressSave();
  await settle();
  const notice = document.querySelector(".editor-saved");
  expect(notice?.textContent).toContain("Saved. Your edit is now the active tracklist, and the original is kept.");
  expect(notice?.querySelector("a")?.textContent).toMatch(/^job \d+$/);
  expect(document.querySelector(".page-lead")?.textContent).toContain("Editing the tracklist from synthetic-import (Edited)");
  expect(values()[1]).toEqual(["4:30", "Synthetic Artist C", "Second Track (edited)"]);
  // The editor was made again for the edit. Its button has the focus, and so is
  // marked as disabled, not disabled: pressing it again saves nothing.
  expectReportBesideSave(notice);
  expect(button("Save the edit").getAttribute("aria-disabled")).toBe("true");
  await pressSave();
  expect(saves()).toHaveLength(1);
  expect(await violations()).toEqual([]);
});

test("while an edit is saved, and until the editor has moved on to it, the rows cannot be changed (SET-5, #512)", async () => {
  await open();
  await type(input("Title", 2), "Second Track (edited)");
  await waitForPreview();
  const before = values();

  // The save has no answer yet. What is typed now would be lost when the saved edit is loaded.
  const answerTheSave = hold((method, address) => method === "POST" && address.endsWith("/edits"));
  await click(button("Save the edit"));
  expect(saves()).toHaveLength(0);
  const locked = () => [
    ...[...document.querySelectorAll<HTMLInputElement>(".editor-rows input")].map((i) => i.readOnly),
    ...["Move row 2 up", "Move row 1 down", "Delete row 1", "Add a row"].map((name) => button(name).disabled),
  ];
  expect(new Set(locked())).toEqual(new Set([true]));
  expect(document.querySelector(".editor-rows")?.closest("section")?.getAttribute("aria-busy")).toBe("true");
  await type(input("Title", 1), "Typed during the save");
  expect(values()).toEqual(before);

  // Saved: the editor loads the edit it made, and the rows are replaced when it has.
  const answerTheRest = hold((method) => method === "GET");
  await answerTheSave();
  expect(saves()).toHaveLength(1);
  expect(document.querySelector(".editor-saved")?.textContent).toContain("Saved.");
  expect(new Set(locked())).toEqual(new Set([true]));
  await type(input("Title", 1), "Typed while the edit is loaded");
  expect(values()).toEqual(before);

  await answerTheRest();
  expect(document.querySelector(".page-lead")?.textContent).toContain("(Edited)");
  expect(values()).toEqual(before);
  expect(new Set(locked())).toEqual(new Set([false]));
  expect(document.querySelector(".editor-rows")?.closest("section")?.hasAttribute("aria-busy")).toBe(false);

  // From here on, typing is an unsaved edit of the saved one, as before.
  await type(input("Title", 1), "First Track (later)");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (later)"]);
  expect(document.querySelector(".editor-saved")).toBeNull();
  expect(button("Save the edit").disabled).toBe(false);
});

test("a save that fails gives the rows back for editing (SET-5, #512)", async () => {
  await open();
  await type(input("Title", 2), "Second Track (edited)");
  await waitForPreview();
  server.refuse = 503;
  await click(button("Save the edit"));
  expect(document.body.textContent).toContain("The edit was not saved. Your changes are still here.");
  expect(input("Title", 1).readOnly).toBe(false);
  await type(input("Title", 1), "First Track (edited)");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);
});

test("discarding asks first, then puts the rows back as they were saved", async () => {
  await open();
  await click(button("Delete row 2"));
  await click(button("Discard changes"));
  expect(document.querySelector("dialog")?.hasAttribute("open")).toBe(true);
  await click(byText("dialog button", "Discard changes"));
  expect(values().map((r) => r[2])).toEqual(["First Track", "Second Track", "No Time"]);
});

// ---------------------------------------------------------------- leaving with unsaved edits (SET-5, #250)

test("a link asks first while there are unsaved edits, Stay keeps them, and Leave follows it", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await click(byText("a", "Back to the performance"));
  expect(byText("dialog h2", "Leave without saving?").closest("dialog")!.open).toBe(true);
  expect(await violations()).toEqual([]);
  await click(byText("dialog button", "Stay"));
  expect(window.location.pathname).toBe(url(`/archive/${PERFORMANCE}/editor`));
  expect(input("Title", 1).value).toBe("First Track (edited)");
  await click(byText("a", "Back to the performance"));
  await click(byText("dialog button", "Leave"));
  expect(window.location.pathname).toBe(url(`/archive/${PERFORMANCE}`));
});

test("a link does not ask before an edit, or once it is saved", async () => {
  await open();
  await type(input("Title", 2), "Second Track (edited)");
  await click(button("Save the edit"));
  await settle();
  await click(byText("a", "Back to the performance"));
  expect(window.location.pathname).toBe(url(`/archive/${PERFORMANCE}`));
  await open();
  await click(byText("a", "Back to the performance"));
  expect(window.location.pathname).toBe(url(`/archive/${PERFORMANCE}`));
});

// ---------------------------------------------------------------- closing the tab with unsaved edits (SET-5, UI-6)

// Whether closing or reloading the tab now would ask first: a listener that
// cancels the event is what makes the browser ask.
function closingAsks(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

test("closing the tab asks first while there are unsaved edits, and not once they are undone or discarded", async () => {
  await open();
  expect(closingAsks()).toBe(false);
  await type(input("Title", 1), "First Track (edited)");
  expect(closingAsks()).toBe(true);
  await type(input("Title", 1), "First Track");
  expect(closingAsks()).toBe(false);
  await click(button("Delete row 2"));
  expect(closingAsks()).toBe(true);
  await click(button("Discard changes"));
  await click(byText("dialog button", "Discard changes"));
  expect(closingAsks()).toBe(false);
});

test("closing the tab does not ask once the edits are saved", async () => {
  await open();
  await type(input("Title", 2), "Second Track (edited)");
  expect(closingAsks()).toBe(true);
  await click(button("Save the edit"));
  await settle();
  expect(document.querySelector(".editor-saved")).not.toBeNull();
  expect(closingAsks()).toBe(false);
});

test("a failed save keeps the warning, and leaving the editor removes it", async () => {
  await open();
  server.refuseSave = {
    status: 503,
    body: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
  };
  await type(input("Title", 2), "Second Track (edited)");
  await click(button("Save the edit"));
  await settle();
  expect(closingAsks()).toBe(true);
  unmount();
  expect(closingAsks()).toBe(false);
});

// The session ends: the server no longer knows the browser, and refuses.
function endSession() {
  session.state.signedIn = null;
  server.refuse = 401;
}

async function signInAgain() {
  server.refuse = null;
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(button("Sign in"));
  await settle();
}

function heading(): string {
  return [...document.querySelectorAll("h1")].find((h) => !h.closest("[hidden]"))?.textContent ?? "";
}

function alerts(): string {
  return [...document.querySelectorAll('[role="alert"]')]
    .filter((el) => !el.closest("[hidden]"))
    .map((el) => el.textContent?.trim() ?? "")
    .join(" | ");
}

test("a session that ends while chapters are edited keeps the edits through signing in again (SET-5, #505)", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  endSession();
  // The next keystroke asks for the plan, and is refused.
  input("Artist", 2).focus();
  await type(input("Artist", 2), "Synthetic Artist E");
  await waitForPreview();
  expect(heading()).toBe("Sign in");
  expect(alerts()).toContain("Your session has ended.");
  expect(document.activeElement?.textContent).toBe("Sign in");
  expect(document.title).toBe("Sign in - Boardtape");
  // The address is still the editor's: nothing was left. The editor is out of sight.
  expect(window.location.pathname).toBe(url(`/archive/${PERFORMANCE}/editor`));
  expect(input("Artist", 2).closest("[hidden]")).not.toBeNull();
  expect(await violations()).toEqual([]);

  await signInAgain();
  expect(heading()).toBe("Edit chapters: Synthetic Set 5");
  expect(document.querySelector("[hidden] h1")).toBeNull();
  expect(document.activeElement).toBe(input("Artist", 2));
  expect(document.querySelector(".editor-plan-state")?.textContent).toContain("The plan could not be updated.");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);
  expect(values()[1]).toEqual(["4:30", "Synthetic Artist E", "Second Track"]);
  expect(document.title).toBe("Edit chapters: Synthetic Set 5 - Boardtape");

  await click(button("Save the edit"));
  expect(saves()).toHaveLength(1);
  expect((saves()[0]!.body as { rows: EditedRow[] }).rows.map((r) => r.title)).toEqual([
    "First Track (edited)",
    "Second Track",
    "No Time",
  ]);
  await settle();
  expect(document.querySelector(".editor-saved")?.textContent).toContain("Saved.");
});

test("a save refused because the session ended keeps the edits through signing in again (SET-5, #505)", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  endSession();
  await click(button("Save the edit"));
  expect(heading()).toBe("Sign in");
  expect(alerts()).toContain("anything you had not saved still needs saving");

  await signInAgain();
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);
  expect(saves()).toHaveLength(0);
  await click(button("Save the edit"));
  expect(saves()).toHaveLength(1);
});

test("a server that stops answering as the session is checked keeps the edits until it answers again", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  // The save is refused, and the question of who is signed in gets no answer.
  const answer = session.fetch;
  session.fetch = () => Promise.reject(new TypeError("synthetic: no answer"));
  server.refuse = 401;
  await click(button("Save the edit"));
  expect(heading()).toBe("Boardtape is not available");

  session.fetch = answer;
  server.refuse = null;
  await click(button("Try again"));
  expect(heading()).toBe("Edit chapters: Synthetic Set 5");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);
});

test("signing out oneself leaves the editor, as before", async () => {
  await open();
  await click(button("Sign out"));
  expect(heading()).toBe("Sign in");
  expect(window.location.pathname).toBe(url("/sign-in"));
  expect(alerts()).toBe("");
  expect(document.querySelector("[hidden]")).toBeNull();
});

test("someone else signing in after the session ended starts the editor afresh", async () => {
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  endSession();
  await click(button("Save the edit"));
  expect(heading()).toBe("Sign in");

  const other = { username: "synthetic-other", password: "synthetic password 0002" };
  session.state.administrator = other;
  server.refuse = null;
  await type(field("Username"), other.username);
  await type(field("Password"), other.password);
  await click(button("Sign in"));
  await settle();
  expect(heading()).toBe("Edit chapters: Synthetic Set 5");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track"]);
});

test("inside Home Assistant, a save refused because the session ended says so, and keeps the edits (HA-8, #506)", async () => {
  homeAssistant.inside = true;
  await open();
  await type(input("Title", 1), "First Track (edited)");
  await waitForPreview();
  server.refuse = 401;
  await click(button("Save the edit"));
  expect(alerts()).toContain("Your Home Assistant session has ended.");
  expect(button("Reload the page")).toBeDefined();
  expect(heading()).toBe("Edit chapters: Synthetic Set 5");
  expect(values()[0]).toEqual(["0:00", "Synthetic Artist B", "First Track (edited)"]);
  expect(await violations()).toEqual([]);
});

test("a performance with no tracklist has nothing to edit", async () => {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  server = archiveServer([], { details: [detail(6, { tracklists: [] })], fallback: session.fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url("/archive/6/editor"));
  await render(<App fetch={server.fetch} />);
  expect(document.body.textContent).toContain("This performance has no tracklist to edit yet.");
});

// ---------------------------------------------------------------- the performance's page (ARC-4)

test("the performance's page opens the chapter editor", async () => {
  await open(`/archive/${PERFORMANCE}`);
  await click(byText("a", "Edit the chapters"));
  expect(window.location.pathname).toBe(`${PREFIX}/archive/${PERFORMANCE}/editor`);
  expect(document.querySelector("h1")?.textContent).toBe("Edit chapters: Synthetic Set 5");
});

test("the performance's page switches the active tracklist, and says what it queued", async () => {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  const performance = detail(PERFORMANCE);
  performance.tracklists.push({
    ...performance.tracklists[0]!,
    id: 40,
    provider: "youtube",
    origin: "source_chapters",
    is_active: false,
  });
  server = archiveServer([], {
    details: [performance],
    contents: [
      [ACTIVE, tracklistContent(ROWS)],
      [40, tracklistContent(ROWS)],
    ],
    fallback: session.fetch,
    prefix: PREFIX,
  });
  window.history.replaceState(null, "", url(`/archive/${PERFORMANCE}`));
  await render(<App fetch={server.fetch} />);

  await click(button("Make the tracklist from youtube active (Chapters from the source)"));
  await settle();
  expect(server.posted.map((p) => p.path)).toEqual([`api/v1/performances/${PERFORMANCE}/tracklists/40/activate`]);
  const notice = document.querySelector(".archive-notice");
  expect(notice?.textContent).toContain("The tracklist from youtube (Chapters from the source) is active now.");
  expect(notice?.querySelector("a")?.textContent).toMatch(/^job \d+$/);
  // The page reloaded: the chosen one is first and active; the other can be chosen again.
  expect(button("Make the tracklist from synthetic-import active (Imported)")).toBeDefined();
  expect(await violations()).toEqual([]);
});
