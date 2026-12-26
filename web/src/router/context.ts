// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The router's state, for every page (router.tsx provides it).

import { createContext, useContext, useEffect, useLayoutEffect } from "react";

import type { Page } from "./routes";

// What a redirect carries to the next page, kept in the history entry's state
// so it lasts through a reload: the path the user asked for before signing in
// (or setting up).
export interface RouteNote {
  from?: string;
}

export interface NavigateOptions {
  // No new history entry.
  replace?: boolean;
  // Not counted in `changes`: a redirect the user did not ask for, such as the
  // root's on the first page.
  quiet?: boolean;
  note?: RouteNote;
  // Never asks about unsaved edits: they have just been saved.
  saved?: boolean;
  // Only from this path: a redirect decided on a page that the address has
  // left since, such as for Home Assistant's answer, does nothing.
  onlyFrom?: string;
}

export interface Router {
  // The path below the app's root ("ingest"), and the page it names.
  path: string;
  page: Page;
  note: RouteNote;
  // How many times the page has changed since the UI loaded, by the user or
  // after a sign-in or sign-out: 0 on the first page. Pages move focus to their
  // heading when it is not 0, so a change of page is announced (UI-3).
  changes: number;
  // Inside Home Assistant, the path of Boardtape's panel (/<slug>, or
  // /app/<slug>), once Home Assistant's page has said it; null until then, and
  // always outside Home Assistant. The router is the only one that asks Home
  // Assistant: a second subscription would be answered with the route as it
  // was, and the router would follow that back (#362).
  panel: string | null;
  // While something on the page is unsaved, asks before it moves to another path.
  navigate(path: string, options?: NavigateOptions): void;
  // Runs `action`, which leaves the page some other way (signing out), after
  // asking in the same case.
  leave(action: () => void): void;
  // Says that something on the page is unsaved, until the function it returns
  // is called. For useUnsavedChanges.
  hold(): () => void;
  // Whether anything on the page is unsaved, for the frame to say so inside
  // Home Assistant (shell/Shell.tsx).
  unsaved: boolean;
}

export const RouterContext = createContext<Router | null>(null);

export function useRouter(): Router {
  const router = useContext(RouterContext);
  if (!router) throw new Error("useRouter outside <RouterProvider>");
  return router;
}

// The one guard for unsaved edits (SET-5, #250). A form calls it with whether
// it holds any. While one does, a link, the browser's Back and Forward, and
// signing out ask first, and *Stay* keeps the edits (router.tsx); closing or
// reloading the tab makes the browser ask. Nothing can ask when Home
// Assistant's own sidebar takes the page away, so there the frame says to save
// first (shell/Shell.tsx, #564). The `beforeunload` listener is there only
// while something is unsaved, so the page can still go into the back/forward
// cache otherwise.
export function useUnsavedChanges(unsaved: boolean): void {
  const { hold } = useRouter();
  // Before the browser can deliver another event, and gone with the form, so a
  // page that replaces it (the sign-in page) is not held.
  useLayoutEffect(() => (unsaved ? hold() : undefined), [unsaved, hold]);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);
}
