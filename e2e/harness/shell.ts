// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the frame around every screen shows, at any width.

import { expect, type Page } from "@playwright/test";

// Below 40rem the masthead keeps Sign out and drops "Signed in as" (the
// `.account-user` rule in web/src/styles.css), for room.
const MASTHEAD_DROPS_THE_NAME_BELOW = 640;

// The masthead shows that `username` is signed in: by name where there is room
// for it, and by Sign out alone where there is not.
export async function expectSignedIn(page: Page, username: string): Promise<void> {
  const name = page.getByText(`Signed in as ${username}`);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  if ((page.viewportSize()?.width ?? Infinity) < MASTHEAD_DROPS_THE_NAME_BELOW) {
    await expect(name).toBeAttached();
    await expect(name).toBeHidden();
  } else {
    await expect(name).toBeVisible();
  }
}

// Opens Ingest once it has read the libraries, as a person sees it before
// typing an address: the field, and the one library it adds to. Typed sooner,
// within a millisecond of the page loading, the address was lost once in 16
// runs in WebKit under load, for a reason not found (pull request #417).
export async function openIngest(page: Page, library = "Synthetic Sets"): Promise<void> {
  await page.goto("/ingest");
  await expect(page.getByLabel("Address", { exact: true })).toBeEditable();
  await expect(page.getByText(`Library: ${library}`)).toBeVisible();
}
