// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import type { LibraryOut } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, choose, click, field, render, servePage, settle, timesWithoutZone, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { POLL_MS, RECOGNISE_DELAY_MS } from "./IngestScreen";
import { CHECK_DELAY_MS } from "./SubscribeForm";
import {
  ingestServer,
  ITEM_URL,
  item,
  library,
  listing,
  PLAYLIST_URL,
  subscriptionOut,
  succeeded,
  TITLE_WORDS,
  type IngestServer,
} from "./test-support";

// Subscribing from a playlist's preview (work package 6.4; ING-4, SUB-1, SUB-2,
// SUB-7): the next three run times of the schedule chosen, the count of what
// subscribing adds now for each backfill choice, new items only by default,
// a cron expression checked on its field, and the subscription once created.
// All data is synthetic.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

let server: IngestServer;

beforeAll(() => servePage(PREFIX));
beforeEach(() => window.sessionStorage.clear());
afterEach(() => unmount());

// Let `ms` pass, with the form's timers run inside act.
const sleep = (ms: number) =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });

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

function libraryPicker(): HTMLSelectElement {
  return document.querySelector<HTMLSelectElement>("#ingest-library")!;
}

function count(): string {
  return document.querySelector(".ingest-count")?.textContent ?? "";
}

function nextRuns(): string[] {
  return [...document.querySelectorAll(".ingest-next-runs time")].map((t) => t.getAttribute("datetime") ?? "");
}

// The bodies the subscribe routes were sent, for the route ending in `route`.
function sent(route: string): Record<string, unknown>[] {
  return server.sent.filter((s) => s.request.endsWith(route)).map((s) => s.body);
}

// Settle after a change, past the form's wait before it asks the server.
async function asked() {
  await sleep(CHECK_DELAY_MS + 25);
  await settle();
}

// The Ingest screen with a playlist's preview ready, and the form open;
// `before` sets the server up first.
// With `libraries`, more than one, the first is chosen.
async function subscribeForm(before: (server: IngestServer) => void = () => {}, libraries?: LibraryOut[]) {
  const address = PLAYLIST_URL;
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  server = ingestServer({ fallback: session.fetch, prefix: PREFIX, ...(libraries ? { libraries } : {}) });
  before(server);
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);
  if (libraries) await choose(libraryPicker(), String(libraries[0].id));
  await type(field("Address"), address);
  await sleep(RECOGNISE_DELAY_MS + 25);
  await settle();
  await click(button("Preview"));
  await until(() => server.previews.size === 1);
  const id = [...server.previews.keys()][0];
  server.finish(id, { job: succeeded(id), listing: listing({ total: 12 }), can_confirm: true, reason: null });
  await until(() => document.querySelector(".ingest-actions") !== null, POLL_MS * 3);
  await click(button("Subscribe"));
  await asked();
  return id;
}

test("a single recording offers no Subscribe", async () => {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  server = ingestServer({ fallback: session.fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);
  await type(field("Address"), ITEM_URL);
  await sleep(RECOGNISE_DELAY_MS + 25);
  await settle();
  await click(button("Preview"));
  await until(() => server.previews.size === 1);
  const id = [...server.previews.keys()][0];
  server.finish(id, { job: succeeded(id), item: item(), can_confirm: true, reason: null });
  await until(() => text().includes("Add to Synthetic Library 1"), POLL_MS * 3);
  expect([...document.querySelectorAll("button")].some((b) => b.textContent === "Subscribe")).toBe(false);
});

test("the form opens on every hour and new items only, shows the next three runs, and adds nothing now (SUB-1, SUB-2)", async () => {
  await subscribeForm();
  expect(field("Every hour").checked).toBe(true);
  expect(field("New items only").checked).toBe(true);
  expect(field("Add every new item").checked).toBe(true);
  expect(nextRuns()).toEqual(["2026-11-01T13:00:00Z", "2026-11-01T14:00:00Z", "2026-11-01T15:00:00Z"]);
  // UI-7: each time names its zone.
  expect(timesWithoutZone(3)).toEqual([]);
  expect(text()).toContain("Next checks");
  expect(count()).toBe("Subscribing adds nothing now: only new items, as they appear.2 recordings in this library already.");
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  expect(sent("/schedule-check").at(-1)).toEqual({ preset: "hourly", timezone });
  expect(sent("/subscription-estimate").at(-1)).toEqual({
    schedule: { preset: "hourly", timezone },
    backfill: "new",
  });
  expect(await violations()).toEqual([]);
});

test("another preset shows its own next three runs (SUB-1)", async () => {
  await subscribeForm();
  await click(field("Every day"));
  await asked();
  expect(nextRuns()).toEqual(["2026-11-02T00:00:00Z", "2026-11-03T00:00:00Z", "2026-11-04T00:00:00Z"]);
  await click(field("Every six hours"));
  await asked();
  expect(nextRuns()).toEqual(["2026-11-01T18:00:00Z", "2026-11-02T00:00:00Z", "2026-11-02T06:00:00Z"]);
});

test("each backfill choice shows what subscribing adds now, before it is confirmed (SUB-2)", async () => {
  await subscribeForm();
  await click(field("Everything"));
  await asked();
  expect(count()).toContain("Subscribing adds 10 recordings now, then each new one.");
  expect(count()).toContain("2 recordings in this library already");

  await click(field("The most recent"));
  expect(field("How many of the newest items").value).toBe("10");
  await asked();
  // The ten newest hold two in the library already.
  expect(count()).toContain("Subscribing adds 8 recordings now, then each new one.");
  await type(field("How many of the newest items"), "3");
  await asked();
  expect(count()).toContain("Subscribing adds 3 recordings now, then each new one.");
  expect(sent("/subscription-estimate").at(-1)).toMatchObject({ backfill: "recent", backfill_count: 3 });

  // A count that is not a whole number is refused on its field when subscribing.
  await type(field("How many of the newest items"), "0");
  await asked();
  await click(button("Subscribe"));
  expect(field("How many of the newest items").getAttribute("aria-invalid")).toBe("true");
  expect(document.activeElement).toBe(field("How many of the newest items"));
  expect(server.subscriptions).toEqual([]);

  await click(field("New items only"));
  await asked();
  expect(count()).toContain("Subscribing adds nothing now");
  expect(await violations()).toEqual([]);
});

test("a title filter is counted and sent (SUB-7)", async () => {
  await subscribeForm();
  await click(field("Everything"));
  await click(field("Only items whose title contains some words"));
  await click(button("Subscribe"));
  expect(field("Words in the title").getAttribute("aria-invalid")).toBe("true");
  await type(field("Words in the title"), TITLE_WORDS);
  await asked();
  expect(count()).toContain("Subscribing adds 5 recordings now");
  expect(count()).toContain("6 left out by the title filter");
  expect(sent("/subscription-estimate").at(-1)).toMatchObject({ title_filter: { text: TITLE_WORDS, mode: "include" } });
});

test("a cron expression shows its next three runs, and one that cannot be read is refused on its field (SUB-1)", async () => {
  await subscribeForm();
  await click(field("On a cron expression"));
  await type(field("Cron expression"), "30 2 * *");
  await asked();
  expect(field("Cron expression").getAttribute("aria-invalid")).toBe("true");
  expect(text()).toContain("The cron expression needs five fields.");
  expect(nextRuns()).toEqual([]);

  await type(field("Cron expression"), "30 2 * * *");
  await asked();
  expect(field("Cron expression").getAttribute("aria-invalid")).not.toBe("true");
  expect(nextRuns()).toEqual(["2026-11-02T02:30:00Z", "2026-11-03T02:30:00Z", "2026-11-04T02:30:00Z"]);
  expect(sent("/schedule-check").at(-1)).toEqual({ cron: "30 2 * * *", timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  expect(await violations()).toEqual([]);
});

test("subscribing creates the subscription, says when it is next checked, and points to Settings (SUB-4)", async () => {
  const id = await subscribeForm();
  await click(field("Every day"));
  await click(field("The most recent"));
  await type(field("How many of the newest items"), "4");
  await asked();
  await click(button("Subscribe"));
  await until(() => text().includes("Subscribed"));
  expect(sent("/subscribe")).toEqual([
    {
      schedule: { preset: "daily", timezone: Intl.DateTimeFormat().resolvedOptions().timeZone },
      backfill: "recent",
      backfill_count: 4,
    },
  ]);
  expect(server.subscriptions).toHaveLength(1);
  expect(server.previews.get(id)?.job.status).toBe("succeeded");
  expect(text()).toContain("Its first check runs now.");
  expect(text()).toContain("Then it is checked every day");
  expect(document.querySelector("main time")?.getAttribute("datetime")).toBe("2026-11-02T00:00:00Z");
  await click(byText("main a", "Manage subscriptions in Settings"));
  expect(window.location.pathname).toBe(url("/settings/subscriptions"));
});

test("the message goes on naming the library that was subscribed, when another is chosen afterwards (#513)", async () => {
  await subscribeForm(() => {}, [library(1), library(2)]);
  await click(button("Subscribe"));
  await until(() => text().includes("Synthetic Library 1 is subscribed to"));

  await choose(libraryPicker(), "2");
  await settle();
  expect(text()).toContain("Synthetic Library 1 is subscribed to");
  expect(text()).not.toContain("Synthetic Library 2 is subscribed to");
});

test("where the listing was cut off, a count that reaches past it says \"or more\" (SUB-2)", async () => {
  await subscribeForm((s) => {
    s.listing = { listed: 5000, inLibrary: [], truncated: true };
  });
  await click(field("Everything"));
  await asked();
  expect(count()).toContain("Subscribing adds 5,000 or more recordings now, then each new one.");
  expect(count()).toContain("it holds more than the 5,000 items counted");
  // The newest ten are all among those counted: exactly ten.
  await click(field("The most recent"));
  await asked();
  expect(count()).toContain("Subscribing adds 10 recordings now, then each new one.");
  await type(field("How many of the newest items"), "5000");
  await asked();
  expect(count()).toContain("Subscribing adds 5,000 recordings now");
});

test("a library already subscribed is told so, with a link to that subscription, before it subscribes", async () => {
  await subscribeForm((s) => {
    s.subscriptions.push(subscriptionOut({ id: 74 }));
  });
  expect(count()).toBe("This library is already subscribed to this playlist: see the subscription in Settings.");
  const link = byText<HTMLAnchorElement>(".ingest-count a", "see the subscription in Settings");
  expect(link.getAttribute("href")).toBe(url("/settings/subscriptions/74"));
  await click(link);
  expect(window.location.pathname).toBe(url("/settings/subscriptions/74"));
  expect(document.querySelector("h1")?.textContent).toBe("Settings");
});

test("subscribing again is refused, saying so and linking to the subscription (SUB-4)", async () => {
  await subscribeForm();
  // Subscribed elsewhere since the form was opened.
  server.subscriptions.push(subscriptionOut({ id: 75 }));
  await click(button("Subscribe"));
  await until(() => document.querySelector('.ingest-subscribe [role="alert"]') !== null);
  const alert = document.querySelector('.ingest-subscribe [role="alert"]')!;
  expect(alert.textContent).toContain("This library is already subscribed to this playlist.");
  expect(alert.textContent).toContain("Nothing was changed.");
  expect(alert.querySelector("a")?.getAttribute("href")).toBe(url("/settings/subscriptions/75"));
  expect(server.subscriptions.map((s) => s.id)).toEqual([75]);
  expect(await violations()).toEqual([]);
});

test("Cancel closes the form and stores nothing", async () => {
  await subscribeForm();
  await click(button("Cancel"));
  expect(document.querySelector(".ingest-subscribe")).toBeNull();
  expect(server.subscriptions).toEqual([]);
  expect(sent("/subscribe")).toEqual([]);
});
