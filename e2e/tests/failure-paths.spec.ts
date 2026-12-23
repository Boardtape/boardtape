// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The main way each screen fails, on the real server: an address that names
// nothing, in the Archive and in Activity; a file Ingest cannot read; a name
// Settings refuses; and a session that ended underneath an open screen. Each
// says what happened in words, keeps the way on, and changes nothing. With the
// other browser tests these run in every engine, at desktop width and at 360
// pixels. All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { APIRequestContext } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import type { Instance } from "../harness/instance";

async function library(request: APIRequestContext, instance: Instance, name: string): Promise<number> {
  const root = join(instance.dataDir, name.toLowerCase().replace(/\s+/g, "-"));
  await mkdir(root);
  const storage = await request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name, config: { root } },
  });
  expect(storage.status(), await storage.text()).toBe(201);
  const created = await request.post("/api/v1/libraries", {
    data: { name, storage_instance_id: ((await storage.json()) as { id: number }).id },
  });
  expect(created.status(), await created.text()).toBe(201);
  return ((await created.json()) as { id: number }).id;
}

async function jobs(request: APIRequestContext): Promise<unknown[]> {
  return ((await (await request.get("/api/v1/jobs")).json()) as { items: unknown[] }).items;
}

test("a performance that does not exist says so, and the way back leads to the Archive", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/archive/987654");
  await expect(page.getByRole("heading", { level: 1, name: "Performance not found" })).toBeVisible();
  await expect(page.getByText("There is no performance 987654. It may have been removed from the archive.")).toBeVisible();
  await page.getByRole("link", { name: "Back to the Archive" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page).toHaveURL(/\/archive$/);
});

test("a job that does not exist says so, with why, and the way back leads to Activity", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/activity/987654");
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("There is no job 987654.");
  await expect(alert).toContainText("It may have been removed after 90 days.");
  await page.getByRole("link", { name: "All activity" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
  await expect(page).toHaveURL(/\/activity$/);
});

test("a file Ingest cannot read as a tracklist is refused in words, and nothing is queued", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await library(page.request, instance, "Synthetic Sets");
  await page.goto("/ingest");
  await expect(page.getByText("Library: Synthetic Sets").first()).toBeVisible();
  await page.getByLabel("Tracklist file").setInputFiles({
    name: "notes.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("0:00 Synthetic One - First Tune\n"),
  });
  const tracklist = page.getByRole("region", { name: "Attach a tracklist" });
  await expect(tracklist).toContainText("The tracklist was not read.");
  await expect(tracklist).toContainText("This is not a tracklist Boardtape can read.");
  await expect(tracklist.getByRole("button", { name: /^Attach/ })).toHaveCount(0);
  expect(await jobs(page.request)).toEqual([]);

  // The form is still there for another file.
  await expect(page.getByLabel("Tracklist file")).toBeEnabled();
});

test("a library name that is taken is refused beside the name, which takes the focus", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await library(page.request, instance, "Synthetic Sets");
  const folder = join(instance.dataDir, "more");
  await mkdir(folder);
  await page.goto("/settings/libraries/new");
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Sets");
  await page.getByLabel("Folder", { exact: true }).fill(folder);
  // Once the layout's example is there, which moves the button (m7-libraries.spec.ts).
  await expect(page.getByText(/^For example, /)).toBeVisible();
  await page.getByRole("button", { name: "Create the library" }).click();
  const name = page.getByLabel("Name", { exact: true });
  await expect(name).toHaveAttribute("aria-invalid", "true");
  await expect(name).toBeFocused();
  await expect(page.getByLabel("Folder", { exact: true })).not.toHaveAttribute("aria-invalid", "true");
  const libraries = (await (await page.request.get("/api/v1/libraries")).json()) as { items: { name: string }[] };
  expect(libraries.items.map((l) => l.name)).toEqual(["Synthetic Sets"]);

  // Another name is taken.
  await name.fill("Synthetic Encores");
  await page.getByRole("button", { name: "Create the library" }).click();
  await expect(page.getByRole("heading", { name: "Synthetic Encores" })).toBeVisible();
});

test("a session that ended under an open screen asks to sign in, and returns to the screen asked for", async ({
  page,
  administrator,
  signedIn,
}) => {
  void signedIn;
  // The Archive shows its heading before its own requests return. Ending the
  // session while they are on their way would let the Archive, not the link,
  // find it ended (as it should, and sooner in WebKit, whose requests are
  // slower), so the screen is let finish first.
  const loaded = Promise.all(
    ["/api/v1/libraries", "/api/v1/performances"].map((path) =>
      page.waitForResponse((response) => new URL(response.url()).pathname === path && response.ok()),
    ),
  );
  await page.goto("/archive");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await loaded;
  // Signed out elsewhere: the session's cookie is gone. The next request the
  // screen makes finds it ended.
  await page.context().clearCookies();
  await page.getByRole("link", { name: "Activity" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await page.getByLabel("Username").fill(administrator.username);
  await page.getByLabel("Password").fill(administrator.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
  await expect(page).toHaveURL(/\/activity$/);
});
