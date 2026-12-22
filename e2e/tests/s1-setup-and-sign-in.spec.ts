// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// S1 (PRD-0001): from a fresh install to a signed-in, empty Archive, through
// the real UI. The setup token comes from `serve`'s log, as a person would
// copy it (SETUP-1, SETUP-2). The wizard then creates the first library in a
// folder of the instance's own (SETUP-5, LIB-3), which the S2 test builds on. Home Assistant's app mode is not here: its
// requests must come from the Supervisor's address, which a browser cannot
// send from; the server tests and the check on the Home Assistant VM cover it.

import { chmod, mkdir, readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { ADMINISTRATOR, expect, test } from "../harness/fixtures";

// The library's marker file, which the local storage driver writes (PUB-8).
const MARKER = ".boardtape-library";
// It names the storage instance by its random id (ADR-0027).
const INSTANCE_ID = /^[0-9a-f]{32}$/;

// A folder for a library, on the server's filesystem: inside the instance's
// temporary data directory, which goes when the instance stops.
async function libraryFolder(dataDir: string, name: string): Promise<string> {
  const folder = join(dataDir, name);
  await mkdir(folder);
  return folder;
}

test("a fresh instance is set up and opens on the empty Archive, signed in", async ({ page, instance }) => {
  expect(instance.setupToken, "serve prints a setup token before setup").toBeTruthy();

  // Before setup, every page leads to the wizard.
  await page.goto("/");
  await expect(page).toHaveURL(/\/setup$/);
  await expect(page.getByRole("heading", { level: 1, name: "Set up Boardtape" })).toBeVisible();

  await page.getByLabel("Setup token").fill(instance.setupToken!);
  await page.getByLabel("Username").fill(ADMINISTRATOR.username);
  await page.getByLabel("Password", { exact: true }).fill(ADMINISTRATOR.password);
  await page.getByLabel("Confirm the password").fill(ADMINISTRATOR.password);
  await page.getByRole("button", { name: "Create the administrator" }).click();

  // Setup signs the administrator in, with no sign-in page, and offers the
  // first library (SETUP-5).
  await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toBeVisible();
  await expect(page).toHaveURL(/\/setup\/library$/);
  const folder = await libraryFolder(instance.dataDir, "library");
  await page.getByLabel("Name").fill("Synthetic Sets");
  await page.getByLabel("Folder").fill(folder);
  await page.getByRole("button", { name: "Create the library" }).click();

  // Then the Archive.
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page).toHaveURL(/\/archive$/);
  await expect(page.getByText("The archive is empty.")).toBeVisible();
  await expect(page.getByText(`Signed in as ${ADMINISTRATOR.username}`)).toBeVisible();

  // The library exists, and its folder holds the marker naming its storage instance.
  const libraries = await page.request.get("/api/v1/libraries");
  expect(libraries.status()).toBe(200);
  const [library] = ((await libraries.json()) as { items: { name: string; storage: { id: number; plugin: string } }[] }).items;
  expect(library.name).toBe("Synthetic Sets");
  expect(library.storage.plugin).toBe("local");
  const marker = JSON.parse(await readFile(join(folder, MARKER), "utf8")) as { instance: string };
  expect(marker.instance).toMatch(INSTANCE_ID);

  // Signed in for real: the session survives a reload.
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();

  // Setup is done: the wizard's addresses lead back to the Archive.
  for (const address of ["/setup", "/setup/library"]) {
    await page.goto(address);
    await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Set up Boardtape" })).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toHaveCount(0);
  }
});

test("the first library can be skipped, and is offered again at its address", async ({ page, instance }) => {
  await page.goto("/");
  await page.getByLabel("Setup token").fill(instance.setupToken!);
  await page.getByLabel("Username").fill(ADMINISTRATOR.username);
  await page.getByLabel("Password", { exact: true }).fill(ADMINISTRATOR.password);
  await page.getByLabel("Confirm the password").fill(ADMINISTRATOR.password);
  await page.getByRole("button", { name: "Create the administrator" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toBeVisible();

  await page.getByRole("button", { name: "Skip for now" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  const libraries = await page.request.get("/api/v1/libraries");
  expect(((await libraries.json()) as { items: unknown[] }).items).toEqual([]);

  await page.goto("/setup/library");
  await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toBeVisible();
});

test("a folder that holds another library is refused, and another folder is taken", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  const taken = await libraryFolder(instance.dataDir, "taken");
  const other = `${JSON.stringify({ format: 1, instance: "999" })}\n`;
  await writeFile(join(taken, MARKER), other);
  const free = await libraryFolder(instance.dataDir, "free");

  await page.goto("/setup/library");
  await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toBeVisible();
  await page.getByLabel("Folder").fill(taken);
  await page.getByRole("button", { name: "Create the library" }).click();
  // The driver's own message and hint: there is no adopt step in v0.1.
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("already holds another Boardtape library");
  await expect(alert).toContainText(`remove its ${MARKER} file first`);
  await expect(page.getByLabel("Folder")).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("Folder")).toBeFocused();

  await page.getByLabel("Folder").fill(free);
  await page.getByRole("button", { name: "Create the library" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();

  // One storage instance, pointed at the folder taken; the other marker is untouched.
  const instances = await page.request.get("/api/v1/plugins/instances?kind=storage");
  const items = ((await instances.json()) as { items: { id: number; config: { root: string } }[] }).items;
  expect(items.map((i) => i.config.root)).toEqual([free]);
  expect(await readFile(join(taken, MARKER), "utf8")).toBe(other);
  const marker = JSON.parse(await readFile(join(free, MARKER), "utf8")) as { instance: string };
  expect(marker.instance).toMatch(INSTANCE_ID);
});

test("a folder Boardtape cannot write to is refused and named, and the form says the path is the server's (LIB-3)", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  // A superuser writes through any mode, so there the folder would be taken.
  test.skip(process.getuid?.() === 0, "the server runs as root, which can write to any folder");
  const locked = await libraryFolder(instance.dataDir, "locked");
  await chmod(locked, 0o555);
  const free = await libraryFolder(instance.dataDir, "writable");
  try {
    await page.goto("/setup/library");
    await expect(page.getByRole("heading", { level: 1, name: "Create the first library" })).toBeVisible();
    // The path is the server's, and in a container the container's.
    await expect(page.getByText("as the server sees it. If Boardtape runs in a container, this is the path inside the container")).toBeVisible();

    await page.getByLabel("Folder").fill(locked);
    await page.getByRole("button", { name: "Create the library" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toContainText(`cannot write ${MARKER} in the library folder ${locked}: permission denied`);
    await expect(alert).toContainText("Check that the Boardtape user can write to the library.");
    await expect(page.getByLabel("Folder")).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByLabel("Folder")).toBeFocused();
    expect(await readdir(locked)).toEqual([]);

    await page.getByLabel("Folder").fill(free);
    await page.getByRole("button", { name: "Create the library" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  } finally {
    // So that the instance's temporary directory can be removed.
    await chmod(locked, 0o755);
  }
  const instances = await page.request.get("/api/v1/plugins/instances?kind=storage");
  const items = ((await instances.json()) as { items: { config: { root: string } }[] }).items;
  expect(items.map((i) => i.config.root)).toEqual([free]);
});

test("the administrator signs out and back in", async ({ page, administrator }) => {
  await page.goto("/archive");
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();

  // A wrong password is refused, and the page stays on sign-in (AUTH-1).
  await page.getByLabel("Username").fill(administrator.username);
  await page.getByLabel("Password").fill("not-the-password-0123");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();

  await page.getByLabel("Password").fill(administrator.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  // The screen first asked for.
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page.getByText(`Signed in as ${administrator.username}`)).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
});

test("a signed-in browser opens on the Archive", async ({ page, signedIn }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page.getByText(`Signed in as ${signedIn.username}`)).toBeVisible();
});
