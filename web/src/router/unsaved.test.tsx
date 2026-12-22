// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act, useState } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { url } from "../lib/prefix";
import { byText, click, queryText, render, servePage, settle, unmount, violations } from "../test/dom";
import { useRouter, useUnsavedChanges } from "./context";
import { Link, RouterProvider } from "./router";

// The guard for unsaved edits (SET-5, #250): links, Back, Forward, signing out
// and closing the tab, while something is unsaved and once nothing is.

const PREFIX = "/boardtape";

function Form() {
  const [unsaved, setUnsaved] = useState(false);
  useUnsavedChanges(unsaved);
  return (
    <button type="button" onClick={() => setUnsaved(!unsaved)}>
      {unsaved ? "Undo" : "Edit"}
    </button>
  );
}

let left = 0;

function Screens() {
  const { path, navigate, leave } = useRouter();
  return (
    <main id="main">
      <h1>{path}</h1>
      <Link to="ingest">Ingest</Link>
      <Link to="activity">Activity</Link>
      <Link to="settings/plugins/1">One</Link>
      <a href="#main">Main</a>
      <button type="button" onClick={() => navigate("activity", { saved: true })}>
        Saved
      </button>
      <button type="button" onClick={() => leave(() => (left += 1))}>
        Sign out
      </button>
      {path.startsWith("settings") && <Form key={path} />}
    </main>
  );
}

beforeAll(() => servePage(PREFIX));
beforeEach(async () => {
  left = 0;
  window.history.pushState(null, "", url("/archive"));
  await render(
    <RouterProvider>
      <Screens />
    </RouterProvider>,
  );
});
afterEach(() => unmount());

const heading = () => document.querySelector("h1")?.textContent;
const address = () => window.location.pathname;
const asks = () => document.querySelector("dialog")?.open ?? false;
const press = (text: string) => click(byText("main a, main button, dialog button", text));

// The browser's own buttons: jsdom goes there in a task of its own.
async function go(by: number) {
  window.history.go(by);
  await arrived();
}

async function arrived() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
  await settle();
}

function closingAsks(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

// archive, ingest, [settings/plugins/1], activity: the form, with a way each way.
async function openForm() {
  await press("Ingest");
  await press("One");
  await press("Activity");
  await go(-1);
  expect(heading()).toBe("settings/plugins/1");
}

test("a link asks first, Stay keeps the page and the focus, and Leave follows it", async () => {
  await openForm();
  await press("Edit");
  const link = byText<HTMLAnchorElement>("a", "Ingest");
  link.focus();
  await click(link);
  expect(asks()).toBe(true);
  expect(await violations()).toEqual([]);
  expect(document.activeElement?.textContent).toBe("Stay");
  await press("Stay");
  expect([asks(), heading(), address()]).toEqual([false, "settings/plugins/1", url("/settings/plugins/1")]);
  expect(document.activeElement).toBe(link);
  expect(queryText("button", "Undo")).toBeDefined(); // still edited

  await press("Ingest");
  await press("Leave");
  expect([asks(), heading(), address()]).toEqual([false, "ingest", url("/ingest")]);
  // The form has gone, and what it held with it.
  await press("Activity");
  expect([asks(), heading()]).toEqual([false, "activity"]);
  expect(closingAsks()).toBe(false);
});

test.each([
  ["Back", -1, "ingest"],
  ["Forward", 1, "activity"],
  ["two back", -2, "archive"],
])("%s asks first, Stay leaves the history as it was, and Leave goes there", async (_, by, to) => {
  await openForm();
  await press("Edit");
  await go(by);
  expect([asks(), heading()]).toEqual([true, "settings/plugins/1"]);
  await press("Stay");
  await arrived();
  expect([asks(), heading(), address()]).toEqual([false, "settings/plugins/1", url("/settings/plugins/1")]);
  expect(queryText("button", "Undo")).toBeDefined();

  await go(by);
  expect(asks()).toBe(true);
  await press("Leave");
  expect([asks(), heading(), address()]).toEqual([false, to, url(`/${to}`)]);
  // Both ways are still there.
  await go(-by);
  expect([asks(), heading()]).toEqual([false, "settings/plugins/1"]);
  await go(1);
  expect(heading()).toBe("activity");
  await go(-2);
  expect(heading()).toBe("ingest");
});

test("the browser's button back to the page, before an answer, takes the question away", async () => {
  await openForm();
  await press("Edit");
  await go(-1);
  expect(asks()).toBe(true);
  await go(1);
  expect([asks(), heading()]).toEqual([false, "settings/plugins/1"]);
  await go(1);
  expect(asks()).toBe(true);
});

test("a link to a place on the page never asks, and Stay still finds the way back after one", async () => {
  await openForm();
  await press("Edit");
  await press("Main");
  await settle();
  expect([asks(), window.location.hash]).toEqual([false, "#main"]);
  await go(-2); // over the place's entry
  expect(asks()).toBe(true);
  await press("Stay");
  await arrived();
  expect([address(), window.location.hash, heading()]).toEqual([url("/settings/plugins/1"), "#main", "settings/plugins/1"]);
});

// The entry the UI loaded on, which Back reaches as it would one a link made.
test("Stay finds the way back past the entry the UI loaded on", async () => {
  await press("Main");
  await go(-1);
  await go(1);
  await press("One");
  await press("Edit");
  await go(-2);
  expect([asks(), address(), window.location.hash]).toEqual([true, url("/archive"), ""]);
  await press("Stay");
  await arrived();
  expect([asks(), address()]).toEqual([false, url("/settings/plugins/1")]);
  expect(queryText("button", "Undo")).toBeDefined();
});

// Firefox, given a link to the place already on show, replaces the entry with
// one that has no state, and says so as it does for a new one (Chromium and
// WebKit keep the entry as it was).
test("Stay finds the way back after a second link to the same place", async () => {
  await press("Main");
  window.history.replaceState(null, "", window.location.href);
  window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
  await arrived();
  await go(-1);
  await go(1);
  await press("One");
  await press("Edit");
  await go(-2);
  expect([asks(), address(), window.location.hash]).toEqual([true, url("/archive"), ""]);
  await press("Stay");
  await arrived();
  expect([asks(), address()]).toEqual([false, url("/settings/plugins/1")]);
  expect(queryText("button", "Undo")).toBeDefined();
});

test("a reload in the middle of the history changes nothing of it", async () => {
  await openForm();
  await render(
    <RouterProvider>
      <Screens />
    </RouterProvider>,
  );
  await press("Edit");
  await go(1);
  expect(asks()).toBe(true);
  await press("Stay");
  await arrived();
  expect(address()).toBe(url("/settings/plugins/1"));
});

test("nothing asks before an edit, once it is undone, or after a save", async () => {
  await openForm();
  await go(-1);
  expect([asks(), heading()]).toEqual([false, "ingest"]);
  await go(1);
  await press("Edit");
  expect(closingAsks()).toBe(true);
  await press("Undo");
  expect(closingAsks()).toBe(false);
  await press("Sign out");
  expect([asks(), left]).toEqual([false, 1]);
  await press("Edit");
  await press("Saved");
  expect([asks(), heading()]).toEqual([false, "activity"]);
});

test("signing out asks first", async () => {
  await openForm();
  await press("Edit");
  await press("Sign out");
  expect([asks(), left]).toEqual([true, 0]);
  await press("Stay");
  expect(left).toBe(0);
  await press("Sign out");
  await press("Leave");
  expect([asks(), left]).toEqual([false, 1]);
});
