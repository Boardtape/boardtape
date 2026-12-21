// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import { App } from "./App";
import { url } from "./lib/prefix";
import { useRouter, useUnsavedChanges } from "./router/context";
import { RouterProvider } from "./router/router";
import { mockServer } from "./test/mock-server";
import { HOME_ASSISTANT_THEME_POLL_MS, THEME_KEY } from "./theme/theme";
import { byText, click, queryText, render, servePage, settle, unmount } from "./test/dom";

// Inside Home Assistant: the page is served under its Ingress path, in a frame
// of Home Assistant's page (ADR-0023). Home Assistant's page is a stand-in
// here: another window of the same origin, put in place as this one's parent.
const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";
const PANEL = "/boardtape_panel";
const USER = "Synthetic Home Assistant User";

let homeAssistant: Window;
let posted: unknown[];

function setDarkMode(dark: boolean | undefined) {
  const doc = homeAssistant.document;
  doc.body.replaceChildren();
  if (dark === undefined) return;
  const element = doc.createElement("home-assistant");
  Object.assign(element, { hass: { themes: { darkMode: dark } } });
  doc.body.append(element);
}

// Home Assistant's answer to subscribe-properties, from its page.
async function answer(path: string) {
  window.dispatchEvent(
    new MessageEvent("message", {
      data: { type: "home-assistant/properties", narrow: false, route: { prefix: PANEL, path } },
      origin: window.location.origin,
      source: homeAssistant,
    }),
  );
  await settle();
}

function navigations(): string[] {
  return posted.flatMap((m) =>
    typeof m === "object" && m !== null && (m as { type?: unknown }).type === "home-assistant/navigate"
      ? [(m as { path: string }).path]
      : [],
  );
}

function heading(): string {
  return document.querySelector("h1")?.textContent ?? "";
}

beforeAll(() => {
  servePage(INGRESS);
  const frame = document.createElement("iframe");
  document.body.append(frame);
  homeAssistant = frame.contentWindow!;
  Object.defineProperty(window, "parent", { configurable: true, get: () => homeAssistant });
});

beforeEach(() => {
  window.history.replaceState(null, "", url("/"));
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  posted = [];
  homeAssistant.postMessage = (message: unknown) => posted.push(message);
  setDarkMode(undefined);
});

afterEach(() => {
  unmount();
  vi.useRealTimers();
});

const server = () => mockServer({ prefix: INGRESS, homeAssistantUser: USER });

test("inside Home Assistant the shell is a compact switcher, signed in through Home Assistant", async () => {
  await render(<App fetch={server().fetch} />);
  expect(heading()).toBe("Archive");
  expect(document.querySelector(".switcher nav")).not.toBeNull();
  expect(document.querySelector(".masthead")).toBeNull();
  expect(queryText("p", "Signed in through Home Assistant")).toBeDefined();
  expect(queryText("button", "Sign out")).toBeUndefined();
  // Home Assistant's own setting decides the theme: no choice here.
  expect(document.querySelector("select")).toBeNull();
  expect(byText("nav a", "Ingest").getAttribute("href")).toBe(`${INGRESS}/ingest`);
});

test("it opens the screen Home Assistant's address names, and tells Home Assistant each new one", async () => {
  await render(<App fetch={server().fetch} />);
  expect(posted).toEqual([{ type: "home-assistant/subscribe-properties" }]);
  // Nothing goes into Home Assistant's address before its first answer.
  expect(navigations()).toEqual([]);

  // A reload at <panel>/activity.
  await answer("/activity");
  expect(heading()).toBe("Activity");
  expect(window.location.pathname).toBe(`${INGRESS}/activity`);
  expect(navigations()).toEqual([`${PANEL}/activity`]);
  // Arriving from Home Assistant's address is not a change the user made here.
  expect(document.activeElement).toBe(document.body);

  await click(byText("nav a", "Settings"));
  expect(navigations()).toEqual([`${PANEL}/activity`, `${PANEL}/settings`]);
  // Home Assistant's echo of the new address changes nothing.
  await answer("/settings");
  expect(navigations()).toEqual([`${PANEL}/activity`, `${PANEL}/settings`]);
  expect(heading()).toBe("Settings");

  // Home Assistant's back button: its address changes, so does the screen.
  await answer("/activity");
  expect(heading()).toBe("Activity");
  expect(document.activeElement).toBe(document.querySelector("h1"));
});

function Unsaved() {
  useUnsavedChanges(true);
  const { path } = useRouter();
  return <p>{path}</p>;
}

test("with unsaved edits, Home Assistant's back button asks first, and Stay puts its address back", async () => {
  window.history.replaceState(null, "", url("/settings/plugins"));
  await render(
    <RouterProvider>
      <Unsaved />
    </RouterProvider>,
  );
  await answer("/settings/plugins");
  posted = [];
  const shown = () => document.querySelector("#root > p")?.textContent;
  await answer("/archive");
  expect(shown()).toBe("settings/plugins");
  await click(byText("dialog button", "Stay"));
  expect(shown()).toBe("settings/plugins");
  expect(navigations()).toEqual([`${PANEL}/settings/plugins`]);
  await answer("/settings/plugins"); // its echo
  expect(document.querySelector("dialog")!.open).toBe(false);

  // Home Assistant's address back at the screen's before the answer: no question left.
  await answer("/archive");
  expect(document.querySelector("dialog")!.open).toBe(true);
  await answer("/settings/plugins");
  expect(document.querySelector("dialog")!.open).toBe(false);

  await answer("/archive");
  await click(byText("dialog button", "Leave"));
  expect(shown()).toBe("archive");
  expect(window.location.pathname).toBe(`${INGRESS}/archive`);
});

test("Home Assistant's address at the panel's root gets the screen that is open", async () => {
  await render(<App fetch={server().fetch} />);
  await answer("/");
  expect(heading()).toBe("Archive");
  expect(navigations()).toEqual([`${PANEL}/archive`]);
});

test("a message from anywhere but Home Assistant's page is ignored", async () => {
  await render(<App fetch={server().fetch} />);
  window.dispatchEvent(
    new MessageEvent("message", {
      data: { type: "home-assistant/properties", route: { prefix: PANEL, path: "/settings" } },
      origin: "http://elsewhere.test",
      source: homeAssistant,
    }),
  );
  window.dispatchEvent(
    new MessageEvent("message", {
      data: { type: "home-assistant/properties", route: { prefix: PANEL, path: "/settings" } },
      origin: window.location.origin,
      source: window,
    }),
  );
  await settle();
  expect(heading()).toBe("Archive");
  expect(navigations()).toEqual([]);
});

test("there is no setup or sign-in page inside Home Assistant", async () => {
  // The setup wizard's first-library step included (ADR-0023 decision 17).
  for (const path of ["/setup", "/setup/library", "/sign-in"] as const) {
    window.history.replaceState(null, "", url(path));
    const answering = server();
    await render(<App fetch={answering.fetch} />);
    expect(heading()).toBe("Page not found");
    expect(answering.requests).toEqual(["GET api/v1/auth/session"]);
  }
});

test("when Home Assistant's session has ended, the page says so and offers a reload", async () => {
  const signedOut = mockServer({ prefix: INGRESS, administrator: { username: "x", password: "y" } });
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={signedOut.fetch} />);
  expect(heading()).toBe("Signed out of Home Assistant");
  expect(window.location.pathname).toBe(`${INGRESS}/ingest`);
  expect(queryText("button", "Reload")).toBeDefined();
});

test("the theme follows Home Assistant's dark mode, and the system's when it cannot be read", async () => {
  window.localStorage.setItem(THEME_KEY, "light");
  setDarkMode(true);
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  await render(<App fetch={server().fetch} />);
  // The stored choice is for outside Home Assistant.
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

  setDarkMode(false);
  vi.advanceTimersByTime(HOME_ASSISTANT_THEME_POLL_MS);
  await settle();
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");

  setDarkMode(undefined);
  vi.advanceTimersByTime(HOME_ASSISTANT_THEME_POLL_MS);
  await settle();
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
});
