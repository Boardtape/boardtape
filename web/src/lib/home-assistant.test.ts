// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import {
  followHomeAssistantAddress,
  homeAssistantDarkMode,
  insideHomeAssistant,
  openedByBookmarklet,
  showScreenInAddress,
  takeFragment,
  type PanelRoute,
} from "./home-assistant";
import { PREFIX_META } from "./prefix";

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";
const ORIGIN = "http://homeassistant.test:8123";

// A stand-in for a window: this frame's, with Home Assistant's page as its
// parent and top, or a window of its own at the top.
interface Fake {
  win: Window;
  page: { posted: [unknown, string][]; hash: string; replaced: string[] };
}

function fakeWindow({
  prefix = INGRESS,
  framed = true,
  darkMode = undefined as unknown,
  hash = "",
  ownHash = "",
  address = "/boardtape_panel/ingest",
} = {}): Fake {
  const page = { posted: [] as [unknown, string][], hash, replaced: [] as string[] };
  const meta = (selector: string) =>
    selector === `meta[name="${PREFIX_META}"]` ? ({ content: prefix } as HTMLMetaElement) : null;
  const pageWindow = {
    postMessage: (message: unknown, origin: string) => page.posted.push([message, origin]),
    document: {
      querySelector: (selector: string) =>
        selector === "home-assistant" && darkMode !== undefined ? { hass: { themes: { darkMode } } } : null,
    },
    location: {
      get hash() {
        return page.hash;
      },
      pathname: address,
      search: "",
    },
    history: {
      state: { ha: 1 },
      replaceState: (_state: unknown, _title: string, address: string) => {
        page.replaced.push(address);
        page.hash = "";
      },
    },
  };
  const own = { hash: ownHash, replaced: [] as string[] };
  const win = Object.assign(new EventTarget(), {
    document: { querySelector: meta },
    location: {
      origin: ORIGIN,
      get hash() {
        return own.hash;
      },
      pathname: `${prefix}/ingest/bookmarklet`,
      search: "",
    },
    history: {
      state: null,
      replaceState: (_state: unknown, _title: string, address: string) => {
        own.replaced.push(address);
        own.hash = "";
      },
    },
  });
  Object.assign(win, { parent: framed ? pageWindow : win, top: framed ? pageWindow : win });
  return { win: win as unknown as Window, page };
}

function message(win: Window, data: unknown, { source = win as unknown, origin = ORIGIN } = {}) {
  const event = Object.assign(new Event("message"), { data, source, origin });
  win.dispatchEvent(event);
}

const PROPERTIES = {
  type: "home-assistant/properties",
  narrow: false,
  route: { prefix: "/boardtape_panel", path: "/activity" },
};

test("inside Home Assistant means served under an Ingress path", () => {
  expect(insideHomeAssistant(INGRESS)).toBe(true);
  expect(insideHomeAssistant("")).toBe(false);
  // HA-10's own port, and anything that is not an Ingress path.
  expect(insideHomeAssistant("/boardtape")).toBe(false);
  expect(insideHomeAssistant("/api/hassio_ingress")).toBe(false);
  expect(insideHomeAssistant("/api/hassio_ingress/a/b")).toBe(false);
});

test("it asks Home Assistant for its route, and hears only Home Assistant's page", () => {
  const { win, page } = fakeWindow();
  const heard: PanelRoute[] = [];
  const stop = followHomeAssistantAddress((route) => heard.push(route), win);
  expect(page.posted).toEqual([[{ type: "home-assistant/subscribe-properties" }, ORIGIN]]);

  const parent = (win as unknown as { parent: unknown }).parent;
  message(win, PROPERTIES, { source: parent });
  expect(heard).toEqual([{ prefix: "/boardtape_panel", path: "/activity" }]);

  // Another frame or window, another origin, another message: ignored.
  message(win, PROPERTIES, { source: {} });
  message(win, PROPERTIES, { source: win });
  message(win, PROPERTIES, { source: parent, origin: "http://elsewhere.test" });
  message(win, { type: "home-assistant/other", route: PROPERTIES.route }, { source: parent });
  message(win, { type: "home-assistant/properties", route: { prefix: 1, path: "/x" } }, { source: parent });
  message(win, "home-assistant/properties", { source: parent });
  expect(heard).toHaveLength(1);

  stop();
  message(win, PROPERTIES, { source: parent });
  expect(heard).toHaveLength(1);
});

test("it puts the screen in Home Assistant's address under the panel's prefix", () => {
  const { win, page } = fakeWindow();
  showScreenInAddress("/boardtape_panel", "archive", win);
  expect(page.posted).toEqual([[{ type: "home-assistant/navigate", path: "/boardtape_panel/archive" }, ORIGIN]]);

  page.posted.length = 0;
  showScreenInAddress("/boardtape_panel", "ingest", win, { replace: true });
  expect(page.posted).toEqual([
    [{ type: "home-assistant/navigate", path: "/boardtape_panel/ingest", options: { replace: true } }, ORIGIN],
  ]);
});

test("the bookmarklet's address is Home Assistant's, below a panel of one or two parts", () => {
  const opened = (address: string, more = {}) => openedByBookmarklet(fakeWindow({ address, ...more }).win);
  for (const address of ["/boardtape_panel/ingest/bookmarklet", "/app/a1b2_boardtape/ingest/bookmarklet", "/p/ingest/bookmarklet/"]) {
    expect([address, opened(address)]).toEqual([address, true]);
  }
  for (const address of [
    "/boardtape_panel/ingest",
    "/boardtape_panel",
    "/ingest/bookmarklet",
    "/a/b/c/ingest/bookmarklet",
    "/p/ingest/bookmarklet/x",
  ]) {
    expect([address, opened(address)]).toEqual([address, false]);
  }
  // Outside Home Assistant, this page's own address is not Home Assistant's.
  expect(opened("/p/ingest/bookmarklet", { prefix: "" })).toBe(false);
  expect(opened("/p/ingest/bookmarklet", { framed: false })).toBe(false);
});

test("outside Home Assistant it sends no message and listens for none", () => {
  for (const fake of [fakeWindow({ prefix: "" }), fakeWindow({ prefix: "/boardtape" }), fakeWindow({ framed: false })]) {
    const heard: PanelRoute[] = [];
    followHomeAssistantAddress((route) => heard.push(route), fake.win);
    showScreenInAddress("/boardtape_panel", "archive", fake.win);
    message(fake.win, PROPERTIES);
    expect(fake.page.posted).toEqual([]);
    expect(heard).toEqual([]);
  }
});

test("it reads Home Assistant's dark mode, or nothing when it cannot", () => {
  expect(homeAssistantDarkMode(fakeWindow({ darkMode: true }).win)).toBe(true);
  expect(homeAssistantDarkMode(fakeWindow({ darkMode: false }).win)).toBe(false);
  // Not there, not a boolean, or outside Home Assistant: the system decides.
  expect(homeAssistantDarkMode(fakeWindow().win)).toBeNull();
  expect(homeAssistantDarkMode(fakeWindow({ darkMode: "dark" }).win)).toBeNull();
  expect(homeAssistantDarkMode(fakeWindow({ darkMode: true, prefix: "" }).win)).toBeNull();
  const throwing = fakeWindow({ darkMode: true });
  Object.assign((throwing.win as unknown as { parent: { document: unknown } }).parent, {
    document: {
      querySelector() {
        throw new DOMException("Blocked", "SecurityError");
      },
    },
  });
  expect(homeAssistantDarkMode(throwing.win)).toBeNull();
});

test("the fragment is taken from Home Assistant's address inside it, and cleared there", () => {
  const { win, page } = fakeWindow({ hash: "#tracklist=v1.synthetic" });
  expect(takeFragment(win)).toBe("#tracklist=v1.synthetic");
  expect(page.replaced).toEqual(["/boardtape_panel/ingest"]);
  expect(takeFragment(win)).toBe("");
});

test("the fragment is this page's own outside Home Assistant", () => {
  const { win, page } = fakeWindow({ prefix: "", framed: false, ownHash: "#paste=too-long" });
  expect(takeFragment(win)).toBe("#paste=too-long");
  expect(page.replaced).toEqual([]);
  expect(takeFragment(win)).toBe("");
});
