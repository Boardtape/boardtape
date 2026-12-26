// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The security section of Settings, on the real server (PRD-0001 AUTH-5,
// AUTH-7, AUTH-9): the password is changed, which signs other browsers out;
// other browsers are signed out on request; an API key is made, shown once,
// used and revoked; and the audit log, newest first, records each of these.
// Inside Home Assistant the section shows Boardtape's own port, with the
// password that signs in there, then the keys and the audit log.
// Home Assistant is a stand-in (harness/home-assistant.ts).

import type { APIRequestContext } from "@playwright/test";

import { expect, test, type Administrator } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";

const NEW_PASSWORD = "synthetic-new-password-4567";

// Another browser, signed in as `who`: a request context with cookies of its own.
async function anotherBrowser(
  playwright: { request: { newContext(options: { baseURL: string }): Promise<APIRequestContext> } },
  url: string,
  who: Administrator,
): Promise<APIRequestContext> {
  const other = await playwright.request.newContext({ baseURL: url });
  const response = await other.post("/api/v1/auth/sign-in", { data: who });
  expect(response.status(), await response.text()).toBe(204);
  return other;
}

test("the password is changed, and other browsers are signed out", async ({ page, instance, playwright, signedIn }) => {
  const other = await anotherBrowser(playwright, instance.url, signedIn);
  const another = await anotherBrowser(playwright, instance.url, signedIn);
  try {
    await page.goto("/settings/security");
    await expect(page.getByRole("heading", { level: 2, name: "Security" })).toBeVisible();

    // The rule is said before the form is sent (AUTH-2), and checked here first.
    await expect(page.getByLabel("New password", { exact: true })).toHaveAccessibleDescription(/At least 12 characters/);
    await page.getByLabel("Current password").fill("not-the-synthetic-password");
    await page.getByLabel("New password", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Confirm the new password").fill(NEW_PASSWORD);
    await page.getByRole("button", { name: "Change password" }).click();
    await expect(page.getByLabel("Current password")).toHaveAccessibleDescription(/current password is not correct/);
    await expect(page.getByLabel("Current password")).toBeFocused();
    expect((await other.get("/api/v1/auth/session")).status()).toBe(200);

    await page.getByLabel("Current password").fill(signedIn.password);
    await page.getByRole("button", { name: "Change password" }).click();
    await expect(page.getByText("Your password is changed.")).toBeVisible();
    await expect(page.getByLabel("Current password")).toHaveValue("");

    // This browser stays signed in; the others are not (AUTH-5).
    expect((await page.request.get("/api/v1/auth/session")).status()).toBe(200);
    expect((await other.get("/api/v1/auth/session")).status()).toBe(401);
    expect((await another.get("/api/v1/auth/session")).status()).toBe(401);
    const refused = await other.post("/api/v1/auth/sign-in", { data: signedIn });
    expect(refused.status()).toBe(401);

    // Signing out every other browser, on request: one signed in with the new password.
    const later = await anotherBrowser(playwright, instance.url, { ...signedIn, password: NEW_PASSWORD });
    await page.getByRole("button", { name: "Sign out every other browser" }).click();
    await expect(page.getByText("Signed out one other browser.")).toBeVisible();
    expect((await later.get("/api/v1/auth/session")).status()).toBe(401);
    await later.dispose();

    const log = page.getByRole("table", { name: "Audit log, newest first" });
    await expect(log.getByRole("row").nth(1)).toContainText("Ended the other sessions");
    // The two browsers above, and the one the fixture's setup signed in.
    await expect(log.getByRole("row").filter({ hasText: "Changed the password" })).toContainText("Sessions ended: 3");

    // And this browser, last.
    await page.getByRole("button", { name: "Sign out of this browser" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  } finally {
    await other.dispose();
    await another.dispose();
  }
});

test("an API key is shown once, works as its user, and stops working once revoked", async ({
  page,
  instance,
  playwright,
  signedIn,
}) => {
  void signedIn;
  await page.goto("/settings/security");
  await expect(page.getByRole("table", { name: "API keys, newest first" })).toContainText("No API keys.");

  await page.getByLabel("Name of a new key").fill("Synthetic script");
  await page.getByRole("button", { name: "Create key" }).click();
  const panel = page.getByRole("region", { name: "Copy the new key Synthetic script now" });
  await expect(panel.getByRole("heading")).toBeFocused();
  await expect(panel).toContainText("This is the only time it is shown.");
  const key = await panel.getByLabel("The new key").inputValue();
  expect(key.length).toBeGreaterThan(20);

  // The key acts as its user, from a client with no session (AUTH-7).
  const script = await playwright.request.newContext({
    baseURL: instance.url,
    extraHTTPHeaders: { Authorization: `Bearer ${key}` },
  });
  try {
    expect((await script.get("/api/v1/libraries")).status()).toBe(200);
    // But not for the session's own routes.
    expect((await script.get("/api/v1/auth/keys")).status()).toBe(403);

    const keys = page.getByRole("table", { name: "API keys, newest first" });
    await expect(keys).toContainText("Synthetic script");
    await panel.getByRole("button", { name: "I have copied it" }).click();
    await expect(panel).toHaveCount(0);
    expect(await page.content()).not.toContain(key);

    // Opened again, the section never shows it: the server cannot give it.
    await page.reload();
    await expect(keys).toContainText("Synthetic script");
    expect(await page.content()).not.toContain(key);

    // Used, the key says so.
    await expect(keys.getByRole("row").nth(1)).not.toContainText("Never");

    await page.getByRole("button", { name: "Revoke Synthetic script" }).click();
    const dialog = page.getByRole("dialog", { name: "Revoke Synthetic script?" });
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
    await dialog.getByRole("button", { name: "Revoke key" }).click();
    await expect(keys).toContainText("No API keys.");
    expect((await script.get("/api/v1/libraries")).status()).toBe(401);
  } finally {
    await script.dispose();
  }

  const log = page.getByRole("table", { name: "Audit log, newest first" });
  await expect(log.getByRole("row").nth(1)).toContainText("Revoked an API key");
  await expect(log).toContainText("Created an API key");
  await expect(log).toContainText("Name: Synthetic script");
  expect(await page.content()).not.toContain(key);
});

test("the audit log pages, newest first", async ({ page, signedIn }) => {
  void signedIn;
  // Fifty-five keys made: with the setup's entries, more than a page of fifty.
  for (let i = 1; i <= 55; i++) {
    const made = await page.request.post("/api/v1/auth/keys", { data: { name: `Synthetic key ${i}` } });
    expect(made.status(), await made.text()).toBe(201);
  }
  await page.goto("/settings/security");
  const log = page.getByRole("table", { name: "Audit log, newest first" });
  const rows = log.getByRole("row");
  // A heading row and fifty entries.
  await expect(rows).toHaveCount(51);
  await expect(rows.nth(1)).toContainText("Name: Synthetic key 55");
  await expect(rows.nth(50)).toContainText("Name: Synthetic key 6");
  await page.getByRole("button", { name: "Show older entries" }).click();
  await expect(rows.nth(51)).toContainText("Name: Synthetic key 5");
  await expect(log).toContainText("Name: Synthetic key 1");
  await expect(log).toContainText("Created the administrator");
  await expect(page.getByRole("button", { name: "Show older entries" })).toHaveCount(0);
});

test("inside Home Assistant the section shows the own port, the API keys and the audit log, and no session", async ({
  page,
  signedIn,
}) => {
  void signedIn;
  const frame = await openInHomeAssistant(page, "/settings/security", LIGHT);
  await expect(frame.getByRole("heading", { level: 2, name: "Security" })).toBeVisible();
  await expect(frame.getByText("Home Assistant signs you in here")).toBeVisible();
  await expect(frame.getByRole("heading", { level: 3 })).toHaveText(["Boardtape\u2019s own port", "API keys", "Audit log"]);
  // The stand-in's server is not in app mode: the own port is off.
  await expect(frame.getByText("It is off.")).toBeVisible();
  // This administrator has a password, so the own port's form is the change one.
  await expect(frame.getByText(`You sign in there as ${signedIn.username}.`)).toBeVisible();
  await expect(frame.getByLabel("Current password")).toHaveCount(1);
  await expect(frame.getByRole("button", { name: /Sign out/ })).toHaveCount(0);

  // A lost password is reset without the current one (ADR-0032). The form says
  // what that ends and what it leaves before it is opened. The reset itself is
  // not sent: this browser has a Boardtape session, which the server refuses.
  await expect(frame.getByText("Resetting it signs out every browser signed in as you on Boardtape\u2019s own port")).toBeVisible();
  await expect(frame.getByText("Your API keys keep working")).toBeVisible();
  await frame.getByRole("button", { name: "Reset a lost password" }).click();
  const reset = frame.getByRole("form", { name: "Reset the password without the current one" });
  await expect(reset.getByLabel("New password", { exact: true })).toBeFocused();
  await expect(reset.getByLabel("New password", { exact: true })).toHaveAccessibleDescription(/At least 12 characters/);
  expect(await frame.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
  const refused = await page.request.post("/api/v1/auth/reset-password", { data: { new_password: NEW_PASSWORD } });
  expect(refused.status(), await refused.text()).toBe(403);
  await reset.getByRole("button", { name: "Cancel" }).click();
  await expect(reset).toHaveCount(0);
  await expect(frame.getByRole("button", { name: "Reset a lost password" })).toBeFocused();

  await frame.getByLabel("Name of a new key").fill("Synthetic automation");
  await frame.getByRole("button", { name: "Create key" }).click();
  await expect(frame.getByRole("region", { name: "Copy the new key Synthetic automation now" })).toBeVisible();
  await expect(frame.getByRole("table", { name: "Audit log, newest first" })).toContainText("Created an API key");
});
