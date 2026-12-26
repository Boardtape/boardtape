// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import { field, render, servePage, type, unmount } from "../test/dom";
import { mockServer } from "../test/mock-server";
import { FormInShell } from "./test-support";

beforeAll(() => servePage(""));
afterEach(() => unmount());

test("standalone, unsaved changes say nothing of leaving: the dialog and the browser ask", async () => {
  window.history.replaceState(null, "", "/archive");
  const server = mockServer({ administrator: { username: "x", password: "y" }, signedIn: "x" });
  await render(<FormInShell fetch={server.fetch} />);
  await type(field("Title"), "A title");
  expect(document.querySelector(".save-before-leaving")).toBeNull();
  expect(document.body.textContent).not.toContain("Home Assistant");
  const closing = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(closing);
  expect(closing.defaultPrevented).toBe(true);
});
