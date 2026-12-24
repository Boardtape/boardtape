// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Everything the UI does with Home Assistant's page (ADR-0023 decision 25).
// Inside Home Assistant the UI is a frame on Home Assistant's own origin, so it
// could reach far more of that page than it needs. This is the only module of
// the UI that names window.top or window.parent (public/cut-opener.js, a
// classic script, is the other file; frame-references.test.ts fails on any
// third), and it does exactly five things with them:
//
//   1. the opener cut, in public/cut-opener.js;
//   2. takeFragment(): read and clear the address's fragment, which the
//      bookmarklet's hand-off puts on Home Assistant's address, once
//      openedByBookmarklet() has seen that the address is the one the
//      bookmarklet opens (decision 24);
//   3. followHomeAssistantAddress() and showScreenInAddress(): the two messages
//      that keep Home Assistant's address in step with the screen (decision 9);
//   4. homeAssistantDarkMode(): whether Home Assistant is in dark mode (HA-7);
//   5. readHomeAssistantTheme() and watchHomeAssistantTheme(): the values of a
//      fixed list of Home Assistant's theme variables, checked before use, and
//      a call when they may have changed (ADR-0026, HA-7 as #193 proposes).
//
// It never reads Home Assistant's storage, tokens or cookies, never calls its
// API, and changes nothing on its page beyond those messages and the fragment.
// Each function takes the frame's window, so the tests can pass a stand-in.

import theme from "../theme/home-assistant/variables.json";
import { prefix, readPrefix } from "./prefix";

// The path prefix of a request through Home Assistant's Ingress (decision 2).
const INGRESS_PREFIX = /^\/api\/hassio_ingress\/[A-Za-z0-9_-]{1,128}$/;

// Whether this page came through Home Assistant: the server gives the page its
// Ingress path as the prefix only then (decisions 5 and 7). HA-10's port serves
// under /boardtape, and a standalone install under nothing, so neither counts.
export function insideHomeAssistant(base: string = prefix()): boolean {
  return INGRESS_PREFIX.test(base);
}

// Home Assistant's page, when this page is framed in it. Inside Home Assistant
// the frame is a direct child of Home Assistant's page, so its parent is it.
function homeAssistantPage(win: Window): Window | null {
  if (!insideHomeAssistant(readPrefix(win.document))) return null;
  const parent = win.parent;
  return parent && parent !== win ? parent : null;
}

// --- 2. The fragment (decision 24) -------------------------------------------

// The address a bookmarklet made for Home Assistant opens, below the panel's own
// path (/<slug>, or /app/<slug>). The frame itself always loads at the app's
// root, and learns the panel's path only later, from the first answer below.
const PANEL_BOOKMARKLET = /^(?:\/[A-Za-z0-9_-]+){1,2}\/ingest\/bookmarklet\/?$/;

// Whether Home Assistant's address is the one its bookmarklet opens. Always
// false outside Home Assistant.
export function openedByBookmarklet(win: Window = window): boolean {
  const top = homeAssistantPage(win) ? win.top : null;
  try {
    return top !== null && PANEL_BOOKMARKLET.test(top.location.pathname);
  } catch {
    return false;
  }
}

// The address's fragment, cleared at once: Home Assistant's inside Home
// Assistant, this page's own otherwise. "" when there is none or it cannot be
// read.
export function takeFragment(win: Window = window): string {
  const target = (homeAssistantPage(win) ? win.top : null) ?? win;
  try {
    const { hash, pathname, search } = target.location;
    if (hash) {
      target.history.replaceState(target.history.state, "", pathname + search);
    }
    return hash;
  } catch {
    return "";
  }
}

// --- 3. Home Assistant's address (decision 9) --------------------------------

// Home Assistant's panel route: `prefix` is the panel's own path (/<slug>, or
// /app/<slug>), `path` the rest of the address, which names the screen.
export interface PanelRoute {
  prefix: string;
  path: string;
}

function panelRoute(data: unknown): PanelRoute | null {
  if (typeof data !== "object" || data === null) return null;
  const message = data as { type?: unknown; route?: unknown };
  if (message.type !== "home-assistant/properties") return null;
  if (typeof message.route !== "object" || message.route === null) return null;
  const route = message.route as { prefix?: unknown; path?: unknown };
  if (typeof route.prefix !== "string" || typeof route.path !== "string") return null;
  return { prefix: route.prefix, path: route.path };
}

// Ask Home Assistant for its panel route, and hear each change of it (a reload,
// a link to <panel>/<screen>, the back button). A message counts only when it
// comes from Home Assistant's page itself and from this page's own origin.
// Returns the function that stops listening. Does nothing outside Home
// Assistant.
export function followHomeAssistantAddress(
  onRoute: (route: PanelRoute) => void,
  win: Window = window,
): () => void {
  const page = homeAssistantPage(win);
  if (!page) return () => {};
  const origin = win.location.origin;
  const listener = (event: MessageEvent) => {
    if (event.source !== page || event.origin !== origin) return;
    const route = panelRoute(event.data);
    if (route) onRoute(route);
  };
  win.addEventListener("message", listener);
  page.postMessage({ type: "home-assistant/subscribe-properties" }, origin);
  return () => win.removeEventListener("message", listener);
}

// Put the screen in Home Assistant's address, under the panel's prefix, without
// reloading the frame. `path` is the screen's path below the app's root,
// without its leading slash (archive). With `replace`, it takes the place of the
// address now there instead of adding one. Does nothing outside Home Assistant.
export function showScreenInAddress(
  panelPrefix: string,
  path: string,
  win: Window = window,
  { replace = false }: { replace?: boolean } = {},
): void {
  const page = homeAssistantPage(win);
  if (!page) return;
  const message = { type: "home-assistant/navigate", path: `${panelPrefix}/${path}` };
  page.postMessage(replace ? { ...message, options: { replace } } : message, win.location.origin);
}

// --- 4. Home Assistant's light or dark theme (HA-7) --------------------------

// Whether Home Assistant shows its dark theme, from hass.themes.darkMode on its
// <home-assistant> element, where the spike read it. null when it cannot be
// read (outside Home Assistant, or a Home Assistant that has changed), and
// theme.tsx then goes by the background colour of Home Assistant's theme, or
// failing that by prefers-color-scheme (#482).
export function homeAssistantDarkMode(win: Window = window): boolean | null {
  const page = homeAssistantPage(win);
  if (!page) return null;
  try {
    const element = page.document.querySelector("home-assistant") as
      | (Element & { hass?: { themes?: { darkMode?: unknown } } })
      | null;
    const dark = element?.hass?.themes?.darkMode;
    return typeof dark === "boolean" ? dark : null;
  } catch {
    return null;
  }
}

// --- 5. Home Assistant's theme (ADR-0026) ------------------------------------

export type VariableKind = "color" | "length" | "font" | "number";

// The variables the UI reads, and what each must be. The same file names the
// Home Assistant frontend release they are checked against (HA-13).
export const HOME_ASSISTANT_VARIABLES = theme.variables as Readonly<Record<string, VariableKind>>;
export const HOME_ASSISTANT_RELEASE: string = theme.release;

// The CSS property each kind of value must be valid for.
const PROPERTY: Record<VariableKind, string> = {
  color: "color",
  length: "width",
  font: "font-family",
  number: "line-height",
};

// Never copied, whatever CSS.supports says: anything that could load a
// resource, refer to something else, or end the declaration.
const UNSAFE = /url\(|image|var\(|attr\(|env\(|expression|\/\*|[;{}<>\\@!]/i;
const FONT_LIST = /^[\w\s,"'-]+$/;

// A variable's value, if it is a plain value of its kind; null otherwise.
export function checkedValue(
  kind: VariableKind,
  raw: string,
  supports: (property: string, value: string) => boolean,
): string | null {
  const value = raw.trim();
  if (!value || value.length > 120 || UNSAFE.test(value)) return null;
  if (kind === "font" && !FONT_LIST.test(value)) return null;
  return supports(PROPERTY[kind], value) ? value : null;
}

// The listed variables as Home Assistant's page has them now, computed on its
// <html>, where Home Assistant puts its defaults and applies a user's theme,
// dark mode and colours. Values that fail checkedValue() are left out, and the
// UI's own fallbacks stand in for them. null outside Home Assistant, or when
// the page cannot be read.
export function readHomeAssistantTheme(win: Window = window): Record<string, string> | null {
  const page = homeAssistantPage(win);
  if (!page) return null;
  try {
    const style = page.getComputedStyle(page.document.documentElement);
    const { CSS } = win as Window & typeof globalThis;
    const supports = (property: string, value: string) => CSS.supports(property, value);
    const values: Record<string, string> = {};
    for (const [name, kind] of Object.entries(HOME_ASSISTANT_VARIABLES)) {
      const value = checkedValue(kind, style.getPropertyValue(name), supports);
      if (value !== null) values[name] = value;
    }
    return values;
  } catch {
    return null;
  }
}

// Calls `changed` when Home Assistant may have changed its theme: it rewrites
// the inline style of its <html> and its colour-scheme <meta> when a theme,
// dark mode or a colour changes. Returns the function that stops watching. The
// caller also looks again when the page is shown and on a timer, in case a
// change reaches neither.
export function watchHomeAssistantTheme(changed: () => void, win: Window = window): () => void {
  const page = homeAssistantPage(win);
  if (!page) return () => undefined;
  try {
    const { MutationObserver } = win as Window & typeof globalThis;
    const observer = new MutationObserver(() => changed());
    const doc = page.document;
    observer.observe(doc.documentElement, { attributes: true, attributeFilter: ["style", "class"] });
    const meta = doc.querySelector('meta[name="color-scheme"]');
    if (meta) observer.observe(meta, { attributes: true, attributeFilter: ["content"] });
    return () => observer.disconnect();
  } catch {
    return () => undefined;
  }
}

// Copy Home Assistant's values onto <html> (CSSOM, which the Content Security
// Policy allows), and remove any it no longer has, so the fallbacks in
// home-assistant.css apply to them.
export function applyHomeAssistantTheme(root: HTMLElement, values: Record<string, string> | null): void {
  for (const name of Object.keys(HOME_ASSISTANT_VARIABLES)) {
    const value = values?.[name];
    if (value === undefined) root.style.removeProperty(name);
    else if (root.style.getPropertyValue(name) !== value) root.style.setProperty(name, value);
  }
}
