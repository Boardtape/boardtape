// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Inside Home Assistant, whose sidebar takes the page away without asking, a
// page with unsaved changes says to save first (#564): where the user sees it,
// over nothing they are typing in, and with nothing moved under their hands.
// On the three kinds of page that hold the guard for unsaved edits: the chapter
// editor, a performance's details and a settings form. Home Assistant is a
// stand-in (harness/home-assistant.ts), not the real one.

import type { Frame, Locator } from "@playwright/test";

import { PUBLISHED_WITHIN_MS, publishSet } from "../harness/archive";
import { expect, test } from "../harness/fixtures";
import { DARK, LIGHT, openInHomeAssistant } from "../harness/home-assistant";
import { lowContrast } from "../harness/measure";
import { settled, sideways } from "../harness/screens";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { prepare: installStandInSource } });
test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);

const SENTENCE = /^Save your changes before you leave through Home Assistant's sidebar/;

const top = (field: Locator) => field.evaluate((element) => element.getBoundingClientRect().top);

// Types in the field as a person does, and undoes it.
async function checkField(frame: Frame, field: Locator, at: "start" | "end"): Promise<void> {
  const sentence = frame.getByRole("status").filter({ hasText: SENTENCE });
  await expect(sentence).toHaveCount(0);
  await field.focus();
  await field.evaluate((element, block) => element.scrollIntoView({ block }), at);
  const before = await top(field);
  const typed = await field.inputValue();
  // Not the End key: on macOS that scrolls the page.
  await field.evaluate((element) => (element as HTMLInputElement).setSelectionRange(999, 999));
  await field.press("x");
  await expect(sentence).toBeInViewport({ ratio: 1 });
  await expect(field).toBeFocused();
  // The sentence covers no part of the field, and a field it did not cover has not moved.
  const [noticeBox, fieldBox] = [(await sentence.boundingBox())!, (await field.boundingBox())!];
  expect(fieldBox.y + fieldBox.height, "the field ends above the sentence").toBeLessThanOrEqual(noticeBox.y);
  if (at === "start") expect(Math.abs((await top(field)) - before), "the field has moved").toBeLessThanOrEqual(1);
  expect(await sideways(frame), "scrolls sideways").toBe(0);

  await field.press("Backspace");
  await expect(field).toHaveValue(typed);
  await expect(sentence).toHaveCount(0);
}

test("inside Home Assistant, a page with unsaved changes says to save before leaving through the sidebar", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  const { performanceId } = await publishSet(page.request, instance);

  let frame = await openInHomeAssistant(page, `/archive/${performanceId}/editor`, LIGHT);
  await settled(frame, "Chapter plan");
  await checkField(frame, frame.getByLabel("Title of row 1"), "start");
  await checkField(frame, frame.getByLabel("Title of row 2"), "end");

  frame = await openInHomeAssistant(page, `/archive/${performanceId}`, LIGHT);
  await settled(frame, "Latest jobs");
  await frame.getByRole("button", { name: "Edit the details" }).click();
  await checkField(frame, frame.getByLabel("Title", { exact: true }), "start");
  await checkField(frame, frame.getByLabel("Performer", { exact: true }), "end");

  for (const theme of [LIGHT, DARK]) {
    frame = await openInHomeAssistant(page, "/settings/plugins/new/player/webhook", theme);
    await settled(frame, "Set up webhook");
    await checkField(frame, frame.getByLabel("Name", { exact: true }), "start");
    await frame.getByLabel("Name", { exact: true }).press("x");
    expect(await lowContrast(frame)).toEqual([]);
  }
});
