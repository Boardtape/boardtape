// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The guard for unsaved edits (SET-5, #250) where the chapter editor's own test
// (m5-chapter-editor.spec.ts) does not reach: a generated form of Settings, and
// inside Home Assistant's page, whose history entries lie between the frame's.
// Home Assistant is a stand-in (harness/home-assistant.ts), not the real one.
// And what was typed outlives a session that ends under the form (#505).

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant, PANEL } from "../harness/home-assistant";

const FORM = "/settings/plugins/new/player/webhook";

test("a settings form asks before a link, Cancel, Back and signing out, and not once it is saved", async ({
  page,
  signedIn,
  webhookReceiver,
}) => {
  void signedIn;
  await page.goto("/settings/plugins");
  await page.getByRole("link", { name: "Set up webhook" }).click();
  await page.getByLabel("Address").fill(webhookReceiver.url);
  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  for (const leave of [
    () => page.getByRole("link", { name: "Archive", exact: true }).click(),
    () => page.getByRole("button", { name: "Cancel" }).click(),
    () => page.getByRole("button", { name: "Sign out" }).click(),
    () => page.goBack(),
  ]) {
    await leave();
    await expect(question).toBeVisible();
    await page.keyboard.press("Escape"); // the same as Stay
    await expect(question).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`${FORM}$`));
    await expect(page.getByLabel("Address")).toHaveValue(webhookReceiver.url);
  }
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  await page.getByLabel("Secret", { exact: true }).fill("synthetic secret 0123456789");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/settings\/plugins$/);
  await expect(question).toBeHidden();
});

test("a session that ends under a form keeps what was typed through signing in again", async ({
  page,
  signedIn,
  webhookReceiver,
}) => {
  await page.goto("/settings/plugins");
  await page.getByRole("link", { name: "Set up webhook" }).click();
  await page.getByLabel("Address").fill(webhookReceiver.url);
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  await page.getByLabel("Secret", { exact: true }).fill("synthetic secret 0123456789");

  // The session ends, as when it expires: the server no longer knows this browser.
  expect((await page.request.post("/api/v1/auth/sign-out")).ok()).toBe(true);
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { name: "Sign in", level: 1 })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Sign in", level: 1 })).toBeFocused();
  await expect(page.getByRole("alert")).toContainText("Your session has ended.");
  // Sign-in stands in the form's place: the address is the form's, and the form is out of sight.
  await expect(page).toHaveURL(new RegExp(`${FORM}$`));
  await expect(page.getByLabel("Address")).toBeHidden();
  await expect(page.getByRole("navigation")).toBeHidden();

  await page.getByLabel("Username", { exact: true }).fill(signedIn.username);
  await page.getByLabel("Password", { exact: true }).fill(signedIn.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Address")).toHaveValue(webhookReceiver.url);
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Synthetic Receiver");
  await expect(page.getByLabel("Secret", { exact: true })).toHaveValue("synthetic secret 0123456789");
  await expect(page.getByRole("heading", { name: "Sign in", level: 1 })).toHaveCount(0);

  // Nothing was created by itself; asking again creates it.
  await expect(page).toHaveURL(new RegExp(`${FORM}$`));
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page).toHaveURL(/\/settings\/plugins$/);
});

test("inside Home Assistant, a session that ends under a form is said where the user is looking", async ({
  page,
  signedIn,
  webhookReceiver,
}) => {
  void signedIn;
  const frame = await openInHomeAssistant(page, "/settings/plugins", LIGHT, { address: true });
  await frame.getByRole("link", { name: "Set up webhook" }).click();
  await frame.getByLabel("Address").fill(webhookReceiver.url);
  await frame.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  await frame.getByLabel("Secret", { exact: true }).fill("synthetic secret 0123456789");

  // Home Assistant signed the user out: its Supervisor refuses what comes next.
  await page.route("**/api/v1/**", (route) =>
    route.fulfill({ status: 401, contentType: "text/plain", body: "401: Unauthorized" }),
  );
  // The button is at the foot of a long form, and the notice at the head of the screen.
  await frame.getByRole("button", { name: "Create" }).click();
  const notice = frame.getByRole("alert").filter({ hasText: "Your Home Assistant session has ended." });
  await expect(notice).toBeInViewport();
  await expect(notice.getByRole("button", { name: "Reload the page" })).toBeInViewport();
  await expect(frame.getByRole("button", { name: "Create" })).toBeInViewport();
  await expect(frame.getByLabel("Name", { exact: true })).toHaveValue("Synthetic Receiver");
});

test("inside Home Assistant, a link and Home Assistant's Back ask, and Stay keeps both addresses", async ({
  page,
  signedIn,
}) => {
  void signedIn;
  const frame = await openInHomeAssistant(page, "/settings/plugins", LIGHT, { address: true });
  await frame.getByRole("link", { name: "Set up webhook" }).click();
  await expect(page).toHaveURL(new RegExp(`${PANEL}${FORM}$`));
  const name = frame.getByLabel("Name", { exact: true });
  await name.fill("Synthetic Receiver");
  const question = frame.getByRole("dialog", { name: "Leave without saving?" });
  const kept = async () => {
    await expect(question).toBeVisible();
    await question.getByRole("button", { name: "Stay" }).click();
    await expect(question).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`${PANEL}${FORM}$`));
    await expect.poll(() => frame.evaluate(() => location.pathname)).toMatch(new RegExp(`${FORM}$`));
    await expect(name).toHaveValue("Synthetic Receiver");
  };
  await frame.getByRole("link", { name: "Archive", exact: true }).click();
  await kept();
  await page.evaluate(() => history.back());
  await kept();
  // Two at once, over an entry of the frame's own.
  await page.evaluate(() => history.go(-2));
  await kept();

  await page.evaluate(() => history.back());
  await question.getByRole("button", { name: "Leave" }).click();
  await expect(frame.getByRole("table", { name: "Installed plugins" })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`${PANEL}/settings/plugins$`));
});

test("Stay finds the way back past the page the tab opened on, and a link to a place on it", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings/plugins");
  const place = async () => {
    await page.getByRole("link", { name: "Skip to content" }).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#main$/);
  };
  await place();
  await place(); // the browser replaces the entry this time
  await page.goBack();
  await page.goForward();
  await page.getByRole("link", { name: "Set up webhook" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Synthetic Receiver");
  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  for (const by of [-1, -2]) {
    await page.evaluate((n) => history.go(n), by);
    await question.getByRole("button", { name: "Stay" }).click();
    await expect(question).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`${FORM}$`));
    await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Synthetic Receiver");
  }
});
