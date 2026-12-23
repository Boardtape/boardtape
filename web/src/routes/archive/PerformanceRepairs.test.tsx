// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import type { PerformanceDetail } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, click, queryText, render, servePage, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { archiveServer, detail, performance } from "./test-support";

// A performance's page's checks and repairs against an in-memory server (ARC-4,
// work package 6.5): *Check the files* and *Republish*, and each repair beside
// the problem it repairs (ARC-5). A changed file is replaced only once it is
// chosen and the replacement confirmed (REC-3, UI-6); a performance whose
// downloaded audio is gone says so and offers a download (REC-6), as does one
// whose audio a probe or render refused, published or not (#461). Nothing is
// offered for a performance in the trash, or whose restore stopped (6.6).

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };
const FOLDER = "Synthetic Artist A/2026-06-01 Synthetic Set";

interface Posted {
  path: string;
  body: unknown;
}

let posted: Posted[];

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

let refuse: { status: number; code: string; message: string; hint: string } | null;

function at(offsetMs: number): string {
  return new Date(Date.UTC(2026, 5, 1, 12) + offsetMs).toISOString();
}

function job(id: number, kind: string, performanceId: number) {
  return {
    id,
    kind,
    status: "queued",
    library_id: 1,
    performance_id: performanceId,
    progress: null,
    error: null,
    created_at: at(0),
    started_at: null,
    finished_at: null,
  };
}

function reply(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

async function open(page: PerformanceDetail) {
  posted = [];
  refuse = null;
  const session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  const server = archiveServer([performance(page.id)], { details: [page], fallback: session.fetch, prefix: PREFIX });
  const fetchFn: typeof server.fetch = async (input, init) => {
    const address = new URL(input, "http://mock.test");
    const path = address.pathname.slice(PREFIX.length).replace(/^\/+/, "");
    const route = /^api\/v1\/performances\/(\d+)\/(check|republish|download)$/.exec(path);
    if (!route || (init?.method ?? "GET").toUpperCase() !== "POST") return server.fetch(input, init);
    const text = typeof init?.body === "string" ? init.body : "";
    posted.push({ path: route[2], body: text ? JSON.parse(text) : null });
    if (refuse) {
      return reply(refuse.status, { code: refuse.code, message: refuse.message, hint: refuse.hint, retryable: false, fields: [] });
    }
    const id = Number(route[1]);
    if (route[2] === "check") return reply(202, job(700, "library.check", id));
    if (route[2] === "download") return reply(202, job(710, "pipeline.download", id));
    const overwrite = (JSON.parse(text) as { overwrite: number[] }).overwrite;
    return reply(202, { performance_id: id, republish: job(720, "pipeline.plan", id), overwrite });
  };
  window.history.replaceState(null, "", url(`/archive/${page.id}`));
  await render(<App fetch={fetchFn} />);
}

function button(text: string): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", text);
}

function problemOf(code: string): HTMLElement {
  return document.querySelector<HTMLElement>(`.archive-problem[data-code="${code}"]`)!;
}

function status(): string {
  return [...document.querySelectorAll('[role="status"]')].map((el) => el.textContent?.trim() ?? "").join(" | ");
}

function alertText(): string {
  return [...document.querySelectorAll('[role="alert"]')].map((el) => el.textContent?.trim() ?? "").join(" | ");
}

function dialogOpen(title: string): boolean {
  return [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].some(
    (d) => d.open && d.querySelector("h2")?.textContent === title,
  );
}

function within(dialogTitle: string, text: string): HTMLButtonElement {
  const dialog = [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].find(
    (d) => d.querySelector("h2")?.textContent === dialogTitle,
  )!;
  return [...dialog.querySelectorAll("button")].find((b) => b.textContent === text)!;
}

function file(id: number, name: string, status: string) {
  return { id, rendition: "audio", key: `${FOLDER}/${name}`, size: 1000, status, checked_at: at(86_400_000) };
}

function withFiles(id: number, files: ReturnType<typeof file>[], fields: Partial<PerformanceDetail> = {}) {
  const base = detail(id);
  return detail(id, { publication: { ...base.publication!, files }, ...fields });
}

test("the files are checked, and the performance published again, from its Publication section (ARC-4)", async () => {
  await open(detail(3));

  await click(button("Check the files"));
  expect(posted).toEqual([{ path: "check", body: null }]);
  expect(status()).toContain("The files are being checked: job 700.");
  expect(byText<HTMLAnchorElement>("a", "job 700").getAttribute("href")).toBe(url("/activity/700"));

  await click(button("Republish"));
  expect(posted[1]).toEqual({ path: "republish", body: { overwrite: [] } });
  expect(status()).toContain("The performance is being published again: job 720.");
  expect(await violations()).toEqual([]);
});

test("missing files are restored by a republish offered beside them", async () => {
  await open(
    withFiles(4, [file(1, "a.m4a", "missing")], {
      problems: [{ code: "files_missing", items: [`${FOLDER}/a.m4a`], message: null, observed_at: at(86_400_000) }],
    }),
  );
  const missing = problemOf("files_missing");
  expect(missing.textContent).toContain("Observed");

  await click(byText<HTMLButtonElement>(".archive-problem button", "Republish to restore them"));
  expect(posted).toEqual([{ path: "republish", body: { overwrite: [] } }]);
  expect(missing.textContent).toContain("The performance is being published again: job 720.");
});

test("a changed file is replaced only once it is chosen and the replacement confirmed (REC-3)", async () => {
  await open(
    withFiles(5, [file(1, "a.m4a", "changed"), file(2, "cover.jpg", "changed"), file(3, "a.cue", "unchanged")], {
      problems: [
        {
          code: "files_changed",
          items: [`${FOLDER}/a.m4a`, `${FOLDER}/cover.jpg`],
          message: null,
          observed_at: at(86_400_000),
        },
      ],
    }),
  );
  const changed = problemOf("files_changed");
  const replace = byText<HTMLButtonElement>(".archive-problem button", "Republish, replacing the chosen files");
  expect(replace.disabled).toBe(true);
  const boxes = [...changed.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
  expect(boxes).toHaveLength(2); // only the changed files are offered

  await click(boxes[1]);
  await click(replace);
  expect(dialogOpen("Replace the changed files?")).toBe(true);
  const dialog = [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].find((d) => d.open)!;
  expect(dialog.textContent).toContain(`${FOLDER}/cover.jpg`);
  expect(dialog.textContent).not.toContain(`${FOLDER}/a.m4a`);
  expect(posted).toEqual([]);

  // Cancelled: nothing is sent.
  await click(within("Replace the changed files?", "Cancel"));
  expect(posted).toEqual([]);

  await click(replace);
  await click(within("Replace the changed files?", "Replace and republish"));
  expect(posted).toEqual([{ path: "republish", body: { overwrite: [2] } }]);
  expect(changed.textContent).toContain("It replaces the file you chose with Boardtape's version.");
  expect(await violations()).toEqual([]);
});

test("an unreachable storage says when it was observed, and is checked again beside it", async () => {
  await open(
    detail(6, {
      problems: [
        {
          code: "storage_unreachable",
          items: ["Synthetic Storage"],
          message: "The folder is not mounted.",
          observed_at: at(3_600_000),
        },
      ],
    }),
  );
  const storage = problemOf("storage_unreachable");
  expect(storage.querySelector(".archive-problem-observed time")?.getAttribute("dateTime")).toBe(at(3_600_000));

  await click(byText<HTMLButtonElement>(".archive-problem button", "Check again"));
  expect(posted).toEqual([{ path: "check", body: null }]);
});

test("without its downloaded audio, the page says so and offers a download (REC-6)", async () => {
  await open(
    withFiles(7, [file(1, "a.m4a", "missing")], {
      source_audio: { kept: false, downloadable: true, refused: false },
      problems: [{ code: "files_missing", items: [`${FOLDER}/a.m4a`], message: null, observed_at: null }],
    }),
  );
  const missing = problemOf("files_missing");
  expect(missing.textContent).toContain("so a republish cannot make them again");
  expect(queryText(".archive-problem button", "Republish to restore them")).toBeUndefined();
  expect(queryText("button", "Republish")).toBeUndefined();

  await click(byText<HTMLButtonElement>(".archive-problem button", "Download again"));
  expect(posted).toEqual([{ path: "download", body: null }]);
  expect(missing.textContent).toContain("The recording is being downloaded again, then published: job 710.");
});

test("downloaded audio that a render refused as changed is offered for download, not republished (#461)", async () => {
  await open(
    detail(11, { source_audio: { kept: true, downloadable: true, refused: true } }),
  );
  const repair = document.querySelector<HTMLElement>(".archive-repair-gone")!;
  expect(repair.textContent).toContain("is no longer the file that was downloaded, so a republish cannot make them");
  expect(queryText("button", "Republish")).toBeUndefined();
  expect(queryText("button", "Check the files")).toBeDefined();

  await click(button("Download again"));
  expect(posted).toEqual([{ path: "download", body: null }]);
  expect(status()).toContain("The recording is being downloaded again, then published: job 710.");
  expect(await violations()).toEqual([]);
});

test("before its first publish, a performance whose audio was refused is offered a download (#461)", async () => {
  await open(
    detail(12, { publication: null, source_audio: { kept: false, downloadable: true, refused: true } }),
  );
  expect(document.querySelector(".archive-repair-gone")?.textContent).toContain("is gone");
  expect(queryText("button", "Check the files")).toBeUndefined();
  await click(button("Download again"));
  expect(posted).toEqual([{ path: "download", body: null }]);
});

test("before its first publish, a performance still being downloaded is offered nothing", async () => {
  await open(detail(13, { publication: null, source_audio: { kept: false, downloadable: true, refused: false } }));
  expect(queryText("button", "Download again")).toBeUndefined();
  expect(document.querySelector(".archive-repair")).toBeNull();
});

test("a source that is not known is not offered for download", async () => {
  await open(
    withFiles(8, [file(1, "a.m4a", "missing")], {
      source_audio: { kept: false, downloadable: false, refused: false },
      problems: [{ code: "files_missing", items: [`${FOLDER}/a.m4a`], message: null, observed_at: null }],
    }),
  );
  expect(problemOf("files_missing").textContent).toContain("Its source is not known");
  expect(queryText("button", "Download again")).toBeUndefined();
});

test("a refused republish says why", async () => {
  await open(detail(9));
  refuse = {
    status: 409,
    code: "performance.source_audio_gone",
    message: "Performance 9 cannot be published again.",
    hint: "Download the recording again.",
  };
  await click(button("Republish"));
  expect(alertText()).toContain("The performance was not published again. Performance 9 cannot be published again.");
});

test("a performance in the trash offers no repair", async () => {
  await open(
    withFiles(10, [file(1, "a.m4a", "missing")], {
      state: "deleted",
      deleted_at: at(0),
      problems: [{ code: "files_missing", items: [`${FOLDER}/a.m4a`], message: null, observed_at: null }],
    }),
  );
  expect(queryText("button", "Check the files")).toBeUndefined();
  expect(queryText("button", "Republish to restore them")).toBeUndefined();
});

test("a performance whose restore stopped offers no repair, and its path conflict says to retry the restore", async () => {
  await open(
    withFiles(11, [file(1, "a.m4a", "conflicting")], {
      state: "needs_attention",
      jobs: [{ id: 330, kind: "performance.restore", status: "failed", created_at: at(0), finished_at: at(1000) }],
      problems: [{ code: "path_conflict", items: [`${FOLDER}/a.m4a`], message: null, observed_at: null }],
    }),
  );
  expect(queryText("button", "Check the files")).toBeUndefined();
  expect(queryText("button", "Republish")).toBeUndefined();
  expect(queryText("button", "Check again")).toBeUndefined();
  expect(problemOf("path_conflict").textContent).toContain(
    "if putting the files back from the trash stopped on it, retry that job",
  );
  expect(byText<HTMLAnchorElement>("a", "job 330").getAttribute("href")).toBe(url("/activity/330"));
});

test("once the restore is done, the repairs are offered again", async () => {
  await open(
    detail(12, {
      jobs: [{ id: 331, kind: "performance.restore", status: "succeeded", created_at: at(0), finished_at: at(1000) }],
    }),
  );
  expect(button("Check the files")).toBeDefined();
  expect(button("Republish")).toBeDefined();
});
