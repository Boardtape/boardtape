// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, expect, test } from "vitest";

import type { PerformanceDetail } from "../../api/schema";
import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, click, field, queryText, render, servePage, settle, type, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { ARTWORK_MAX_BYTES } from "./edits";
import { archiveServer, detail, performance, type ArchiveServer } from "./test-support";

// A performance's page's edits against an in-memory server (ARC-4, work
// package 5.8): its title, performer and date (PUB-5), and its artwork
// (PUB-3), each of which publishes it again (PIPE-4). Replacing an uploaded
// image and going back to the source's thumbnail ask first (UI-6).

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

let server: ArchiveServer;
let session: ReturnType<typeof mockServer>;

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

async function open(page: PerformanceDetail) {
  session = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  server = archiveServer([performance(page.id)], { details: [page], fallback: session.fetch, prefix: PREFIX });
  window.history.replaceState(null, "", url(`/archive/${page.id}`));
  await render(<App fetch={server.fetch} />);
}

function button(text: string): HTMLButtonElement {
  return byText<HTMLButtonElement>("button", text);
}

function fact(term: string): string {
  const dt = byText("dt", term);
  return dt.nextElementSibling?.textContent?.trim() ?? "";
}

function status(): string {
  return [...document.querySelectorAll('[role="status"]')].map((el) => el.textContent?.trim() ?? "").join(" | ");
}

function alertText(): string {
  return [...document.querySelectorAll('[role="alert"]')].map((el) => el.textContent?.trim() ?? "").join(" | ");
}

async function chooseFile(name: string, size = 1024) {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  const file = new File([new Uint8Array(Math.min(size, 16))], name, { type: "image/png" });
  Object.defineProperty(file, "size", { value: size });
  await act(async () => {
    Object.defineProperty(input, "files", { value: [file], configurable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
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

test("the details are edited from the page, and the change is published again (PUB-5)", async () => {
  await open(detail(3));
  expect(document.querySelector("form.archive-details-form")).toBeNull();

  await click(button("Edit the details"));
  expect(field("Title").value).toBe("Synthetic Set 3");
  expect(field("Performer").value).toBe("Synthetic Artist A");
  expect(field("Date").value).toBe("2026-06-01");
  expect(document.activeElement).toBe(field("Title"));
  expect(await violations()).toEqual([]);

  await type(field("Title"), "Synthetic Sunrise Set");
  await type(field("Performer"), "  ");
  await type(field("Date"), "2026-06-21");
  await click(button("Save the details"));
  await settle();

  expect(server.edits).toEqual([
    'PATCH 3 {"title":"Synthetic Sunrise Set","performer":null,"performed_on":"2026-06-21"}',
  ]);
  expect(document.querySelector("form.archive-details-form")).toBeNull();
  expect(status()).toContain("The details are saved. The performance will be published again with it: job 951.");
  expect(byText("a", "job 951").getAttribute("href")).toBe(`${PREFIX}/activity/951`);
  expect(fact("Title")).toBe("Synthetic Sunrise Set");
  expect(fact("Performer")).toBe("Not known");
});

test("cancelling the edit sends nothing and keeps the values", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Other");
  await click(button("Cancel"));
  expect(server.edits).toEqual([]);
  expect(fact("Title")).toBe("Synthetic Set 3");
  // The form gives the focus back to the button that opened it (UI-3).
  expect(document.activeElement).toBe(button("Edit the details"));
});

test("saving the details gives the focus back to the button that opened the form (UI-3)", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Sunrise Set");
  const save = button("Save the details");
  save.focus();
  await click(save);
  await settle();
  expect(document.querySelector("form.archive-details-form")).toBeNull();
  expect(document.activeElement).toBe(button("Edit the details"));
});

test("a save that is refused leaves the focus on the button pressed (UI-3)", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  server.refuseEdit = {
    status: 503,
    body: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
  };
  const save = button("Save the details");
  save.focus();
  await click(save);
  await settle();
  expect(save.disabled).toBe(false);
  expect(document.activeElement).toBe(save);
});

// Whether closing or reloading the tab now would ask first: a listener that
// cancels the event is what makes the browser ask.
function closingAsks(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

test("details typed and not saved ask before a link is followed or the tab is closed (#511)", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  // Open, with nothing typed: nothing to lose.
  expect(closingAsks()).toBe(false);

  await type(field("Title"), "Synthetic Sunrise Set");
  expect(closingAsks()).toBe(true);
  const elsewhere = document.querySelector<HTMLAnchorElement>(`nav a[href="${PREFIX}/activity"]`)!;
  await click(elsewhere);
  expect(byText("dialog h2", "Leave without saving?").closest("dialog")!.open).toBe(true);
  expect(await violations()).toEqual([]);
  await click(byText("dialog button", "Stay"));
  expect(window.location.pathname).toBe(url("/archive/3"));
  expect(field("Title").value).toBe("Synthetic Sunrise Set");

  // Typed back to what it was: nothing to lose again.
  await type(field("Title"), "Synthetic Set 3");
  expect(closingAsks()).toBe(false);

  await type(field("Date"), "2026-06-21");
  expect(closingAsks()).toBe(true);
  await click(elsewhere);
  await click(byText("dialog button", "Leave"));
  expect(window.location.pathname).toBe(url("/activity"));
  expect(closingAsks()).toBe(false);
});

test("details that were cancelled or saved do not ask (#511)", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Other");
  await click(button("Cancel"));
  expect(closingAsks()).toBe(false);

  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Sunrise Set");
  expect(closingAsks()).toBe(true);
  await click(button("Save the details"));
  await settle();
  expect(status()).toContain("The details are saved.");
  expect(closingAsks()).toBe(false);
});

test("details the server refused still ask (#511)", async () => {
  await open(detail(3));
  server.refuseEdit = {
    status: 503,
    body: { code: "synthetic.down", message: "The server is busy.", hint: "Try again.", retryable: true, fields: [] },
  };
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Sunrise Set");
  await click(button("Save the details"));
  expect(alertText()).toContain("The details were not saved.");
  expect(closingAsks()).toBe(true);
});

test("an edit the server refuses says why, and keeps the form and its values", async () => {
  await open(detail(3));
  server.refuseEdit = {
    status: 409,
    body: {
      code: "publish.path_taken",
      message: "Performance 3 would be published to Synthetic Artist A/Synthetic Set.m4a, which performance 4 already uses.",
      hint: "Edit the title, performer or date of one of them so their paths differ.",
      retryable: false,
      fields: [],
    },
  };
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Taken");
  await click(button("Save the details"));

  expect(alertText()).toContain("The details were not saved. Performance 3 would be published to");
  expect(alertText()).toContain("Edit the title, performer or date of one of them");
  expect(field("Title").value).toBe("Synthetic Taken");
});

test("details typed when the session ends are still there after signing in again (#505)", async () => {
  await open(detail(3));
  await click(button("Edit the details"));
  await type(field("Title"), "Synthetic Renamed");
  session.state.signedIn = null;
  server.refuse = 401;
  await click(button("Save the details"));
  expect(byText("h1", "Sign in")).toBeDefined();
  expect(alertText()).toContain("Your session has ended.");

  server.refuse = null;
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await click(button("Sign in"));
  await settle();
  expect(queryText("h1", "Sign in")).toBeUndefined();
  expect(field("Title").value).toBe("Synthetic Renamed");
  expect(server.edits).toEqual([]);
  await click(button("Save the details"));
  expect(server.edits).toHaveLength(1);
});

test("the artwork shows where the cover comes from, and an upload replaces it (PUB-3)", async () => {
  await open(detail(3));
  const cover = document.querySelector<HTMLImageElement>("img.archive-cover")!;
  expect(cover.getAttribute("src")).toBe(`${PREFIX}/api/v1/performances/3/artwork?v=source-1`);
  expect(cover.alt).toBe("Cover of Synthetic Set 3");
  expect(queryText("p", "The cover is made from the source's thumbnail.")).toBeTruthy();
  expect(button("Use this image").disabled).toBe(true);
  expect(queryText("button", "Use the source's thumbnail")).toBeUndefined();

  await chooseFile("synthetic-cover.png");
  await click(button("Use this image"));
  await settle();

  expect(server.edits).toEqual(["PUT 3 synthetic-cover.png"]);
  expect(status()).toContain("The artwork is replaced by the image you chose. The performance will be published again");
  expect(queryText("p", "The cover is made from an image you uploaded.")).toBeTruthy();
  expect(document.querySelector("img.archive-cover")!.getAttribute("src")).toBe(
    `${PREFIX}/api/v1/performances/3/artwork?v=upload-1`,
  );
  expect(await violations()).toEqual([]);
});

test("replacing an uploaded image asks first, and Cancel sends nothing (UI-6)", async () => {
  await open(detail(3, { artwork: { origin: "upload", version: "upload-a" } }));
  await chooseFile("synthetic-second.png");
  await click(button("Use this image"));
  expect(dialogOpen("Replace the uploaded artwork?")).toBe(true);
  expect(document.querySelector("dialog.confirm-dialog[open] .confirm-dialog-files")?.textContent).toContain(
    "The image you uploaded before is deleted from Boardtape.",
  );
  await click(within("Replace the uploaded artwork?", "Cancel"));
  expect(server.edits).toEqual([]);

  await click(button("Use this image"));
  await click(within("Replace the uploaded artwork?", "Replace the artwork"));
  await settle();
  expect(server.edits).toEqual(["PUT 3 synthetic-second.png"]);
  expect(dialogOpen("Replace the uploaded artwork?")).toBe(false);
});

test("going back to the source's thumbnail asks first, saying what happens to the files (UI-6)", async () => {
  await open(detail(3, { artwork: { origin: "upload", version: "upload-a" } }));
  await click(button("Use the source's thumbnail"));
  expect(dialogOpen("Go back to the source's thumbnail?")).toBe(true);
  expect(document.querySelector("dialog.confirm-dialog[open] .confirm-dialog-files")?.textContent).toContain(
    "The cover in the library is rewritten from the source's thumbnail",
  );
  expect(server.edits).toEqual([]);

  await click(within("Go back to the source's thumbnail?", "Delete the uploaded artwork"));
  await settle();
  expect(server.edits).toEqual(["DELETE 3"]);
  expect(status()).toContain("The cover comes from the source's thumbnail again.");
  expect(queryText("p", "The cover is made from the source's thumbnail.")).toBeTruthy();
});

test("an image over 10 MiB is refused before anything is sent", async () => {
  await open(detail(3));
  await chooseFile("synthetic-huge.png", ARTWORK_MAX_BYTES + 1);
  expect(alertText()).toContain("The artwork was not replaced. The image is larger than 10 MiB.");
  expect(button("Use this image").disabled).toBe(true);
  expect(server.edits).toEqual([]);
});

test("an upload the server refuses says why", async () => {
  await open(detail(3));
  server.refuseEdit = {
    status: 422,
    body: {
      code: "artwork.unreadable",
      message: "The file cannot be used as artwork.",
      hint: "Upload the image as a JPEG or PNG file.",
      retryable: false,
      fields: [],
    },
  };
  await chooseFile("synthetic-broken.png");
  await click(button("Use this image"));
  expect(alertText()).toContain("The artwork was not replaced. The file cannot be used as artwork.");
});

test("a performance with no image says it has no cover", async () => {
  await open(detail(3, { artwork: { origin: null, version: null } }));
  expect(document.querySelector("img.archive-cover")).toBeNull();
  expect(queryText("p", "No cover: the source gave no thumbnail, and no image has been uploaded.")).toBeTruthy();
});

// What the Artwork section says about the cover.
function coverText(): string {
  return document.querySelector(".archive-artwork p")?.textContent?.trim() ?? "";
}

test("after a restore, a missing thumbnail is not called one the source never gave (#451)", async () => {
  await open(detail(3, { artwork: { origin: null, version: null, thumbnail_missing: "gone" } }));
  expect(document.querySelector("img.archive-cover")).toBeNull();
  const said = coverText();
  expect(said).toMatch(/^No cover on this server: the source's thumbnail was kept with the downloaded audio, which is gone/);
  expect(said).toContain("The cover already in the library is not changed.");
  expect(said).toContain("Download the recording again to get the thumbnail back, or upload an image.");
  expect(said).not.toContain("the source gave no thumbnail");
});

test("a thumbnail gone with audio that cannot be downloaded again asks for an upload (#451)", async () => {
  const base = detail(3);
  await open(
    detail(3, {
      artwork: { origin: null, version: null, thumbnail_missing: "gone" },
      source_audio: { ...base.source_audio, kept: false, downloadable: false },
    }),
  );
  expect(coverText()).toMatch(/^No cover on this server: .* Upload an image to give it a cover\.$/);
});

test("before the download, the thumbnail is said to come with it (#451)", async () => {
  await open(detail(3, { artwork: { origin: null, version: null, thumbnail_missing: "not_downloaded" } }));
  expect(queryText("p", "No cover yet: the source's thumbnail comes with the download.")).toBeTruthy();
});

test("a performance in the trash offers no edits", async () => {
  await open(detail(3, { state: "deleted", deleted_at: "2026-11-02T12:00:00Z" }));
  expect(queryText("button", "Edit the details")).toBeUndefined();
  expect(document.querySelector('input[type="file"]')).toBeNull();
});
