// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, expect, test } from "vitest";

import type { JobSummary, SubscriptionOut } from "../../../api/schema";
import { App } from "../../../App";
import { url } from "../../../lib/prefix";
import { byText, click, render, servePage, settle, unmount, violations } from "../../../test/dom";
import { mockServer } from "../../../test/mock-server";
import type { Fetch } from "../../../session/http";
import { job } from "../../ingest/test-support";
import { POLL_MS } from "./SubscriptionsView";

// The Archive's Subscriptions tab (CFG-1, SUB-4, SUB-5) against an in-memory
// server: each with its schedule, its last check and that
// check's counts, its next check or Paused, and a mark when its last three
// checks failed; run now, pause, resume, and delete after a confirmation that
// says what is kept. All data is synthetic.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

function finished(id: number, fields: Partial<JobSummary> = {}): JobSummary {
  return job(id, {
    kind: "subscription.discover",
    status: "succeeded",
    attempts: 1,
    started_at: "2026-11-01T11:00:01Z",
    finished_at: "2026-11-01T11:00:05Z",
    ...fields,
  });
}

function playlist(): SubscriptionOut {
  return {
    id: 7,
    library_id: 1,
    source: { id: 3, plugin: "fake", name: "Synthetic Source" },
    kind: "playlist",
    external_id: "synthetic-playlist",
    url: "https://fake.invalid/playlist/synthetic-playlist",
    title: "Synthetic Playlist",
    backfill: "recent",
    backfill_count: 4,
    title_filter: { text: "closing set", mode: "include" },
    paused: false,
    schedule: { preset: "hourly", cron: "0 * * * *", timezone: "UTC", upcoming: ["2026-11-01T13:00:00Z"] },
    next_run_at: "2026-11-01T13:00:00Z",
    last_run: {
      job: finished(61, { subscription_id: 7 }),
      counts: { found: 5, queued: 2, skipped: 3, in_library: 1, live_or_upcoming: 1, filtered: 1, before_backfill: 0 },
    },
    active_run: null,
    needs_attention: false,
    created_at: "2026-10-30T12:00:00Z",
  };
}

function channel(): SubscriptionOut {
  return {
    ...playlist(),
    id: 8,
    library_id: 2,
    kind: "channel",
    external_id: "synthetic-channel",
    url: "https://fake.invalid/channel/synthetic-channel",
    title: null,
    backfill: "new",
    backfill_count: null,
    title_filter: null,
    paused: true,
    schedule: { preset: null, cron: "30 2 * * *", timezone: "Europe/London", upcoming: ["2026-11-02T02:30:00Z"] },
    next_run_at: null,
    last_run: {
      job: finished(62, {
        subscription_id: 8,
        status: "failed",
        error: { code: "source.unavailable", message: "The source did not answer.", hint: null, retryable: true },
      }),
      counts: null,
    },
    needs_attention: true,
  };
}

interface Server {
  fetch: Fetch;
  rows: SubscriptionOut[];
  requests: string[];
}

function subscriptionServer(fallback: Fetch, rows: SubscriptionOut[]): Server {
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const server: Server = {
    rows,
    requests: [],
    fetch: async (input, init) => {
      const path = new URL(input, "http://mock.test").pathname.slice(PREFIX.length).replace(/^\/+/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      if (!path.startsWith("api/v1/subscriptions")) return fallback(input, init);
      server.requests.push(`${method} /${path}`);
      if (method === "GET" && path === "api/v1/subscriptions") return json(200, { items: server.rows, next_cursor: null });
      const one = /^api\/v1\/subscriptions\/(\d+)(?:\/(pause|resume|run))?$/.exec(path);
      const index = one ? server.rows.findIndex((s) => s.id === Number(one[1])) : -1;
      if (!one || index < 0) {
        return json(404, { code: "http.not_found", message: "There is no subscription.", hint: null, retryable: false, fields: [] });
      }
      const row = server.rows[index];
      if (method === "DELETE") {
        server.rows.splice(index, 1);
        return new Response(null, { status: 204 });
      }
      if (one[2] === "pause") server.rows[index] = { ...row, paused: true, next_run_at: null };
      if (one[2] === "resume") server.rows[index] = { ...row, paused: false, next_run_at: row.schedule!.upcoming[0] };
      if (one[2] === "run") {
        server.rows[index] = { ...row, active_run: job(63, { kind: "subscription.discover", subscription_id: row.id }) };
      }
      return json(one[2] === "run" ? 202 : 200, server.rows[index]);
    },
  };
  return server;
}

let server: Server;

async function open(
  rows: SubscriptionOut[] = [playlist(), channel()],
  libraries = ["Synthetic Library 1", "Synthetic Library 2"],
  at: `/${string}` = "/archive/subscriptions",
) {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username, libraries });
  server = subscriptionServer(session.fetch, rows);
  window.history.replaceState(null, "", url(at));
  await render(<App fetch={server.fetch} />);
  await settle();
}

const sleep = (ms: number) =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });

async function until(check: () => boolean, within = 3000) {
  const deadline = Date.now() + within;
  while (!check()) {
    if (Date.now() > deadline) throw new Error(`not so within ${within} ms:\n${document.body.textContent}`);
    await sleep(25);
  }
}

function row(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>("main tbody tr")].find((r) =>
    r.querySelector(".settings-name")?.textContent === name,
  );
  if (!found) throw new Error(`no row ${name}:\n${document.body.textContent}`);
  return found;
}

function cell(name: string, header: string): string {
  const headers = [...document.querySelectorAll("main thead th")].map((th) => th.textContent);
  const td = row(name).querySelectorAll("td")[headers.indexOf(header)];
  return td?.querySelector(".data-table-value")?.textContent ?? "";
}

function button(name: string): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", name);
}

function labelled(label: string): HTMLButtonElement {
  const found = document.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
  if (!found) throw new Error(`no button ${label}`);
  return found;
}

function status(): string {
  return document.querySelector(".settings-said")?.textContent ?? "";
}

test("the Archive lists each subscription with its schedule, its last and next checks, and what needs attention (SUB-5)", async () => {
  await open();
  expect(document.querySelector("h1")?.textContent).toBe("Archive");
  expect(document.querySelector("h2")?.textContent).toBe("Subscriptions");
  expect(server.requests).toEqual(["GET /api/v1/subscriptions"]);

  expect(cell("Synthetic Playlist", "Subscription")).toContain("https://fake.invalid/playlist/synthetic-playlist");
  expect(cell("Synthetic Playlist", "Subscription")).toContain("Library: Synthetic Library 1");
  expect(cell("Synthetic Playlist", "Subscription")).toContain('The most recent 4 at first. Only titles containing "closing set".');
  expect(cell("Synthetic Playlist", "Schedule")).toBe("Every hour (UTC)");
  expect(cell("Synthetic Playlist", "Last check")).toContain("Succeeded");
  expect(cell("Synthetic Playlist", "Last check")).toContain("Found 5, queued 2, skipped 3");
  expect(cell("Synthetic Playlist", "Last check")).toContain("Added 2 recordings.");
  expect(row("Synthetic Playlist").querySelector('.settings-cell time')?.getAttribute("datetime")).toBe("2026-11-01T11:00:05Z");
  expect(row("Synthetic Playlist").querySelectorAll("time")[1]?.getAttribute("datetime")).toBe("2026-11-01T13:00:00Z");
  expect(cell("Synthetic Playlist", "Subscription")).not.toContain("Needs attention");

  // No title: its kind and its id at the source name it.
  expect(cell("Channel synthetic-channel", "Subscription")).toContain("Library: Synthetic Library 2");
  expect(cell("Channel synthetic-channel", "Subscription")).toContain("Needs attention Its last three checks failed.");
  expect(cell("Channel synthetic-channel", "Schedule")).toBe("On the cron expression 30 2 * * * (Europe/London)");
  expect(cell("Channel synthetic-channel", "Last check")).toContain("Failed");
  expect(cell("Channel synthetic-channel", "Last check")).toContain("The source did not answer.");
  expect(cell("Channel synthetic-channel", "Next check")).toBe("Paused");
  expect(labelled("Resume Channel synthetic-channel")).toBeTruthy();
  expect(await violations()).toEqual([]);
});

test("the Archive's tabs lead from the recordings to the subscriptions and back, and say which is open (CFG-1)", async () => {
  await open(undefined, undefined, "/archive");
  const tabs = () =>
    [...document.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Archive sections"] a')].map((a) => [
      a.textContent,
      a.getAttribute("href"),
      a.getAttribute("aria-current"),
    ]);
  const screen = () => document.querySelector('nav[aria-label="Screens"] [aria-current="page"]')?.textContent;
  expect(tabs()).toEqual([
    ["Recordings", url("/archive"), "page"],
    ["Subscriptions", url("/archive/subscriptions"), null],
  ]);
  expect(document.title).toBe("Archive - Boardtape");

  await click(byText("nav a", "Subscriptions"));
  await settle();
  expect(window.location.pathname).toBe(url("/archive/subscriptions"));
  expect(row("Synthetic Playlist")).toBeTruthy();
  expect(tabs().map((tab) => tab[2])).toEqual([null, "page"]);
  expect(screen()).toBe("Archive");
  expect(document.title).toBe("Subscriptions - Archive - Boardtape");
  // The tab is announced, not the page's heading, which has not changed (UI-3).
  expect(document.activeElement).toBe(document.querySelector("h2"));

  await click(byText("nav a", "Recordings"));
  await settle();
  expect(window.location.pathname).toBe(url("/archive"));
  expect(document.querySelector("h2")).toBeNull();
  expect(tabs().map((tab) => tab[2])).toEqual(["page", null]);
  expect(document.activeElement).toBe(document.querySelector("h1"));
});

test("a subscription's own address marks it, as the Add screen links to it", async () => {
  await open(undefined, undefined, "/archive/subscriptions/8");
  expect(document.querySelector("h1")?.textContent).toBe("Archive");
  const current = document.querySelector('[aria-current="true"]');
  expect(current?.id).toBe("subscription-8");
  expect(current?.textContent).toContain("The subscription linked to");
  expect(cell("Synthetic Playlist", "Subscription")).not.toContain("The subscription linked to");
  expect(await violations()).toEqual([]);
});

test("an address naming a subscription that is gone says so, and lists the rest", async () => {
  await open(undefined, undefined, "/archive/subscriptions/99");
  expect(document.querySelector("main")?.textContent).toContain("There is no subscription 99. It may have been deleted.");
  expect(row("Synthetic Playlist")).toBeTruthy();
  expect(document.querySelector('[aria-current="true"]')).toBeNull();
});

test("with one library, the library is not repeated on each subscription", async () => {
  await open([playlist()], ["Synthetic Library 1"]);
  expect(cell("Synthetic Playlist", "Subscription")).not.toContain("Library:");
});

test("with none, it says how to subscribe", async () => {
  await open([]);
  expect(document.querySelector("main")?.textContent).toContain(
    "No subscriptions yet. Paste a playlist or a channel on the Add screen, and choose Subscribe.",
  );
  await click(byText("main a", "Add screen"));
  expect(window.location.pathname).toBe(url("/add"));
});

test("a subscription is paused and resumed, and its next check follows (SUB-4)", async () => {
  await open();
  await click(labelled("Pause Synthetic Playlist"));
  await until(() => cell("Synthetic Playlist", "Next check") === "Paused");
  expect(status()).toBe("Paused Synthetic Playlist.");
  expect(server.requests).toContain("POST /api/v1/subscriptions/7/pause");

  await click(labelled("Resume Synthetic Playlist"));
  await until(() => cell("Synthetic Playlist", "Next check") !== "Paused");
  expect(status()).toBe("Resumed Synthetic Playlist.");
  expect(row("Synthetic Playlist").querySelectorAll("time")[1]?.getAttribute("datetime")).toBe("2026-11-01T13:00:00Z");
  expect(labelled("Pause Synthetic Playlist")).toBeTruthy();
});

test("run now starts a check, shown until it ends, and the list is read again meanwhile (SUB-4, SUB-5)", async () => {
  await open();
  await click(labelled("Run Synthetic Playlist now"));
  expect(server.requests).toContain("POST /api/v1/subscriptions/7/run");
  await until(() => cell("Synthetic Playlist", "Last check").includes("Checking now"));
  expect(status()).toBe("Checking Synthetic Playlist now.");
  expect(labelled("Run Synthetic Playlist now").disabled).toBe(true);
  // The check ends; the next read shows it as the last check.
  const index = server.rows.findIndex((s) => s.id === 7);
  server.rows[index] = {
    ...server.rows[index],
    active_run: null,
    last_run: { job: finished(63, { subscription_id: 7, finished_at: "2026-11-01T12:30:00Z" }), counts: null },
  };
  await until(() => !cell("Synthetic Playlist", "Last check").includes("Checking now"), POLL_MS * 2);
  expect(row("Synthetic Playlist").querySelector(".settings-cell time")?.getAttribute("datetime")).toBe("2026-11-01T12:30:00Z");
  expect(labelled("Run Synthetic Playlist now").disabled).toBe(false);
});

test("delete asks first, says what is kept, and Cancel keeps the subscription (SUB-4, UI-6)", async () => {
  await open();
  await click(labelled("Delete Synthetic Playlist"));
  const dialog = document.querySelector<HTMLDialogElement>("dialog.confirm-dialog")!;
  expect(dialog.open).toBe(true);
  expect(dialog.textContent).toContain("Delete this subscription?");
  expect(dialog.textContent).toContain("Synthetic Playlist will no longer be checked");
  expect(dialog.textContent).toContain("Untouched: the recordings it added, and their files, stay in the library.");
  expect(await violations()).toEqual([]);
  await click(button("Cancel"));
  expect(dialog.open).toBe(false);
  expect(server.requests.filter((r) => r.startsWith("DELETE"))).toEqual([]);

  await click(labelled("Delete Synthetic Playlist"));
  await click(button("Delete subscription"));
  await until(() => !document.querySelector("main tbody")?.textContent?.includes("Synthetic Playlist"));
  expect(server.requests).toContain("DELETE /api/v1/subscriptions/7");
  expect(status()).toBe("Deleted Synthetic Playlist. The recordings it added stay in the archive.");
  expect(row("Channel synthetic-channel")).toBeTruthy();
});

test("a refused change says why, and keeps the list", async () => {
  await open();
  server.rows.splice(0, 1);
  await click(labelled("Pause Synthetic Playlist"));
  await until(() => document.querySelector('[role="alert"]') !== null);
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Synthetic Playlist could not be changed.");
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("There is no subscription.");
});
