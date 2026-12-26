// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { url } from "../lib/prefix";
import { useSession } from "../session/context";
import { byText, click, field, queryText, render, servePage, type, unmount, violations } from "../test/dom";
import { mockServer } from "../test/mock-server";
import { FormInShell } from "./test-support";

// Inside Home Assistant, whose sidebar takes the page away without asking, the
// frame says to save first while something is unsaved (#564). Shell.test.tsx
// has the same form standalone.

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

beforeAll(() => servePage(INGRESS));
beforeEach(() => window.history.replaceState(null, "", url("/archive")));
afterEach(() => unmount());

const saveFirst = () => document.querySelector(".save-before-leaving")?.textContent;
const fetch = () => mockServer({ prefix: INGRESS, homeAssistantUser: "Synthetic Home Assistant User" }).fetch;

test("inside Home Assistant, unsaved changes say to save before leaving through its sidebar, once", async () => {
  await render(<FormInShell fetch={fetch()} />);
  // There from the start, and empty: a screen reader hears what comes into it.
  const region = document.querySelector(".save-before-leaving")!;
  expect(region.getAttribute("role")).toBe("status");
  expect(region.textContent).toBe("");

  const input = field("Title");
  input.focus();
  await type(input, "A");
  expect(document.querySelector(".save-before-leaving")).toBe(region);
  expect(saveFirst()).toBe(
    "Save your changes before you leave through Home Assistant's sidebar: Home Assistant does not ask first, and they would be lost.",
  );
  expect(document.activeElement).toBe(input);
  expect(await violations()).toEqual([]);

  // More typing changes nothing in the region, so nothing is said again.
  let changes = 0;
  const observer = new MutationObserver((records) => (changes += records.length));
  observer.observe(region, { childList: true, characterData: true, subtree: true });
  await type(input, "A title");
  changes += observer.takeRecords().length;
  observer.disconnect();
  expect(changes).toBe(0);

  await type(input, "");
  expect(region.textContent).toBe("");
});

test("it goes with the form that held the changes", async () => {
  await render(<FormInShell fetch={fetch()} />);
  await type(field("Title"), "A title");
  expect(saveFirst()).not.toBe("");
  await click(byText("button", "Cancel"));
  expect(queryText("label", "Title")).toBeUndefined();
  expect(saveFirst()).toBe("");
});

// A request through the session's own fetch, which notices the 401.
function Refused() {
  const { guarded } = useSession();
  return (
    <button type="button" onClick={() => void guarded(url("/api/v1/refused"))}>
      Ask
    </button>
  );
}

test("once Home Assistant's session has ended, only what to do about that is said", async () => {
  const answering = fetch();
  await render(
    <FormInShell
      fetch={async (to, init) =>
        to.endsWith("/refused") ? new Response("401: Unauthorized", { status: 401 }) : answering(to, init)
      }
    >
      <Refused />
    </FormInShell>,
  );
  await type(field("Title"), "A title");
  expect(saveFirst()).not.toBe("");
  await click(byText("button", "Ask"));
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Your Home Assistant session has ended.");
  expect(saveFirst()).toBe("");
});
