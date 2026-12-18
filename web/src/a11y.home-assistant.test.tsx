// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import { App } from "./App";
import { url } from "./lib/prefix";
import { SCREENS } from "./router/routes";
import { mockServer } from "./session/mock-server";
import { render, servePage, unmount, violations } from "./test/dom";

// The accessibility scan of the pages inside Home Assistant (UI-3, HA-7): the
// compact switcher around each screen, the not-found page, and the page shown
// when Home Assistant's session has ended. Served under an Ingress path; the
// page is not framed here, which changes nothing the scan sees.
const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

beforeAll(() => servePage(INGRESS));
afterEach(() => unmount());

async function open(path: `/${string}`, signedIn = true) {
  window.history.replaceState(null, "", url(path));
  const server = signedIn
    ? mockServer({ prefix: INGRESS, homeAssistantUser: "Synthetic Home Assistant User" })
    : mockServer({ prefix: INGRESS, administrator: { username: "x", password: "y" } });
  await render(<App fetch={server.fetch} />);
}

test.each(SCREENS.map((s) => [s.title, s.id] as const))("the %s screen", async (title, id) => {
  await open(`/${id}`);
  expect(document.querySelector("h1")?.textContent).toBe(title);
  expect(document.querySelector(".switcher")).not.toBeNull();
  expect(await violations()).toEqual([]);
});

test("the not-found page", async () => {
  await open("/setup");
  expect(document.querySelector("h1")?.textContent).toBe("Page not found");
  expect(await violations()).toEqual([]);
});

test("the page shown when Home Assistant's session has ended", async () => {
  await open("/archive", false);
  expect(document.querySelector("h1")?.textContent).toBe("Signed out of Home Assistant");
  expect(await violations()).toEqual([]);
});
