// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The guard for unsaved edits (SET-5, #250) where the chapter editor's own test
// (m5-chapter-editor.spec.ts) does not reach: a generated form of Settings, and
// inside Home Assistant's page, whose history entries lie between the frame's.
// Home Assistant is a stand-in (harness/home-assistant.ts), not the real one.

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
