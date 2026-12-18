// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// S1 (PRD-0001): from a fresh install to a signed-in, empty Archive, through
// the real UI. The setup token comes from `serve`'s log, as a person would
// copy it (SETUP-1, SETUP-2). Home Assistant's app mode is not here: its
// requests must come from the Supervisor's address, which a browser cannot
// send from; the server tests and the check on the Home Assistant VM cover it.

import { ADMINISTRATOR, expect, test } from "../harness/fixtures";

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

  // Setup signs the administrator in: straight to the Archive, no sign-in page.
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page).toHaveURL(/\/archive$/);
  await expect(page.getByText("The archive is empty.")).toBeVisible();
  await expect(page.getByText(`Signed in as ${ADMINISTRATOR.username}`)).toBeVisible();

  // Signed in for real: the session survives a reload.
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();

  // Setup is done: the wizard's address leads back to the Archive.
  await page.goto("/setup");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Set up Boardtape" })).toHaveCount(0);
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
