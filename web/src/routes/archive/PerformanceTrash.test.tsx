// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import type { JobSummary, PerformanceDetail } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, click, queryText, render, servePage, settle, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { archiveServer, detail, performance } from "./test-support";

// A performance's page's trash against an in-memory server (ARC-4, REC-7,
// REC-8, work package 6.6): Delete asks first, then moves the files into the
// library's trash; a deleted performance says when it goes for good, and
// offers Restore, whose refusal names the performance in the way. All data
// is synthetic.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

interface TrashServer {
  calls: string[];
  refuse: { status: number; body: unknown } | null;
}

let trash: TrashServer;

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

function job(id: number, kind: string, status = "queued"): JobSummary {
  return {
    id,
    kind,
    status,
    library_id: 1,
    performance_id: 3,
    subscription_id: null,
    depends_on_id: null,
    priority: 0,
    attempts: 0,
    max_attempts: 10,
    progress: null,
    error: null,
    worker: null,
    run_after: "2026-11-20T12:00:00Z",
    created_at: "2026-11-20T12:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-11-20T12:00:00Z",
  };
}

// A job as a performance's page lists it.
function ref(id: number, kind: string, status = "queued"): PerformanceDetail["jobs"][number] {
  return { id, kind, status, created_at: "2026-11-20T12:00:00Z", finished_at: null };
}

async function open(page: PerformanceDetail) {
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  const archive = archiveServer([performance(page.id)], { details: [page], fallback: session.fetch, prefix: PREFIX });
  trash = { calls: [], refuse: null };
  const fetchFn: typeof archive.fetch = async (input, init) => {
    const path = new URL(input, "http://mock.test").pathname.slice(PREFIX.length);
    const method = (init?.method ?? "GET").toUpperCase();
    const route = /^\/api\/v1\/performances\/(\d+)(\/restore)?$/.exec(path);
    const isDelete = route && !route[2] && method === "DELETE";
    const isRestore = route && route[2] && method === "POST";
    if (!route || !(isDelete || isRestore)) return archive.fetch(input, init);
    trash.calls.push(`${method} ${path}`);
    if (trash.refuse) return Response.json(trash.refuse.body, { status: trash.refuse.status });
    const stored = archive.details.get(Number(route[1]))!;
    if (isDelete) {
      Object.assign(stored, { state: "deleted", deleted_at: "2026-11-20T12:00:00Z" });
      stored.jobs = [ref(960, "performance.trash"), ...stored.jobs];
      return Response.json({ performance_id: stored.id, job: job(960, "performance.trash") }, { status: 202 });
    }
    Object.assign(stored, { state: "processing", deleted_at: null });
    return Response.json({ performance_id: stored.id, job: job(961, "performance.restore") }, { status: 202 });
  };
  window.history.replaceState(null, "", url(`/archive/${page.id}`));
  await render(<App fetch={fetchFn} />);
}

function button(text: string): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", text);
}

function dialogButton(title: string, text: string): HTMLButtonElement {
  const dialog = [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].find(
    (d) => d.querySelector("h2")?.textContent === title,
  )!;
  return [...dialog.querySelectorAll("button")].find((b) => b.textContent === text)!;
}

function dialogOpen(title: string): boolean {
  return [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].some(
    (d) => d.open && d.querySelector("h2")?.textContent === title,
  );
}

function sectionText(heading: string): string {
  return byText("h2", heading).closest("section")?.textContent ?? "";
}

function alertText(): string {
  return [...document.querySelectorAll('[role="alert"]')].map((el) => el.textContent?.trim() ?? "").join(" | ");
}

test("Delete asks first, and says what happens to the files (REC-7)", async () => {
  await open(detail(3));
  expect(sectionText("Delete")).toContain("It can be restored for 30 days.");
  await click(button("Delete this performance"));
  expect(dialogOpen("Delete this performance?")).toBe(true);
  const dialog = document.querySelector<HTMLDialogElement>("dialog.confirm-dialog[open]")!;
  expect(dialog.textContent).toContain("moved into the library's trash, and kept there for 30 days");
  expect(dialog.textContent).toContain("Synthetic Set 3 leaves the Archive and its players.");
  expect(await violations()).toEqual([]);

  await click(dialogButton("Delete this performance?", "Cancel"));
  expect(trash.calls).toEqual([]);
  expect(dialogOpen("Delete this performance?")).toBe(false);

  await click(button("Delete this performance"));
  await click(dialogButton("Delete this performance?", "Delete"));
  await settle();
  expect(trash.calls).toEqual(["DELETE /api/v1/performances/3"]);
  expect(dialogOpen("Delete this performance?")).toBe(false);
  expect(queryText("h2", "Delete")).toBeUndefined();
  const inTrash = sectionText("In the trash");
  expect(inTrash).toContain("Its files are being moved into the library's trash (job 960)");
  expect(byText("a", "job 960").getAttribute("href")).toBe(`${PREFIX}/activity/960`);
  expect(button("Restore").disabled).toBe(true); // until its files are in the trash
});

test("a deleted performance says when it goes for good, and is restored (REC-8)", async () => {
  await open(
    detail(3, {
      state: "deleted",
      deleted_at: "2026-11-20T12:00:00Z",
      jobs: [{ ...ref(960, "performance.trash", "succeeded"), finished_at: "2026-11-20T12:00:05Z" }],
    }),
  );
  const inTrash = sectionText("In the trash");
  expect(inTrash).toContain("Its files are in the library's trash (job 960)");
  expect(inTrash).toContain("It can be restored until");
  const until = document.querySelectorAll("section time");
  expect([...until].some((t) => t.getAttribute("datetime") === "2026-12-20T12:00:00.000Z")).toBe(true);
  expect(queryText("button", "Delete this performance")).toBeUndefined();
  expect(queryText("button", "Edit the details")).toBeUndefined();
  expect(await violations()).toEqual([]);

  await click(button("Restore"));
  await settle();
  expect(trash.calls).toEqual(["POST /api/v1/performances/3/restore"]);
  expect(sectionText("Trash")).toContain("The performance is restored. Its files are being put back: job 961.");
  expect(queryText("h2", "In the trash")).toBeUndefined();
});

test("a restore that would collide is refused, naming the other performance", async () => {
  await open(
    detail(3, {
      state: "deleted",
      deleted_at: "2026-11-20T12:00:00Z",
      jobs: [ref(960, "performance.trash", "succeeded")],
    }),
  );
  trash.refuse = {
    status: 409,
    body: {
      code: "restore.path_taken",
      message:
        'Performance 3 ("Synthetic Artist A - Synthetic Set 3") cannot be restored: its path Synthetic Artist A.m4a ' +
        'is now used by performance 4 ("Synthetic Artist A - Synthetic Set 4").',
      hint: "Change the title, performer or date of performance 4, or delete it, then restore this one again.",
      retryable: false,
      fields: [],
    },
  };
  await click(button("Restore"));
  await settle();
  expect(alertText()).toContain("The performance was not restored.");
  expect(alertText()).toContain("is now used by performance 4");
  expect(alertText()).toContain("then restore this one again.");
  expect(button("Restore").disabled).toBe(false);
});

test("a restore that stopped says where to see why", async () => {
  await open(
    detail(3, {
      state: "needs_attention",
      jobs: [ref(961, "performance.restore", "failed")],
    }),
  );
  expect(sectionText("Trash")).toContain("Putting the files back from the trash stopped.");
  expect(byText("a", "job 961").getAttribute("href")).toBe(`${PREFIX}/activity/961`);
});

test("a performance with no trash to show has no trash section", async () => {
  await open(detail(3));
  expect(queryText("h2", "Trash")).toBeUndefined();
  expect(queryText("h2", "In the trash")).toBeUndefined();
});
