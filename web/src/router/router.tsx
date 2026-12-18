// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI's router: the History API, under the page's prefix (ADR-0023 decision
// 8). Inside Home Assistant it also keeps Home Assistant's address in step with
// the screen (decision 9): it opens the screen Home Assistant's address names,
// after a reload or from a link to <panel>/<screen>, and tells Home Assistant
// each new screen. The messages themselves are in lib/home-assistant.ts.

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type AnchorHTMLAttributes,
  type MouseEvent,
  type ReactNode,
} from "react";

import { followHomeAssistantAddress, showScreenInAddress } from "../lib/home-assistant";
import { prefix } from "../lib/prefix";
import { RouterContext, useRouter, type NavigateOptions, type RouteNote, type Router } from "./context";
import { currentPath, href, isScreen, pageOf, pathOf } from "./routes";

function noteOf(value: unknown): RouteNote {
  if (typeof value !== "object" || value === null) return {};
  const v = value as Record<string, unknown>;
  const note: RouteNote = {};
  // Only a path that names a screen; nothing else is followed after sign-in.
  if (typeof v.from === "string" && isScreen(pageOf(pathOf(v.from)))) note.from = pathOf(v.from);
  if (v.setUp === true) note.setUp = true;
  return note;
}

interface RouterState {
  path: string;
  note: RouteNote;
  changes: number;
}

export function RouterProvider({ children, win = window }: { children: ReactNode; win?: Window }) {
  const base = prefix();
  const [state, setState] = useState<RouterState>(() => ({
    path: currentPath(win.location.pathname, base),
    note: noteOf(win.history.state),
    changes: 0,
  }));
  const current = useRef(state);
  useLayoutEffect(() => {
    current.current = state;
  }, [state]);
  // Home Assistant's panel prefix, once its first answer has come. Until then
  // the UI tells Home Assistant nothing, so a reload at <panel>/<screen> is not
  // overwritten before Home Assistant has said which screen that is.
  const panel = useRef<string | null>(null);

  const go = useCallback(
    (path: string, { replace = false, quiet = false, note = {} }: NavigateOptions) => {
      const to = pathOf(path);
      const target = href(to, base);
      if (replace) win.history.replaceState(note, "", target);
      else win.history.pushState(note, "", target);
      setState((s) => ({ path: to, note: noteOf(note), changes: s.changes + (quiet || s.path === to ? 0 : 1) }));
    },
    [base, win],
  );

  useEffect(() => {
    const onPop = () =>
      setState((s) => {
        const path = currentPath(win.location.pathname, base);
        return s.path === path ? s : { path, note: noteOf(win.history.state), changes: s.changes + 1 };
      });
    win.addEventListener("popstate", onPop);
    return () => win.removeEventListener("popstate", onPop);
  }, [base, win]);

  useEffect(
    () =>
      followHomeAssistantAddress((route) => {
        const first = panel.current === null;
        panel.current = route.prefix;
        const path = pathOf(route.path);
        // An address at the panel's root names no screen, and one that names
        // the screen already open needs nothing: keep it, and on the first
        // answer put it in Home Assistant's address.
        if (path === "" || path === current.current.path) {
          if (first) setState((s) => ({ ...s }));
          return;
        }
        go(path, { replace: true, quiet: first });
      }, win),
    [go, win],
  );

  useEffect(() => {
    if (panel.current !== null && state.path !== "") showScreenInAddress(panel.current, state.path, win);
  }, [state, win]);

  const router = useMemo<Router>(
    () => ({
      path: state.path,
      page: pageOf(state.path),
      note: state.note,
      changes: state.changes,
      navigate: (path, options = {}) => go(path, options),
    }),
    [state, go],
  );

  return <RouterContext.Provider value={router}>{children}</RouterContext.Provider>;
}

// A link to a page of the UI. A plain click changes the page in place; a click
// with a modifier, or the middle button, is left to the browser (a new tab).
export function Link({
  to,
  children,
  ...rest
}: { to: string; children: ReactNode } & Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href">) {
  const { navigate } = useRouter();
  const onClick = (event: MouseEvent<HTMLAnchorElement>) => {
    rest.onClick?.(event);
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(to);
  };
  return (
    <a {...rest} href={href(pathOf(to))} onClick={onClick}>
      {children}
    </a>
  );
}

// Moves to another page once rendered, replacing the address (no new history
// entry), for the redirects between sign-in, setup and the screens.
export function Redirect({ to, quiet = false, note }: { to: string; quiet?: boolean; note?: RouteNote }) {
  const { navigate } = useRouter();
  const from = note?.from;
  const setUp = note?.setUp;
  useEffect(() => navigate(to, { replace: true, quiet, note: { from, setUp } }), [navigate, to, quiet, from, setUp]);
  return null;
}
