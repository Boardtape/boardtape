// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-2 as a browser draws it: the message of a table with no rows takes the
// table's width, at a desktop width and at 360 pixels, standalone and inside a
// stand-in for Home Assistant. Stacked as cards, such a table once squeezed its
// message into the column that holds a card's labels (#520).

import type { Frame, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";

// Screens of a new instance whose table is empty, and what each then says.
const EMPTY: [path: `/${string}`, message: string][] = [
  ["/activity", "No jobs yet."],
  ["/settings/libraries", "No libraries yet."],
  ["/settings/subscriptions", "No subscriptions yet."],
];

// The message's own lines, by the boxes of its text: it stands on one line, or
// its longest line fills most of the table (the rest is the card's padding and
// the word that did not fit).
async function expectFullWidth(where: Page | Frame, message: string): Promise<void> {
  const cell = where.getByRole("cell").filter({ hasText: message });
  await expect(cell).toBeVisible();
  const drawn = await cell.evaluate(async (el) => {
    await document.fonts.ready;
    const boxes: DOMRect[] = [];
    const texts = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const range = document.createRange();
      range.selectNodeContents(texts.currentNode);
      boxes.push(...[...range.getClientRects()].filter((box) => box.width > 0));
    }
    const left = Math.min(...boxes.map((box) => box.left));
    const right = Math.max(...boxes.map((box) => box.right));
    return {
      lines: new Set(boxes.map((box) => Math.round(box.bottom))).size,
      share: (right - left) / el.closest("table")!.getBoundingClientRect().width,
    };
  });
  if (drawn.lines > 1) expect.soft(drawn.share, `"${message}" fills its table`).toBeGreaterThan(0.7);
}

test("the message of an empty table takes the table's width", async ({ page, signedIn }) => {
  void signedIn;
  for (const [path, message] of EMPTY) {
    await page.goto(path);
    await expectFullWidth(page, message);
  }

  // A search that finds nothing.
  await page.goto("/archive");
  await page.getByLabel("Search titles and performers").fill("synthetic");
  await expectFullWidth(page, "No performances match these filters.");

  for (const [path, message] of EMPTY) {
    await expectFullWidth(await openInHomeAssistant(page, path, LIGHT), message);
  }
});
