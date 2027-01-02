// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The screens, their order and their addresses (PRD-0001 PD-2, CFG-1): the UI
// opens on the Archive; subscriptions are listed and managed there (SUB-4); the
// sections of Settings stand under headings; and the bookmarklet's addresses
// (ADR-0004), which bookmarks hold, lead to Add, with a tracklist or without.
// All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

import type { Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant, PANEL } from "../harness/home-assistant";
import type { Instance } from "../harness/instance";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });

const PLAYLIST = "https://fake.invalid/playlist/synthetic-playlist";
const EXPORT = {
  schema: "superset.tracklist/1",
  youtube_id: "BTsynth0009",
  set_title: "Synthetic Handed Set",
  dj: "Synthetic DJ",
  tracks: [{ number: "1", timestamp: "0:00", artist: "Synthetic One", title: "First Tune" }],
};
const TRACKLIST = `#tracklist=${gzipSync(JSON.stringify(EXPORT)).toString("base64url")}`;
const DID_NOT_COME = "The tracklist did not come with the bookmarklet.";

async function createLibrary(page: Page, instance: Instance): Promise<void> {
  const root = join(instance.dataDir, "library");
  await mkdir(root);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root } },
  });
  expect(storage.status(), await storage.text()).toBe(201);
  const { id } = (await storage.json()) as { id: number };
  const library = await page.request.post("/api/v1/libraries", {
    data: { name: "Synthetic Sets", storage_instance_id: id },
  });
  expect(library.status(), await library.text()).toBe(201);
}

test("the UI opens on the Archive, and the screens are Archive, Add, Activity and Settings in that order", async ({
  page,
  signedIn,
}) => {
  void signedIn;
  await page.goto("/");
  await expect(page).toHaveURL(/\/archive$/);
  const screens = page.getByRole("navigation", { name: "Screens" }).getByRole("link");
  await expect(screens).toHaveText(["Archive", "Add", "Activity", "Settings"]);
  for (const name of ["Add", "Activity", "Settings", "Archive"]) {
    await screens.filter({ hasText: name }).click();
    await expect(page.getByRole("heading", { level: 1, name, exact: true })).toBeFocused();
    await expect(screens.and(page.locator("[aria-current]"))).toHaveText([name]);
  }
});

test("the bookmarklet's addresses lead to Add, with no tracklist, with one, and with a reason there is none", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await createLibrary(page, instance);
  for (const address of ["/ingest", "/ingest/bookmarklet"]) {
    for (const [fragment, shown] of [
      ["", null],
      [TRACKLIST, "First Tune"],
      ["#paste=error", DID_NOT_COME],
    ] as const) {
      // From another page: a change of the fragment alone would not load it.
      await page.goto("/activity");
      await page.goto(address + fragment);
      await expect(page.getByRole("heading", { level: 1, name: "Add", exact: true })).toBeVisible();
      await expect(page.getByLabel("Address", { exact: true })).toBeEditable();
      await expect(page).toHaveURL(`${instance.url}/add`);
      if (shown) await expect(page.getByText(shown).first()).toBeVisible();
      else await expect(page.getByText(DID_NOT_COME)).toHaveCount(0);
      // It leaves no entry of its own to be sent on from.
      await page.goBack();
      await expect(page).toHaveURL(`${instance.url}/activity`);
    }
  }
});

test("inside Home Assistant, the old address with no tracklist leads to Add too", async ({ page, instance, signedIn }) => {
  void signedIn;
  await createLibrary(page, instance);
  const frame = await openInHomeAssistant(page, "/ingest", LIGHT, { address: true });
  await expect(frame.getByRole("heading", { level: 1, name: "Add", exact: true })).toBeVisible();
  await expect(frame.getByText(DID_NOT_COME)).toHaveCount(0);
  await expect(page).toHaveURL(`${instance.url}${PANEL}/add`);
});

test("a subscription made on Add is listed on the Archive, and paused, resumed, run and deleted there", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await createLibrary(page, instance);
  const source = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "source", plugin: STAND_IN.plugin, name: "Synthetic Source" },
  });
  expect(source.status(), await source.text()).toBe(201);
  await page.goto("/add");
  await page.getByLabel("Address", { exact: true }).fill(PLAYLIST);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByRole("button", { name: "Subscribe", exact: true }).click();
  await page.getByRole("form", { name: /^Subscribe to / }).getByRole("button", { name: "Subscribe", exact: true }).click();
  await page.getByRole("link", { name: "Manage subscriptions in the Archive" }).click();
  await expect(page).toHaveURL(/\/archive\/subscriptions(\/\d+)?$/);
  // From another screen the page's heading takes the focus; between the
  // Archive's tabs, by keyboard here, the heading of the one that opens.
  const archive = page.getByRole("heading", { level: 1, name: "Archive" });
  await expect(archive).toBeFocused();
  const heading = page.getByRole("heading", { level: 2, name: "Subscriptions" });
  const tabs = page.getByRole("navigation", { name: "Archive sections" });
  await tabs.getByRole("link", { name: "Recordings" }).press("Enter");
  await expect(page).toHaveURL(/\/archive$/);
  await expect(archive).toBeFocused();
  await tabs.getByRole("link", { name: "Subscriptions" }).press("Enter");
  await expect(heading).toBeFocused();
  await page.reload();
  await expect(tabs.getByRole("link", { name: "Subscriptions" })).toHaveAttribute("aria-current", "page");

  await page.getByRole("button", { name: /^Pause / }).click();
  await expect(page.getByText(/^Paused .*\.$/)).toBeVisible();
  await page.getByRole("button", { name: /^Resume / }).click();
  await expect(page.getByText(/^Resumed .*\.$/)).toBeVisible();
  // Once the check that subscribing queued has ended, another can start.
  await page.getByRole("button", { name: /^Run .* now$/ }).click();
  await expect(page.getByText(/^Checking .* now\.$/)).toBeVisible();
  await page.getByRole("button", { name: /^Delete / }).click();
  await page.getByRole("dialog").getByRole("button", { name: /^Delete/ }).click();
  await expect(page.getByText("No subscriptions yet.")).toBeVisible();
});

test("the sections of Settings are grouped under headings", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings");
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  for (const [group, names] of [
    ["Where recordings go", ["Libraries"]],
    ["Where they play", ["Players"]],
    ["Where they come from", ["Sources", "Bookmarklet"]],
    ["Keeping it safe", ["Security"]],
    ["When something is wrong", ["Diagnostics"]],
    ["Advanced", ["Plugins"]],
  ] as const) {
    await expect(sections.getByRole("heading", { level: 2, name: group })).toBeVisible();
    await expect(sections.getByRole("list", { name: group }).getByRole("link")).toHaveText([...names]);
  }
});
