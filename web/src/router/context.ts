// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The router's state, for every page (router.tsx provides it).

import { createContext, useContext } from "react";

import type { Page } from "./routes";

// What a redirect carries to the next page, kept in the history entry's state
// so it lasts through a reload: the path the user asked for before signing in
// (or setting up), and whether setup has just been done.
export interface RouteNote {
  from?: string;
  setUp?: boolean;
}

export interface NavigateOptions {
  // No new history entry.
  replace?: boolean;
  // Not counted in `changes`: a redirect the user did not ask for, such as the
  // root's on the first page.
  quiet?: boolean;
  note?: RouteNote;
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
  navigate(path: string, options?: NavigateOptions): void;
}

export const RouterContext = createContext<Router | null>(null);

export function useRouter(): Router {
  const router = useContext(RouterContext);
  if (!router) throw new Error("useRouter outside <RouterProvider>");
  return router;
}
