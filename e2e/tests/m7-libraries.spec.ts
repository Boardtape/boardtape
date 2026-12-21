// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The libraries' section of Settings, on the real server (PRD-0001 LIB-1 to
// LIB-5, PUB-6, PUB-12, HA-3): a library's layout is changed, and its published
// files move only when that is asked for; and inside Home Assistant's frame,
// which is a stand-in (harness/home-assistant.ts), Ingest leads from no library
// to a first one. All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import { publishSet, PUBLISHED_WITHIN_MS } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant, PANEL } from "../harness/home-assistant";
import { libraryFiles } from "../harness/library-files";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

const MOVED_WITHIN_MS = 15_000;

test("a layout is changed, and the files move when that is pressed", async ({ page, instance, signedIn }) => {
  void signedIn;
  test.setTimeout(PUBLISHED_WITHIN_MS + MOVED_WITHIN_MS + 30_000);
  const { libraryId, folder } = await publishSet(page.request, instance);
  const before = await libraryFiles(folder);
  expect(Object.keys(before).length).toBeGreaterThan(1);

  await page.goto("/settings/libraries");
  await page.getByRole("link", { name: "Edit Synthetic Sets" }).click();
  await expect(page).toHaveURL(new RegExp(`/settings/libraries/${libraryId}$`));
  await expect(page.getByText(folder)).toBeVisible();
  const move = page.getByRole("button", { name: "Move files to new layout" });
  await page.getByLabel("Name", { exact: true }).fill("Moved Sets");
  await page.getByLabel("Layout", { exact: true }).fill("Moved/{performer} - {title}.m4a");
  await expect(page.getByText(/^Moved\/.+\.cue$/)).toBeVisible();
  await expect(move).toBeDisabled();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Files that are already published have not moved")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Moved Sets" })).toBeVisible();
  // Saving queued nothing.
  const jobs = await page.request.get("/api/v1/jobs");
  expect(((await jobs.json()) as { items: { kind: string }[] }).items.map((j) => j.kind)).not.toContain(
    "library.relayout",
  );
  expect(await libraryFiles(folder)).toEqual(before);

  await move.click();
  await expect
    .poll(async () => Object.keys(await libraryFiles(folder)).every((f) => /^Moved\/[^/]+$/.test(f)), {
      timeout: MOVED_WITHIN_MS,
      intervals: [250],
    })
    .toBe(true);
  expect(Object.keys(await libraryFiles(folder))).toHaveLength(Object.keys(before).length);
  await page.getByRole("link", { name: "The move in Activity" }).click();
  await expect(page).toHaveURL(/\/activity\/[0-9]+$/);
  await expect(page.getByText("Move files to new layout").first()).toBeVisible();
});

test("inside Home Assistant, Ingest leads from no library to a first one", async ({ page, instance, signedIn }) => {
  void signedIn;
  const folder = join(instance.dataDir, "library");
  const frame = await openInHomeAssistant(page, "/ingest", LIGHT, { address: true });
  await expect(frame.getByText("There is no library to add recordings to yet.")).toBeVisible();
  await frame.getByRole("link", { name: "Create a library" }).click();
  await expect(page).toHaveURL(new RegExp(`${PANEL}/settings/libraries/new$`));
  await expect(frame.getByRole("heading", { name: "Create the first library" })).toBeVisible();

  // A folder that is not there is refused in the server's words, and the form is kept.
  const field = frame.getByLabel("Folder", { exact: true });
  await field.fill(folder);
  const create = frame.getByRole("button", { name: "Create the library" });
  await create.click();
  await expect(frame.getByRole("alert")).toContainText(folder);
  await expect(field).toHaveValue(folder);

  await mkdir(folder);
  await create.click();
  await expect(page).toHaveURL(new RegExp(`${PANEL}/settings/libraries/[0-9]+$`));
  await expect(frame.getByText("Created Library.")).toBeVisible();
  const { items } = (await (await page.request.get("/api/v1/libraries")).json()) as { items: { name: string }[] };
  expect(items.map((l) => l.name)).toEqual(["Library"]);
  // The refusal left no storage behind.
  const instances = await page.request.get("/api/v1/plugins/instances");
  const kinds = ((await instances.json()) as { items: { kind: string }[] }).items.map((i) => i.kind);
  expect(kinds.filter((k) => k === "storage")).toHaveLength(1);

  await frame.getByRole("link", { name: "Ingest", exact: true }).last().click();
  await expect(page).toHaveURL(new RegExp(`${PANEL}/ingest$`));
  await expect(frame.getByLabel("Address", { exact: true })).toBeVisible();
});
