// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-2 (PRD-0001) with a library whose name is one long word, and a performer's
// that is another (#579): the name breaks where it stands, so no screen scrolls
// sideways, standalone or in the look it has inside Home Assistant, from a
// phone's width to a desktop's. The list of Activity is left out: it is #575's,
// whose test has the same library name in it. All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext, Frame, Page } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS, type FilledArchive } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import type { Instance } from "../harness/instance";
import { screens, settled, sideways, type Screen } from "../harness/screens";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
test.setTimeout(PUBLISHED_WITHIN_MS + 75_000);

const LIBRARY = "SyntheticUnbrokenLibraryNameLongerThanItsColumn";
const PERFORMER = "SyntheticUnbrokenPerformerNameLongerThanItsColumn";
// 672 and 673 are on both sides of where tables become cards.
const WIDTHS = [360, 672, 673, 768, 820, 940, 1024, 1184];
const PLACES = ["standalone", "inside Home Assistant"] as const;
type Place = (typeof PLACES)[number];

const PLAYLIST = "https://fake.invalid/playlist/synthetic-playlist";
const TRACKLIST = {
  schema: "superset.tracklist/1",
  youtube_id: "BTsynth0009",
  set_title: "Synthetic Pasted Set",
  dj: "Synthetic DJ",
  tracks: [{ number: "1", timestamp: "0:00", artist: "Synthetic One", title: "First Tune" }],
};

// Gives the archive's library its long name, and the player to tell, and the
// performance its performer's.
async function rename(
  request: APIRequestContext,
  { libraryId, performanceId, playerId }: FilledArchive,
): Promise<void> {
  const renamed = await request.patch(`/api/v1/libraries/${libraryId}`, {
    data: { name: LIBRARY, player_instance_ids: [playerId] },
  });
  expect(renamed.status(), await renamed.text()).toBe(200);
  const edited = await request.patch(`/api/v1/performances/${performanceId}`, { data: { performer: PERFORMER } });
  expect(edited.status(), await edited.text()).toBe(200);
}

// With a second library, each screen that needs one asks for it.
async function addLibrary(request: APIRequestContext, instance: Instance, playerId: number): Promise<void> {
  const root = join(instance.dataDir, "second-library");
  await mkdir(root);
  const storage = await request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Second", config: { root } },
  });
  expect(storage.status(), await storage.text()).toBe(201);
  const { id } = (await storage.json()) as { id: number };
  const library = await request.post("/api/v1/libraries", {
    data: { name: `${LIBRARY}Two`, storage_instance_id: id, player_instance_ids: [playerId] },
  });
  expect(library.status(), await library.text()).toBe(201);
}

async function open(page: Page, place: Place, [path, text]: Screen): Promise<Page | Frame> {
  let ui: Page | Frame = page;
  if (place === "inside Home Assistant") ui = await openInHomeAssistant(page, path, LIGHT);
  else await page.goto(path);
  await settled(ui, text);
  return ui;
}

async function fits(page: Page, ui: Page | Frame, what: string): Promise<void> {
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    expect.soft(await sideways(ui), `${what} at ${width} scrolls sideways`).toBe(0);
  }
}

test("no screen scrolls sideways with a long library name and a long performer name", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  await rename(page.request, filled);
  for (const place of PLACES) {
    for (const screen of screens(filled).filter(([path]) => path !== "/activity")) {
      const ui = await open(page, place, screen);
      // The whole names are there, not a part of them (ARC-6).
      if (screen[0] === "/archive") {
        await expect(ui.getByRole("cell", { name: LIBRARY, exact: true })).toBeVisible();
        await expect(ui.getByRole("cell", { name: PERFORMER, exact: true })).toBeVisible();
      }
      await fits(page, ui, `${screen[0]} ${place}`);
    }
  }
});

test("neither does Ingest at its later steps, nor a screen that lists two such libraries", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  await rename(page.request, filled);
  const ingest: Screen = ["/ingest", "Or paste the tracklist"];

  for (const place of PLACES) {
    const ui = await open(page, place, ingest);
    await ui.getByRole("textbox", { name: "Address", exact: true }).fill(PLAYLIST);
    await ui.getByRole("button", { name: "Preview", exact: true }).click();
    await expect(ui.getByRole("button", { name: `Add 1 recording to ${LIBRARY}` })).toBeVisible();
    await ui.getByLabel("Or paste the tracklist").fill(JSON.stringify(TRACKLIST));
    await ui.getByRole("button", { name: "Read the pasted tracklist" }).click();
    await expect(ui.getByText("The performance it is for")).toBeVisible();
    await fits(page, ui, `a preview and a tracklist, ${place},`);

    await ui.getByRole("button", { name: "Subscribe", exact: true }).click();
    const form = ui.getByRole("form", { name: `Subscribe to ${LIBRARY}` });
    await expect(form).toBeVisible();
    await fits(page, ui, `the form to subscribe, ${place},`);
    if (place === "standalone") {
      await form.getByRole("button", { name: "Subscribe", exact: true }).click();
      await expect(ui.getByText(`${LIBRARY} is subscribed to`)).toBeVisible();
      await fits(page, ui, "what subscribing did");
    }
  }

  await addLibrary(page.request, instance, filled.playerId);
  const listing: Screen[] = [
    ingest,
    ["/archive", "Published"],
    ["/settings/players", `${LIBRARY}, ${LIBRARY}Two`],
    [`/settings/players/${filled.playerId}`, `${LIBRARY}Two`],
    ["/settings/subscriptions", `Library: ${LIBRARY}`],
  ];
  for (const place of PLACES) {
    for (const screen of listing) {
      await fits(page, await open(page, place, screen), `${screen[0]} ${place}, two libraries,`);
    }
  }
});
