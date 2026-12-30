// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, choose, click, queryText, render, servePage, settle, timesWithoutZone, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { StreamEnvironmentContext } from "./environment";
import { WATCH_EVERY_MS } from "./stream";
import { at, FakeStreamEnvironment, job, jobServer, type JobServer } from "./test-support";

// The Activity screen against an in-memory server and a stream the test drives
// (ACT-1 to ACT-6): the snapshot after `ready`, live updates without a reload,
// the stale state when the stream drops, a fresh snapshot on reconnecting with
// no duplicate rows, the end of it all on 401, the filters, a job's own view,
// Retry and Cancel, and the accessibility scan of each state.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

let env: FakeStreamEnvironment;
let server: JobServer;
let session: ReturnType<typeof mockServer>;

beforeAll(() => servePage(PREFIX));

beforeEach(() => {
  env = new FakeStreamEnvironment();
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
});

afterEach(() => unmount());

async function open(
  path: `/${string}`,
  jobs = [job(1, { status: "succeeded", finished_at: job(1).updated_at })],
  titles: [number, string | null][] = [],
) {
  server = jobServer(jobs, session.fetch, PREFIX);
  server.titles = new Map(titles);
  window.history.replaceState(null, "", url(path));
  const environment = () => env;
  await render(
    <StreamEnvironmentContext.Provider value={environment}>
      <App fetch={server.fetch} />
    </StreamEnvironmentContext.Provider>,
  );
}

// The stream says ready, and the screen fetches its snapshot.
async function ready() {
  env.latest.ready();
  await settle();
}

function rows(): string[][] {
  return [...document.querySelectorAll(".activity-list tbody tr")].map((tr) =>
    [...tr.querySelectorAll("td .data-table-value")].map((td) => td.textContent?.trim() ?? ""),
  );
}

function rowOf(id: number): string[] {
  const row = rows().find((cells) => cells[0] === `Job ${id}`);
  if (!row) throw new Error(`no row for job ${id}: ${JSON.stringify(rows())}`);
  return row;
}

function notice(): string {
  return document.querySelector(".activity-notice")?.textContent ?? "";
}

// The count of failed jobs reads them with a request of its own.
const COUNT = "GET /api/v1/jobs?limit=200&status=failed";

function listRequests(): string[] {
  return server.requests.filter((r) => r.startsWith("GET /api/v1/jobs?") && !r.startsWith(COUNT));
}

test("the list comes from the snapshot fetched after the stream is ready, newest first", async () => {
  await open("/activity", [job(1, { status: "succeeded" }), job(2, { status: "running" }), job(3)]);
  expect(env.sources.map((s) => s.url)).toEqual([url("/api/v1/events")]);
  // Nothing is fetched before ready: a change in between would be lost.
  expect(listRequests()).toEqual([]);
  expect(notice()).toContain("Connecting");
  await ready();
  expect(listRequests()).toEqual(["GET /api/v1/jobs?limit=50"]);
  expect(rows().map((r) => r[0])).toEqual(["Job 3", "Job 2", "Job 1"]);
  expect(rowOf(2)).toEqual(expect.arrayContaining(["Fake job (development)", "None", "Running", "0 of 5"]));
  expect(notice()).toContain("Live");
  expect(await violations()).toEqual([]);
});

test("each job's target links to its performance or subscription, and its queued, started and last-updated times are shown (ACT-1)", async () => {
  await open("/activity", [
    job(1, { status: "running", performance_id: 7, library_id: 1, created_at: at(10), started_at: at(20), updated_at: at(30) }),
    job(2, { subscription_id: 3, created_at: at(40), updated_at: at(50) }),
    job(3, { created_at: at(60), updated_at: at(60) }),
  ]);
  await ready();
  const row = (id: number) => {
    const tr = [...document.querySelectorAll(".activity-list tbody tr")].find((r) => r.textContent?.includes(`Job ${id}`));
    if (!tr) throw new Error(`no row for job ${id}`);
    return tr;
  };
  const targetLink = (id: number) =>
    [...row(id).querySelectorAll("a")].filter((a) => !a.textContent?.startsWith("Job ")).map((a) => [a.textContent, a.getAttribute("href")]);
  expect(targetLink(1)).toEqual([["Performance 7", url("/archive/7")]]);
  expect(targetLink(2)).toEqual([["Subscription 3", url("/settings/subscriptions/3")]]);
  expect(targetLink(3)).toEqual([]);
  expect(rowOf(3)).toContain("None");
  // Queued, started and last updated, in that order; a job not yet started has no start.
  const times = (id: number) => [...row(id).querySelectorAll("time")].map((t) => Date.parse(t.dateTime));
  expect(times(1)).toEqual([at(10), at(20), at(30)].map(Date.parse));
  expect(times(2)).toEqual([at(40), at(50)].map(Date.parse));
  expect(timesWithoutZone(7)).toEqual([]);

  await click(byText("a", "Performance 7"));
  expect(window.location.pathname).toBe(url("/archive/7"));
});

// The cells of a job's row under Target and Library.
function targetAndLibrary(id: number): string[] {
  return rowOf(id).slice(2, 4);
}

test("a job's target and library are shown by name in the list, the filter and the job's page, and by number when gone", async () => {
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username, libraries: ["Synthetic Sets", "Synthetic Shows"] });
  await open(
    "/activity",
    [
      job(1, { performance_id: 7, library_id: 1 }),
      job(2, { performance_id: 8, library_id: 2 }),
      job(3, { performance_id: 9, library_id: 5 }),
    ],
    [[7, "Synthetic Set"], [8, null]],
  );
  await ready();
  expect(targetAndLibrary(1)).toEqual(["Synthetic Set", "Synthetic Sets"]);
  expect(targetAndLibrary(2)).toEqual(["Untitled performance 8", "Synthetic Shows"]);
  // Removed for good, both: the job still says which it was.
  expect(targetAndLibrary(3)).toEqual(["Performance 9", "Library 5"]);
  expect(byText<HTMLAnchorElement>("a", "Synthetic Set").getAttribute("href")).toBe(url("/archive/7"));
  const options = [...document.querySelector<HTMLSelectElement>("#activity-library")!.options].map((o) => o.textContent);
  expect(options).toEqual(["All libraries", "Synthetic Sets", "Synthetic Shows", "Library 5"]);
  // Each title is read once, whatever its jobs report meanwhile.
  expect(server.titleRequests).toHaveLength(3);
  env.latest.job(server.change(1, { status: "running", progress: { fraction: 0.5 } }));
  await settle();
  expect(server.titleRequests).toHaveLength(3);

  // A download gives a performance its title: it is read again when one ends.
  server.titles.set(8, "Another Synthetic Set");
  env.latest.job(server.change(2, { status: "succeeded", finished_at: at(5000) }));
  await settle();
  expect(targetAndLibrary(2)[0]).toBe("Another Synthetic Set");

  await click(byText("a", "Job 1"));
  const facts = document.querySelector(".activity-facts")!.textContent;
  expect(facts).toContain("TargetSynthetic Set");
  expect(facts).toContain("LibrarySynthetic Sets");
});

test("many targets are named from the Archive's newest page, and only the rest one by one", async () => {
  const ids = [1, 2, 3, 4, 5, 6];
  await open(
    "/activity",
    ids.map((id) => job(id, { performance_id: id })),
    [1, 2, 3, 4, 5].map((id) => [id, `Synthetic Set ${id}`]),
  );
  await ready();
  expect(ids.map((id) => targetAndLibrary(id)[0])).toEqual([1, 2, 3, 4, 5].map((id) => `Synthetic Set ${id}`).concat("Performance 6"));
  expect(server.titleRequests).toEqual(["GET /api/v1/performances?limit=200", "GET /api/v1/performances/6"]);
});

test("a failed job shows its cause in the list, and whether a retry can help (ACT-1)", async () => {
  const error = (message: string, retryable: boolean) => ({ code: "synthetic.failure", message, hint: "Look at the job.", retryable });
  await open("/activity", [
    job(1, { status: "failed", error: error("The synthetic recording is private.", false) }),
    job(2, { status: "failed", error: error("The connection failed.", true) }),
    job(3, { status: "cancelled", error: error("An earlier attempt failed.", true) }),
  ]);
  await ready();
  const status = (id: number) => rowOf(id)[4];
  expect(status(1)).toBe("FailedThe synthetic recording is private.A retry is unlikely to help until the cause is dealt with.");
  expect(status(2)).toBe("FailedThe connection failed.A retry may help: the cause may have been temporary.");
  // Not a failure: its page says why the last attempt failed.
  expect(status(3)).toBe("Cancelled");
  expect(await violations()).toEqual([]);
});

test("the failed jobs are counted above the list, live, and the count filters by them (ACT-1, ACT-2)", async () => {
  await open("/activity", [job(1, { status: "failed", library_id: 1 }), job(2, { status: "running" }), job(3, { status: "succeeded" })]);
  await ready();
  const count = () => document.querySelector<HTMLButtonElement>(".activity-failed button");
  expect(count()!.textContent).toBe("1 failed");
  env.latest.job(server.change(2, { status: "failed" }));
  await settle();
  expect(count()!.textContent).toBe("2 failed");
  // Newest first still: no failed job is moved above the rest.
  expect(rows().map((r) => r[0])).toEqual(["Job 3", "Job 2", "Job 1"]);
  expect(await violations()).toEqual([]);

  await click(count()!);
  expect(listRequests().at(-1)).toBe("GET /api/v1/jobs?limit=50&status=failed");
  expect(rows().map((r) => r[0])).toEqual(["Job 2", "Job 1"]);
  expect(byText<HTMLLabelElement>(".activity-check", "Failed").querySelector("input")!.checked).toBe(true);
  expect(count()!.getAttribute("aria-pressed")).toBe("true");

  // Pressed again, every status is shown.
  await click(count()!);
  expect(rows()).toHaveLength(3);
  expect(count()!.getAttribute("aria-pressed")).toBe("false");

  // A retry takes a job out of the count, and with none left it goes.
  env.latest.job(server.change(1, { status: "queued" }));
  await settle();
  expect(count()!.textContent).toBe("1 failed");
  env.latest.job(server.change(2, { status: "succeeded" }));
  await settle();
  expect(count()).toBeNull();
});

test("past one page of failed jobs, the count is a least", async () => {
  await open("/activity", Array.from({ length: 201 }, (_, i) => job(i + 1, { status: "failed" })));
  await ready();
  expect(document.querySelector(".activity-failed")!.textContent).toBe("200 or more failed");
});

test("a queued job held by its source's rate limit says so, with the time of its next attempt (ACT-8)", async () => {
  const limited = { code: "plugin.rate_limited", message: "Too many requests.", hint: null, retryable: true };
  const backoff = { code: "plugin.network", message: "The connection failed.", hint: null, retryable: true };
  await open("/activity", [
    job(1, { attempts: 1, run_after: at(900), updated_at: at(60), error: limited }),
    job(2, { attempts: 1, run_after: at(960), updated_at: at(70), error: backoff }),
  ]);
  await ready();
  const note = (id: number) => {
    const tr = [...document.querySelectorAll(".activity-list tbody tr")].find((r) => r.textContent?.includes(`Job ${id}`));
    const el = tr?.querySelector(".activity-status-note");
    return { text: el?.textContent ?? "", at: Date.parse(el?.querySelector("time")?.dateTime ?? "") };
  };
  expect(note(1).text).toMatch(/^Rate limited by its source: next attempt at /);
  expect(note(1).at).toBe(Date.parse(at(900)));
  expect(note(2).text).toMatch(/^Next attempt at /);
  expect(note(2).at).toBe(Date.parse(at(960)));

  await click(byText("a", "Job 1"));
  await settle();
  const waits = document.querySelector(".activity-waits");
  expect(waits?.textContent).toMatch(/^Rate limited by its source: next attempt at /);
  expect(Date.parse(waits?.querySelector("time")?.dateTime ?? "")).toBe(Date.parse(at(900)));
  expect(await violations()).toEqual([]);
});

test("a job event updates its row live, and a new job appears at the top, each once", async () => {
  await open("/activity", [job(1, { status: "queued" })]);
  await ready();
  const running = server.change(1, {
    status: "running",
    attempts: 1,
    started_at: job(1).created_at,
    progress: { fraction: 0.4, stage: "counting", message: "Step 3 of 5", done: 2, total: 5 },
  });
  env.latest.job(running);
  env.latest.job(running); // repeated
  await settle();
  expect(rows()).toHaveLength(1);
  expect(rowOf(1)).toEqual(expect.arrayContaining(["Running", "counting", "40%", "1 of 5"]));

  server.jobs.set(2, job(2));
  env.latest.job(job(2));
  await settle();
  expect(rows().map((r) => r[0])).toEqual(["Job 2", "Job 1"]);
  // No request was needed for either.
  expect(listRequests()).toHaveLength(1);
});

test("when the stream drops the rows stay as last known and the screen says they may be out of date", async () => {
  await open("/activity", [job(1, { status: "running" })]);
  await ready();
  server.refuse = 502;
  env.latest.fail();
  await settle();
  expect(notice()).toContain("This view may be out of date.");
  expect(notice()).toContain("Reconnecting at");
  expect(notice()).toContain("The last refresh failed");
  // A lost stream is never a failed job.
  expect(rowOf(1)).toContain("Running");
  expect(document.querySelector('.activity-notice[role="status"]')).not.toBeNull();
  // UI-7: each time names its zone.
  expect(timesWithoutZone(3)).toEqual([]);
  expect(await violations()).toEqual([]);
});

test("on reconnecting it fetches a fresh snapshot: missed changes appear and no row is doubled", async () => {
  await open("/activity", [job(1, { status: "running" }), job(2, { status: "queued" })]);
  await ready();
  const first = env.latest;
  server.refuse = 502;
  first.fail();
  await settle();
  expect(first.closed).toBe(true);

  // While it was down: job 1 failed, job 2 started, job 3 was queued.
  server.refuse = null;
  server.change(1, { status: "failed", error: { code: "synthetic.failure", message: "It failed.", hint: null, retryable: false } });
  server.change(2, { status: "running" });
  server.jobs.set(3, job(3));
  env.advance(1_000);
  expect(env.sources).toHaveLength(2);
  await ready();
  expect(notice()).toContain("Live");
  expect(rows().map((r) => r[0])).toEqual(["Job 3", "Job 2", "Job 1"]);
  expect(rowOf(1)[4]).toMatch(/^Failed/);
  expect(rowOf(2)).toContain("Running");

  // The new stream repeats a state the snapshot already has: still one row each.
  env.latest.job(server.jobs.get(2)!);
  await settle();
  expect(rows()).toHaveLength(3);
});

test("a planned reconnect refreshes the snapshot without saying the view is stale", async () => {
  await open("/activity");
  await ready();
  env.latest.reconnect("expired");
  await settle();
  expect(notice()).not.toContain("out of date");
  expect(env.sources).toHaveLength(2);
  await ready();
  expect(listRequests()).toHaveLength(2);
});

test("a stream closed without an event is noticed and replaced", async () => {
  await open("/activity");
  await ready();
  env.latest.closeSilently();
  env.advance(WATCH_EVERY_MS);
  await settle();
  expect(notice()).toContain("out of date");
  env.advance(1_000);
  await ready();
  expect(notice()).toContain("Live");
});

test("a 401 on reconnecting stops the retries, and the shell asks the user to sign in again", async () => {
  await open("/activity");
  await ready();
  server.refuse = 401;
  session.state.signedIn = null;
  env.latest.fail();
  await settle();
  expect(env.openSources).toEqual([]);
  expect(document.querySelector("h1")?.textContent).toBe("Sign in");
  env.advance(60_000);
  expect(env.sources).toHaveLength(1);
});

test("the status and library filters ask the server, and live events respect them", async () => {
  await open("/activity", [
    job(1, { status: "failed", library_id: 4 }),
    job(2, { status: "running", library_id: 5 }),
    job(3, { status: "failed", library_id: 5 }),
  ]);
  await ready();
  await click(byText("label", "Failed").querySelector("input")!);
  expect(listRequests().at(-1)).toBe("GET /api/v1/jobs?limit=50&status=failed");
  expect(rows().map((r) => r[0])).toEqual(["Job 3", "Job 1"]);

  // A job that starts running no longer matches: it leaves the list.
  env.latest.job(server.change(3, { status: "running" }));
  await settle();
  expect(rows().map((r) => r[0])).toEqual(["Job 1"]);

  await choose(document.querySelector<HTMLSelectElement>("#activity-library")!, "4");
  await settle();
  expect(listRequests().at(-1)).toBe("GET /api/v1/jobs?limit=50&status=failed&library_id=4");
  expect(rows().map((r) => r[0])).toEqual(["Job 1"]);

  await click(byText("button", "Clear the filters"));
  expect(listRequests().at(-1)).toBe("GET /api/v1/jobs?limit=50");
  expect(rows()).toHaveLength(3);
  expect(await violations()).toEqual([]);
});

test("an empty list says so and links to Ingest", async () => {
  await open("/activity", []);
  await ready();
  const empty = document.querySelector(".data-table-empty")!;
  expect(empty.textContent).toContain("No jobs yet.");
  expect(empty.querySelector("a")?.getAttribute("href")).toBe(url("/ingest"));
});

test("older jobs load page by page", async () => {
  const many = Array.from({ length: 60 }, (_, i) => job(i + 1));
  await open("/activity", many);
  await ready();
  expect(rows()).toHaveLength(50);
  await click(byText("button", "Show older jobs"));
  expect(rows()).toHaveLength(60);
  expect(queryText("button", "Show older jobs")).toBeUndefined();
});

test("a job's view has its own address, shows its failure, log and warnings, and stays live", async () => {
  await open("/activity", [
    job(1, {
      status: "failed",
      attempts: 1,
      error: {
        code: "development.fake_failure",
        message: "The fake job failed on run 1.",
        hint: "Retry it.",
        retryable: false,
      },
    }),
    job(2, { depends_on_id: 1 }),
  ]);
  server.addLog(1, "Step 1 of 1.");
  server.addLog(1, "A synthetic warning.", { level: "warning", code: "development.fake_warning" });
  await ready();
  await click(byText("a", "Job 1"));
  expect(window.location.pathname).toBe(url("/activity/1"));
  expect(document.querySelector("h1")?.textContent).toBe("Job 1");
  // The same stream: moving to a job opens no other.
  expect(env.sources).toHaveLength(1);

  const failure = document.querySelector(".activity-failure")!.textContent;
  expect(failure).toContain("The fake job failed on run 1.");
  expect(failure).toContain("Retry it.");
  expect(failure).toContain("development.fake_failure");
  expect(failure).toContain("A retry is unlikely to help");
  expect(document.querySelector(".activity-log")!.textContent).toContain("1 warning.");
  expect([...document.querySelectorAll(".activity-log-lines li")].map((li) => li.getAttribute("data-level"))).toEqual([
    "info",
    "warning",
  ]);
  expect(document.querySelector(".activity-actions")!.textContent).toContain(
    "Cancel is not available. The job has finished.",
  );
  expect(await violations()).toEqual([]);

  // Retry: the answer is shown at once, then the stream carries it on.
  await click(byText("button", "Retry"));
  expect(server.requests).toContain("POST /api/v1/jobs/1/retry");
  expect(document.querySelector(".activity-job")!.textContent).toContain("Queued");
  expect(document.querySelector(".activity-failure")).toBeNull();
  // The worker writes a log line, then the change that the stream reports.
  server.addLog(1, "Step 1 of 1, again.", { attempt: 1 });
  env.latest.job(server.change(1, { status: "running", attempts: 1 }));
  await settle();
  expect(document.querySelector(".activity-job")!.textContent).toContain("Running");
  expect(document.querySelectorAll(".activity-log-lines li")).toHaveLength(3);

  // The job that waits names it and links to it.
  await click(byText("a", "All activity"));
  await click(byText("a", "Job 2"));
  expect(document.querySelector(".activity-waits")?.textContent).toContain("Waits for job 1");
  expect(document.querySelector(".activity-waits a")?.getAttribute("href")).toBe(url("/activity/1"));
});

test("cancel asks first, then shows cancelling until the job has stopped", async () => {
  await open("/activity/1", [job(1, { status: "running", attempts: 1 })]);
  await ready();
  expect(document.querySelector(".activity-actions")!.textContent).toContain(
    "Retry is not available. The job has not finished.",
  );
  await click(byText("button", "Cancel"));
  const dialog = document.querySelector("dialog")!;
  expect(dialog.open).toBe(true);
  expect(dialog.textContent).toContain("Nothing in your libraries changes.");
  expect(await violations()).toEqual([]);
  await click(byText("dialog button", "Keep the job"));
  expect(server.requests).not.toContain("POST /api/v1/jobs/1/cancel");

  await click(byText("button", "Cancel"));
  await click(byText("dialog button", "Cancel the job"));
  expect(server.requests).toContain("POST /api/v1/jobs/1/cancel");
  expect(document.querySelector(".activity-job")!.textContent).toContain("Cancelling");
  expect(document.querySelector(".activity-actions")!.textContent).toContain("stays cancelling");

  env.latest.job(server.change(1, { status: "cancelled" }));
  await settle();
  expect(document.querySelector(".activity-job")!.textContent).toContain("Cancelled");
  expect(document.querySelector(".activity-actions")!.textContent).toContain("Retry");
});

test("when a job's Cancel goes away with the focus, the heading above it takes it (UI-3)", async () => {
  await open("/activity/1", [job(1, { status: "running", attempts: 1 })]);
  await ready();
  // As a keyboard user has it: the focus is on the button that opens the dialog.
  byText<HTMLButtonElement>("button", "Cancel").focus();
  await click(byText("button", "Cancel"));
  await click(byText("dialog button", "Cancel the job"));
  expect(document.querySelector(".activity-actions")!.textContent).toContain("Cancel is not available.");
  // The dialog would give the focus back to its opener, which is gone.
  await act(() => new Promise((resolve) => setTimeout(resolve, 120)));
  expect(document.activeElement).toBe(byText("h2", "Actions"));
});

// The stream drops and comes back, and the screen fetches a fresh snapshot.
async function reconnect() {
  env.latest.fail();
  await settle();
  env.advance(30_000);
  await ready();
}

test("of two detail answers that cross, the newer stays shown", async () => {
  await open("/activity/1", [job(1, { status: "running", attempts: 1, progress: { done: 22, total: 600 } })]);
  await ready();
  expect(document.querySelector(".activity-job")!.textContent).toContain("22 of 600");

  // Each reconnection fetches the detail again; the first answer is read
  // before the job finishes, and is slow to arrive.
  server.holding = /^GET \/api\/v1\/jobs\/1$/;
  server.change(1, { progress: { done: 34, total: 600 } });
  await reconnect();
  const older = server.held.splice(0);
  server.change(1, { status: "succeeded", progress: { done: 600, total: 600 } });
  await reconnect();
  const newer = server.held.splice(0);
  expect(older.length).toBeGreaterThan(0);
  expect(newer.length).toBeGreaterThan(0);

  for (const answer of newer) answer.release();
  await settle();
  expect(document.querySelector(".activity-job")!.textContent).toContain("Succeeded");
  for (const answer of older) answer.release();
  await settle();
  const about = document.querySelector(".activity-job")!.textContent;
  expect(about).toContain("Succeeded");
  expect(about).toContain("600 of 600");
  expect(about).not.toContain("34 of 600");
});

test("a cancel whose answer arrives after the stream said cancelled ends on cancelled", async () => {
  await open("/activity/1", [job(1, { status: "running", attempts: 1 })]);
  await ready();

  // The cancel is answered as the server was then (cancelling), but the answer
  // is slow: the stream reports cancelling, then cancelled, before it arrives.
  server.holding = /^POST \/api\/v1\/jobs\/1\/cancel$/;
  await click(byText("button", "Cancel"));
  await click(byText("dialog button", "Cancel the job"));
  expect(server.held.map((h) => h.request)).toEqual(["POST /api/v1/jobs/1/cancel"]);
  env.latest.job(server.jobs.get(1)!);
  env.latest.job(server.change(1, { status: "cancelled", finished_at: at(1000) }));
  await settle();
  expect(document.querySelector(".activity-job")!.textContent).toContain("Cancelled");

  server.held[0].release();
  await settle();
  expect(document.querySelector(".activity-job")!.textContent).toContain("Cancelled");
  expect(document.querySelector(".activity-actions")!.textContent).toContain("Cancel is not available. The job was cancelled.");
  expect(queryText("button", "Retry")).toBeDefined();
});

test("a job that does not exist says so", async () => {
  await open("/activity/99");
  await ready();
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("There is no job 99.");
  expect(await violations()).toEqual([]);
});

test("after a reconnection a job's view fetches its detail and log again", async () => {
  await open("/activity/1", [job(1, { status: "running" })]);
  await ready();
  const gets = () => server.requests.filter((r) => r === "GET /api/v1/jobs/1").length;
  const before = gets();
  env.latest.fail();
  await settle();
  server.change(1, { status: "succeeded" });
  server.addLog(1, "Done.");
  env.advance(1_000);
  await ready();
  expect(gets()).toBeGreaterThan(before);
  expect(document.querySelector(".activity-job")!.textContent).toContain("Succeeded");
  expect(document.querySelector(".activity-log")!.textContent).toContain("Done.");
});
