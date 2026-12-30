// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import type { LibraryOut } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, choose, click, describedError, field, queryText, render, servePage, settle, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { DRAFT_KEY } from "./draft";
import { POLL_MS, RECOGNISE_DELAY_MS } from "./IngestScreen";
import {
  ingestServer,
  item,
  ITEM_URL,
  library,
  listing,
  PLAYLIST_URL,
  succeeded,
  type IngestServer,
} from "./test-support";

// The Ingest screen's URL half against an in-memory server (ING-1 to ING-5,
// ING-12, ING-13): recognising an address at once, the preview as a job with
// its progress, cancel and failure, an item's details and a playlist's count,
// a live item refused, confirming, and a draft that survives a session that
// ended or a server that did not answer. All data is synthetic.

const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

let server: IngestServer;
let session: ReturnType<typeof mockServer>;

beforeAll(() => servePage(PREFIX));
beforeEach(() => window.sessionStorage.clear());
afterEach(() => unmount());

async function open({ libraries = [library(1)] }: { libraries?: LibraryOut[] } = {}) {
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  server = ingestServer({ libraries, fallback: session.fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Wait, letting timers and fetches run, until `check` holds.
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

function button(name: string): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", name);
}

async function paste(address: string) {
  await type(field("Address"), address);
  await sleep(RECOGNISE_DELAY_MS + 25);
  await settle();
}

async function preview(address = ITEM_URL): Promise<number> {
  await paste(address);
  await click(button("Preview"));
  await until(() => text().includes("Preview address") || text().includes("Queued"));
  return [...server.previews.keys()].at(-1)!;
}

function detailValue(label: string): Element | null {
  const row = [...document.querySelectorAll(".ingest-row")].find((r) => r.querySelector("dt")?.textContent === label);
  return row?.querySelector("dd") ?? null;
}

function detail(label: string): string | undefined {
  return detailValue(label)?.textContent ?? undefined;
}

function inFigures(label: string): boolean {
  return detailValue(label)?.classList.contains("tc") ?? false;
}

test("the screen opens on an address field, with the only library chosen and named, and queues nothing", async () => {
  await open();
  expect(document.querySelector("h1")?.textContent).toBe("Ingest");
  expect(field("Address").value).toBe("");
  expect(text()).toContain("Library: Synthetic Library 1");
  await paste(ITEM_URL);
  expect(server.requests).toEqual(["POST /api/v1/ingest/recognise"]);
  expect(await violations()).toEqual([]);
});

test("a recognised address says which source claims it, what it is and its canonical form (ING-2)", async () => {
  await open();
  await paste(`  ${ITEM_URL}  `);
  expect(text()).toContain("Synthetic Source (fake) recognises a single recording.");
  expect(text()).toContain(`Canonical address: ${ITEM_URL}`);
  await paste(PLAYLIST_URL);
  expect(text()).toContain("recognises a playlist.");
});

test("an unsupported address says which sources there are and what they accept (ING-2)", async () => {
  await open();
  await paste("https://elsewhere.invalid/watch/1");
  expect(text()).toContain("No source recognises this address.");
  expect(text()).toContain("fake (item, playlist, channel)");
  await click(button("Preview"));
  expect(field("Address").getAttribute("aria-invalid")).toBe("true");
  expect(document.activeElement).toBe(field("Address"));
  expect(server.previews.size).toBe(0);
});

test("an empty address is refused on its field", async () => {
  await open();
  await click(button("Preview"));
  expect(field("Address").getAttribute("aria-invalid")).toBe("true");
  expect(text()).toContain("Paste the address of a recording, a playlist or a channel.");
  expect(server.requests).toEqual([]);
});

test("the address field says that the preview comes first, before anything is typed (#616)", async () => {
  await open();
  const hint = document.getElementById(field("Address").getAttribute("aria-describedby")!.split(" ")[0]);
  expect(hint?.textContent).toContain("such as a YouTube video's");
  expect(hint?.textContent).toContain("Preview it first: nothing is added until you confirm.");
});

const CREDIT = "The set takes its performer from the uploader and its date from the day it was published.";

test("the preview is a job with its progress and a link to it, and shows the item once fetched (ING-3)", async () => {
  await open();
  const id = await preview();
  expect(text()).toContain("Queued");
  expect(button("Cancel")).toBeTruthy();
  expect(byText("a", "The preview in Activity").getAttribute("href")).toBe(`${PREFIX}/activity/${id}`);

  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => detail("Title") !== undefined, POLL_MS * 3);
  expect(detail("Title")).toBe("Synthetic Artist - Closing Set");
  expect(detail("Uploader")).toBe("Synthetic Channel");
  expect(detail("Duration")).toBe("0:09");
  // A duration is in the figures face, a name is not (UI-1).
  expect(inFigures("Duration")).toBe(true);
  expect(inFigures("Uploader")).toBe(false);
  expect(detail("Library")).toBe("Synthetic Library 1");
  expect(detail("In this library")).toBe("Not yet");
  // Where its performer and date will come from (PUB-5, #617).
  expect(text()).toContain(CREDIT);
  const thumbnail = document.querySelector<HTMLImageElement>(".ingest-thumbnail")!;
  expect(thumbnail.getAttribute("src")).toBe(`${PREFIX}/api/v1/libraries/1/ingest/previews/${id}/thumbnail`);
  expect(thumbnail.alt).toBe("Thumbnail of Synthetic Artist - Closing Set");
  expect(queryText("button", "Cancel")).toBeUndefined();
  // Nothing is queued until the operator confirms (ING-1).
  expect(server.requests.some((r) => r.endsWith("/confirm"))).toBe(false);
  expect(await violations()).toEqual([]);
});

test("confirming shows the performance and its jobs, with links (ING-12)", async () => {
  await open();
  const id = await preview();
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 3);
  await click(button("Add to Synthetic Library 1"));
  await until(() => text().includes("Added to Synthetic Library 1"));
  expect(byText("a", "Synthetic Artist - Closing Set").getAttribute("href")).toBe(`${PREFIX}/archive/41`);
  expect(byText("a", "Add recording").getAttribute("href")).toBe(`${PREFIX}/activity/900`);
  expect(byText("a", "Follow them in Activity").getAttribute("href")).toBe(`${PREFIX}/activity`);
  // A tracklist is attached apart (#616).
  expect(text()).toContain("To give it chapters from a tracklist of your own, use Attach a tracklist, below.");
  // The draft is done with: the address is cleared, for the next one.
  expect(field("Address").value).toBe("");
  expect(window.sessionStorage.getItem(DRAFT_KEY)).toBeNull();
  expect(await violations()).toEqual([]);
});

test("an item already in the library says so, and adding it again returns it", async () => {
  await open();
  const id = await preview();
  server.finish(id, {
    job: succeeded(id),
    item: item({ in_library: { id: 41, state: "published", title: "Synthetic Artist - Closing Set" } }),
    can_confirm: true,
    reason: null,
  });
  server.added.set(id, {
    library_id: 1,
    performances: [{ performance_id: 41, created: false, jobs: [] }],
    skipped_live_or_upcoming: 0,
  });
  await until(() => detail("In this library") !== undefined, POLL_MS * 3);
  expect(detail("In this library")).toBe("Already, as Synthetic Artist - Closing Set");
  // It has its performer and date already.
  expect(text()).not.toContain(CREDIT);
  await click(button("Add to Synthetic Library 1"));
  await until(() => text().includes("Already in Synthetic Library 1"));
});

test("the preview can be cancelled while it is fetched (ING-3)", async () => {
  await open();
  const id = await preview();
  await click(button("Cancel"));
  expect(server.requests).toContain(`POST /api/v1/jobs/${id}/cancel`);
  await until(() => text().includes("The preview was cancelled."));
  expect(text()).toContain("Cancelled");
  expect(button("Fetch the preview again")).toBeTruthy();
});

// What a screen reader is told when the preview's job ends.
function said(): string {
  return document.querySelector('.ingest-preview > [role="status"]')?.textContent ?? "";
}

test("the button pressed keeps the focus while the source is asked, and the preview's arrival is said (UI-3)", async () => {
  await open();
  await paste(ITEM_URL);
  const pressed = button("Preview");
  pressed.focus();
  await click(pressed);
  await until(() => text().includes("Queued"));
  // Marked as disabled while it asked, never disabled: a disabled button loses the focus.
  expect(pressed.disabled).toBe(false);
  expect(document.activeElement).toBe(pressed);
  expect(said()).toBe("");

  const id = [...server.previews.keys()].at(-1)!;
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => said() !== "", POLL_MS * 3);
  expect(said()).toBe("The preview is ready: Synthetic Artist - Closing Set.");
  // Said, not shown twice, and the focus is where the user left it.
  expect(document.querySelector('.ingest-preview > [role="status"]')?.className).toBe("visually-hidden");
  expect(document.activeElement).toBe(pressed);
  expect(await violations()).toEqual([]);
});

test("a playlist's preview says how many recordings adding it queues (UI-3)", async () => {
  await open();
  const id = await preview(PLAYLIST_URL);
  server.finish(id, { job: succeeded(id), listing: listing(), can_confirm: true, reason: null });
  await until(() => said() !== "", POLL_MS * 3);
  expect(said()).toBe("The preview is ready: adding it queues 1 recording.");
});

test("when Cancel goes away with the focus, the preview's heading takes it (UI-3)", async () => {
  await open();
  await preview();
  button("Cancel").focus();
  await click(button("Cancel"));
  await until(() => text().includes("The preview was cancelled."));
  expect(queryText("button", "Cancel")).toBeUndefined();
  await until(() => document.activeElement === byText("h2", "Preview"));
  expect(said()).toBe("The preview was cancelled.");
});

test("a failed preview is explained as a job's failure is, and can be fetched again (ING-3)", async () => {
  await open();
  const id = await preview();
  server.finish(id, {
    job: {
      ...succeeded(id),
      status: "failed",
      error: {
        code: "fake.unavailable",
        message: "The recording is unavailable.",
        hint: "The recording was removed.",
        retryable: false,
      },
    },
    reason: "The preview could not be fetched.",
  });
  await until(() => text().includes("The recording is unavailable."), POLL_MS * 3);
  const alert = document.querySelector('[role="alert"]')!;
  expect(alert.textContent).toContain("The recording was removed.");
  expect(alert.textContent).toContain("Code: fake.unavailable");
  await click(button("Fetch the preview again"));
  await until(() => server.previews.size === 2);
});

test("a live item is refused with that reason, and cannot be added (ING-5)", async () => {
  await open();
  const id = await preview();
  server.finish(id, {
    job: succeeded(id),
    item: item({ live_status: "live" }),
    can_confirm: false,
    reason: "This is a live stream: it can be added only once it has ended.",
  });
  await until(() => text().includes("Not added: This is a live stream"), POLL_MS * 3);
  expect(button("Add to Synthetic Library 1").disabled).toBe(true);
});

test("a playlist says how many items adding it would queue (ING-4)", async () => {
  await open();
  const id = await preview(PLAYLIST_URL);
  server.finish(id, { job: succeeded(id), listing: listing(), can_confirm: true, reason: null });
  server.added.set(id, {
    library_id: 1,
    performances: [
      { performance_id: 41, created: false, jobs: [] },
      { performance_id: 42, created: true, jobs: [] },
    ],
    skipped_live_or_upcoming: 0,
  });
  await until(() => detail("Adding it queues") !== undefined, POLL_MS * 3);
  expect(detail("Items listed")).toBe("2");
  for (const count of ["Items listed", "Live or upcoming, left out", "In this library already", "Adding it queues"]) {
    expect(inFigures(count), count).toBe(true);
  }
  expect(detail("In this library already")).toBe("1");
  expect(detail("Live or upcoming, left out")).toBe("0");
  expect(detail("Adding it queues")).toBe("1");
  await click(button("Add 1 recording to Synthetic Library 1"));
  await until(() => text().includes("Queued 1 recording for Synthetic Library 1. 1 was in the library already."));
});

test("with two libraries, one must be chosen, and the preview is for it (LIB-4)", async () => {
  await open({ libraries: [library(1), library(2)] });
  await paste(ITEM_URL);
  await click(button("Preview"));
  // UI-3, #521: the message is the select's own, and the select has the focus.
  const picker = document.querySelector<HTMLSelectElement>("#ingest-library")!;
  expect(describedError(picker)).toBe("Choose the library to add it to.");
  expect(document.activeElement).toBe(picker);
  expect(server.previews.size).toBe(0);
  await choose(picker, "2");
  expect(describedError(picker)).toBeNull();
  await click(button("Preview"));
  await until(() => server.previews.size === 1);
  expect([...server.previews.values()][0].library_id).toBe(2);
});

test("the message goes on naming the library the recording went to, when another is chosen for the next one (#513)", async () => {
  await open({ libraries: [library(1), library(2)] });
  const picker = () => document.querySelector<HTMLSelectElement>("#ingest-library")!;
  await choose(picker(), "1");
  const id = await preview();
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 3);
  await click(button("Add to Synthetic Library 1"));
  await until(() => text().includes("Added to Synthetic Library 1"));

  await choose(picker(), "2");
  await settle();
  expect(text()).toContain("Added to Synthetic Library 1: ");
  expect(text()).not.toContain("Added to Synthetic Library 2");
});

test("with no library, the screen says so and where to create one", async () => {
  await open({ libraries: [] });
  expect(text()).toContain("There is no library to add recordings to yet.");
  expect(byText("a", "Create a library").getAttribute("href")).toBe(`${PREFIX}/setup/library`);
  expect(document.querySelector("form.ingest-form")).toBeNull();
});

test("inside Home Assistant, which has no setup wizard, the first library is made in Settings", async () => {
  homeAssistant.inside = true;
  try {
    await open({ libraries: [] });
    expect(byText("a", "Create a library").getAttribute("href")).toBe(`${PREFIX}/settings/libraries/new`);
  } finally {
    homeAssistant.inside = false;
  }
});

test("a server that does not answer keeps the draft on screen (ING-13)", async () => {
  await open();
  const id = await preview();
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 3);
  server.refuse = 0;
  await click(button("Add to Synthetic Library 1"));
  await until(() => text().includes("Nothing was added."));
  expect(text()).toContain("Boardtape did not answer.");
  expect(field("Address").value).toBe(ITEM_URL);
  expect(detail("Title")).toBe("Synthetic Artist - Closing Set");
});

test("a request for the preview's state that fails is asked again, until the preview has run (#507)", async () => {
  await open();
  const id = await preview();
  // The network drops for a moment, and the screen says so.
  server.refuse = 0;
  await until(() => text().includes("The preview could not be read."), POLL_MS * 3);
  expect(text()).toContain("Boardtape did not answer.");
  expect(text()).toContain("Boardtape asks again by itself");
  const asked = server.requests.length;
  await until(() => server.requests.length > asked, POLL_MS * 3);

  // It is back, and the job has finished meanwhile.
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  server.refuse = null;
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 5);
  expect(text()).not.toContain("The preview could not be read.");
  expect(detail("Title")).toBe("Synthetic Artist - Closing Set");
}, 10_000);

test("a cancel that fails is still said while the preview is followed (#507)", async () => {
  await open();
  await preview();
  server.refuse = 500;
  await click(button("Cancel"));
  await until(() => text().includes("could not be cancelled"));
  server.refuse = null;
  // The preview is read again, which does not take the cancel's failure away.
  const asked = server.requests.length;
  await until(() => server.requests.length > asked + 1, POLL_MS * 4);
  expect(text()).toContain("could not be cancelled");
});

test("a session that ended keeps the draft, and signing in again brings it back (ING-13)", async () => {
  await open();
  const id = await preview();
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 3);

  // The session expires; the confirmation is refused, and the shell asks to sign in.
  server.refuse = 401;
  session.state.signedIn = null;
  await click(button("Add to Synthetic Library 1"));
  await until(() => document.querySelector("h1")?.textContent === "Sign in");

  server.refuse = null;
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(button("Sign in"));
  await until(() => document.querySelector("h1")?.textContent === "Ingest");
  expect(field("Address").value).toBe(ITEM_URL);
  await until(() => detail("Title") === "Synthetic Artist - Closing Set");
  await click(button("Add to Synthetic Library 1"));
  await until(() => text().includes("Added to Synthetic Library 1"));
});

test("a draft that cannot be read is no draft", async () => {
  window.sessionStorage.setItem(DRAFT_KEY, "{not json");
  await open();
  expect(field("Address").value).toBe("");
});
