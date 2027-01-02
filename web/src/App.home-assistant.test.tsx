// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { useLayoutEffect, useRef } from "react";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import { App } from "./App";
import { pendingHandoff, takeHandoffOnLoad } from "./lib/handoff";
import { url } from "./lib/prefix";
import { useRouter, useUnsavedChanges } from "./router/context";
import { Link, RouterProvider } from "./router/router";
import type { Fetch } from "./session/http";
import { mockServer } from "./test/mock-server";
import { HOME_ASSISTANT_THEME_POLL_MS, THEME_KEY } from "./theme/theme";
import { byText, click, field, queryText, render, servePage, settle, unmount } from "./test/dom";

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
  window.sessionStorage.clear();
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
  expect(document.querySelector(".theme-select")).toBeNull();
  expect(byText("nav a", "Add").getAttribute("href")).toBe(`${INGRESS}/add`);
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
  window.history.replaceState(null, "", url("/add"));
  await render(<App fetch={signedOut.fetch} />);
  expect(heading()).toBe("Signed out of Home Assistant");
  expect(window.location.pathname).toBe(`${INGRESS}/add`);
  expect(queryText("button", "Reload")).toBeDefined();
});

test("the theme follows Home Assistant's dark mode, its theme's background when that cannot be read, and the system's when neither can", async () => {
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

  // With no dark mode to read, the background of Home Assistant's theme says
  // which it is, whatever the system's scheme (#482).
  setDarkMode(undefined);
  const page = homeAssistant.document.documentElement;
  page.style.setProperty("--primary-background-color", "#111111");
  vi.advanceTimersByTime(HOME_ASSISTANT_THEME_POLL_MS);
  await settle();
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

  page.style.setProperty("--primary-background-color", "#fafafa");
  vi.advanceTimersByTime(HOME_ASSISTANT_THEME_POLL_MS);
  await settle();
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");

  page.style.removeProperty("--primary-background-color");
  vi.advanceTimersByTime(HOME_ASSISTANT_THEME_POLL_MS);
  await settle();
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
});

// This frame as it loads when a bookmarklet opens Home Assistant at `address`:
// at the app's root, with the export, if any, on Home Assistant's address.
function loadedAt(address: string, hash = "") {
  const location = { pathname: address, search: "", hash };
  const top = { location, history: { state: null, replaceState: () => void (location.hash = "") } };
  return { location, win: { document, location: window.location, parent: top, top } as unknown as Window };
}

test("a bookmarklet's address opens Add, leaves no entry of its own, and says once that signing in dropped the export", async () => {
  takeHandoffOnLoad(loadedAt(`${PANEL}/ingest/bookmarklet`).win);
  const answering = mockServer({ prefix: INGRESS, homeAssistantUser: USER, libraries: ["Synthetic Sets"] });
  await render(<App fetch={answering.fetch} />);
  await answer("/ingest/bookmarklet");
  expect(heading()).toBe("Add");
  expect(window.location.pathname).toBe(`${INGRESS}/add`);
  // Not put in Home Assistant's address again, and replaced there.
  expect(posted.slice(1)).toEqual([
    { type: "home-assistant/navigate", path: `${PANEL}/add`, options: { replace: true } },
  ]);
  const notice = document.querySelector(".ingest-fell-back")!.textContent;
  expect(notice).toContain("You were not signed in to Home Assistant");
  expect(notice).toContain("Click the bookmarklet again");
  expect(notice).toContain("downloaded a file");

  // The next screen is a new entry again, and the notice is not repeated.
  await click(byText("nav a", "Activity"));
  expect(posted.at(-1)).toEqual({ type: "home-assistant/navigate", path: `${PANEL}/activity` });
  await click(byText("nav a", "Add"));
  expect(document.querySelector(".ingest-fell-back")).toBeNull();
});

test("the screen's old address in Home Assistant leads to Add, and is replaced there", async () => {
  const answering = mockServer({ prefix: INGRESS, homeAssistantUser: USER, libraries: ["Synthetic Sets"] });
  await render(<App fetch={answering.fetch} />);
  await answer("/ingest");
  expect(heading()).toBe("Add");
  expect(window.location.pathname).toBe(`${INGRESS}/add`);
  expect(posted.slice(1)).toEqual([
    { type: "home-assistant/navigate", path: `${PANEL}/add`, options: { replace: true } },
  ]);
  expect(document.querySelector(".ingest-fell-back")).toBeNull();
});

// Home Assistant's first answer as a frame under load got it, once a
// bookmarklet had opened Home Assistant: after the Archive, which the frame's
// root leads to, was drawn, and before the Archive's effects ran.
function AnswersOnTheArchive() {
  const { path } = useRouter();
  const answered = useRef(false);
  useLayoutEffect(() => {
    if (path !== "archive" || answered.current) return;
    answered.current = true;
    window.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "home-assistant/properties", narrow: false, route: { prefix: PANEL, path: "/ingest/bookmarklet" } },
        origin: window.location.origin,
        source: homeAssistant,
      }),
    );
  }, [path]);
  return (
    <main>
      <h1>{path}</h1>
      <Link to="archive">Archive</Link>
    </main>
  );
}

test("the screen drawn before Home Assistant's first answer is not put in Home Assistant's address", async () => {
  window.history.replaceState(null, "", url("/activity"));
  await render(
    <RouterProvider>
      <AnswersOnTheArchive />
    </RouterProvider>,
  );
  await click(byText("main a", "Archive"));
  await settle();
  expect(heading()).toBe("ingest/bookmarklet");
  // Home Assistant would otherwise go to the Archive, and say so, and the frame
  // would follow it there.
  expect(navigations()).toEqual([]);
});

test("a hand-off is taken from Home Assistant's address as the page loads, and only from a bookmarklet's", () => {
  const opened = loadedAt(`${PANEL}/ingest/bookmarklet`, "#paste=too-long");
  expect(takeHandoffOnLoad(opened.win)).toEqual({ kind: "paste", reason: "too-long" });
  expect(opened.location.hash).toBe("");
  expect(pendingHandoff()).toEqual({ kind: "paste", reason: "too-long" });
  // Something else in the fragment is no hand-off, and is cleared too.
  const other = loadedAt(`${PANEL}/ingest/bookmarklet`, "#elsewhere");
  expect(takeHandoffOnLoad(other.win)).toEqual({ kind: "dropped" });
  expect(other.location.hash).toBe("");
  expect(pendingHandoff()).toEqual({ kind: "dropped" });

  const elsewhere = loadedAt(`${PANEL}/ingest`, "#paste=too-long");
  expect(takeHandoffOnLoad(elsewhere.win)).toBeNull();
  expect(elsewhere.location.hash).toBe("#paste=too-long");
  expect(pendingHandoff()).toBeNull();
});

test("the bookmarklet is made for Home Assistant's address and its panel's path", async () => {
  const session = server();
  const asked: string[] = [];
  const fetchFn: Fetch = async (input, init) => {
    const { pathname, searchParams } = new URL(input, window.location.origin);
    if (!pathname.endsWith("/api/v1/bookmarklet")) return session.fetch(input, init);
    asked.push(`${searchParams.get("origin")} ${searchParams.get("path")}`);
    return new Response(JSON.stringify({ opens: "http://synthetic.test/opened", link: "javascript:void%280%29" }), {
      headers: { "content-type": "application/json" },
    });
  };
  window.history.replaceState(null, "", url("/settings/bookmarklet"));
  await render(<App fetch={fetchFn} />);
  const text = () => document.querySelector("main")!.textContent;
  expect(text()).toContain("Asking Home Assistant for the address of Boardtape\u2019s panel.");
  expect(queryText("button", "Make bookmarklet")).toBeUndefined();

  await answer("/settings/bookmarklet");
  expect(field("Home Assistant's address").value).toBe(window.location.origin);
  expect(text()).toContain("The browser must be signed in to Home Assistant");
  expect(text()).toContain(`It will open ${window.location.origin}${PANEL}/ingest/bookmarklet`);
  expect(text()).not.toContain("hassio_ingress");
  await click(byText("button", "Make bookmarklet"));
  expect(asked).toEqual([`${window.location.origin} ${PANEL}`]);
  expect(byText("a", "Send to Boardtape").getAttribute("href")).toBe("javascript:void%280%29");
});

// As Home Assistant's page does: each subscribe-properties is answered with the
// route as it is then, and each navigate changes the route and announces it,
// in the order the messages came (#362).
function answerAsHomeAssistant(start: string) {
  let path = start;
  homeAssistant.postMessage = (message: unknown) => {
    posted.push(message);
    const m = message as { type?: unknown; path?: unknown };
    if (m.type === "home-assistant/navigate" && typeof m.path === "string") path = m.path.slice(PANEL.length);
    if (m.type === "home-assistant/navigate" || m.type === "home-assistant/subscribe-properties") {
      const now = path;
      setTimeout(() => void answer(now), 0);
    }
  };
}

test("inside Home Assistant the Settings link to Bookmarklet opens it, and it stays open", async () => {
  answerAsHomeAssistant("/settings/plugins");
  await render(<App fetch={server().fetch} />);
  await settle();
  expect(window.location.pathname).toBe(`${INGRESS}/settings/plugins`);

  await click(byText(".settings-nav a", "Bookmarklet"));
  await settle();
  expect(window.location.pathname).toBe(`${INGRESS}/settings/bookmarklet`);
  expect(navigations().at(-1)).toBe(`${PANEL}/settings/bookmarklet`);
  expect(document.querySelector("main")!.textContent).toContain("The browser must be signed in to Home Assistant");
});
