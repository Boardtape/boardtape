// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI's router: the History API, under the page's prefix (ADR-0023 decision
// 8). Inside Home Assistant it also keeps Home Assistant's address in step with
// the screen (decision 9): it opens the screen Home Assistant's address names,
// after a reload or from a link to <panel>/<screen>, and tells Home Assistant
// each new screen. The messages themselves are in lib/home-assistant.ts.
//
// It also asks before the screen is left while something on it is unsaved
// (useUnsavedChanges in context.ts). A link simply waits for the answer. Back
// and Forward cannot be stopped: when the page hears of one the address has
// already changed, so the screen stays while it asks, and *Stay* puts the
// address back. Each history entry carries its number for that, and *Stay*
// goes back by the difference, which leaves the history as it was. In Home
// Assistant's frame the numbers do not serve, because Home Assistant's own
// entries lie between the frame's: there *Stay* writes the screen's address
// again, in the frame and in Home Assistant.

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

import { ConfirmDialog } from "../components/ConfirmDialog";
import { followHomeAssistantAddress, showScreenInAddress } from "../lib/home-assistant";
import { prefix } from "../lib/prefix";
import { RouterContext, useRouter, type NavigateOptions, type RouteNote, type Router } from "./context";
import { currentPath, href, INGEST_BOOKMARKLET, isScreen, pageOf, pathOf } from "./routes";

function noteOf(value: unknown): RouteNote {
  if (typeof value !== "object" || value === null) return {};
  const v = value as Record<string, unknown>;
  const note: RouteNote = {};
  // Only a path that names a screen; nothing else is followed after sign-in.
  if (typeof v.from === "string" && isScreen(pageOf(pathOf(v.from)))) note.from = pathOf(v.from);
  return note;
}

// The number of a history entry, counted from the page the UI loaded on, which
// is numbered as the router mounts. Only an entry that a link to a place on the
// page (#main) has just made has none: undefined.
function numberOf(value: unknown): number | undefined {
  const number = (value as { entry?: unknown } | null)?.entry;
  return typeof number === "number" ? number : undefined;
}

// What the router asks about: what to do on *Leave*, and on *Stay*.
interface Asking {
  leave(): void;
  stay(): void;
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
  // The same, for the pages that show it (the bookmarklet section).
  const [panelPrefix, setPanelPrefix] = useState<string | null>(null);

  // The number of the history entry the screen on show belongs to, and its
  // address.
  const entry = useRef(numberOf(win.history.state) ?? 0);
  const shown = useRef(win.location.href);

  // How many forms on the page hold unsaved edits.
  const holds = useRef(0);
  // The same, for what is drawn: whether there are any.
  const [unsaved, setUnsaved] = useState(false);
  const hold = useCallback(() => {
    const count = (by: 1 | -1) => {
      holds.current += by;
      setUnsaved(holds.current > 0);
    };
    count(1);
    return () => count(-1);
  }, []);
  const [asking, setAsking] = useState<Asking | null>(null);
  // Mounted with the first question, and kept, so it can give the focus back.
  const [asked, setAsked] = useState(false);
  const ask = useCallback((question: Asking) => {
    setAsked(true);
    setAsking(question);
  }, []);
  const answer = (then: "leave" | "stay") => {
    setAsking(null);
    asking?.[then]();
  };

  const go = useCallback(
    (path: string, { replace = false, quiet = false, note = {} }: NavigateOptions) => {
      const to = pathOf(path);
      const target = href(to, base);
      if (!replace) entry.current += 1;
      const kept = { ...note, entry: entry.current };
      if (replace) win.history.replaceState(kept, "", target);
      else win.history.pushState(kept, "", target);
      shown.current = win.location.href;
      setState((s) => ({ path: to, note: noteOf(note), changes: s.changes + (quiet || s.path === to ? 0 : 1) }));
    },
    [base, win],
  );

  // *Stay*, after the address has changed: back to the screen on show.
  const restore = useCallback(() => {
    const { path, note } = current.current;
    if (panel.current === null) {
      const by = entry.current - (numberOf(win.history.state) ?? 0);
      if (by !== 0) win.history.go(by);
      return;
    }
    if (currentPath(win.location.pathname, base) !== path) {
      win.history.replaceState({ ...note, entry: entry.current }, "", href(path, base));
    }
    shown.current = win.location.href;
    // A new state, though equal: the effect below then tells Home Assistant.
    setState((s) => ({ ...s }));
  }, [base, win]);

  useEffect(() => {
    if (numberOf(win.history.state) === undefined) {
      win.history.replaceState({ ...(win.history.state as object | null), entry: entry.current }, "");
    }
    const onPop = () => {
      // A link to the place already on show makes no entry of its own: Firefox
      // replaces the entry it is on, which loses that entry's number.
      const again = win.location.href === shown.current;
      const show = () => {
        entry.current = numberOf(win.history.state) ?? 0;
        shown.current = win.location.href;
        setState((s) => {
          const path = currentPath(win.location.pathname, base);
          return s.path === path ? s : { path, note: noteOf(win.history.state), changes: s.changes + 1 };
        });
      };
      if (currentPath(win.location.pathname, base) === current.current.path) {
        // A place on the same screen, or back on it before the question was
        // answered. A link to a place has just made its entry: number it, or
        // give it back the number it had if the link was to the same place.
        setAsking(null);
        if (numberOf(win.history.state) === undefined) {
          win.history.replaceState({ ...current.current.note, entry: entry.current + (again ? 0 : 1) }, "");
        }
        show();
      } else if (holds.current > 0) {
        ask({ leave: show, stay: restore });
      } else {
        show();
      }
    };
    win.addEventListener("popstate", onPop);
    return () => win.removeEventListener("popstate", onPop);
  }, [ask, base, restore, win]);

  useEffect(
    () =>
      followHomeAssistantAddress((route) => {
        const first = panel.current === null;
        panel.current = route.prefix;
        setPanelPrefix(route.prefix);
        const path = pathOf(route.path);
        // An address at the panel's root names no screen, and one that names
        // the screen already open needs nothing: keep it, and on the first
        // answer put it in Home Assistant's address.
        if (path === "" || path === current.current.path) {
          setAsking(null);
          if (first) setState((s) => ({ ...s }));
          return;
        }
        const show = () => go(path, { replace: true, quiet: first });
        if (holds.current > 0) ask({ leave: show, stay: restore });
        else show();
      }, win),
    [ask, go, restore, win],
  );

  // The bookmarklet's address is only ever Home Assistant's own, so it is not
  // put there again, and the screen's address takes its place: Home Assistant's
  // Back would otherwise return to it, and be sent on again.
  //
  // It reads the prefix from the render, not from `panel`: Home Assistant's
  // first answer can come between a render and its effect, and the screen
  // drawn before the answer must not then be put in Home Assistant's address,
  // over the screen the answer named.
  const fromBookmarklet = useRef(false);
  useEffect(() => {
    if (panelPrefix === null || state.path === "") return;
    if (state.path !== INGEST_BOOKMARKLET) {
      showScreenInAddress(panelPrefix, state.path, win, { replace: fromBookmarklet.current });
    }
    fromBookmarklet.current = state.path === INGEST_BOOKMARKLET;
  }, [state, panelPrefix, win]);

  const router = useMemo<Router>(
    () => ({
      path: state.path,
      page: pageOf(state.path),
      note: state.note,
      changes: state.changes,
      panel: panelPrefix,
      navigate: (path, options = {}) => {
        if (options.onlyFrom !== undefined && pathOf(options.onlyFrom) !== currentPath(win.location.pathname, base)) return;
        const move = () => go(path, options);
        if (holds.current > 0 && !options.saved && pathOf(path) !== current.current.path) ask({ leave: move, stay() {} });
        else move();
      },
      leave: (action) => {
        if (holds.current > 0) ask({ leave: action, stay() {} });
        else action();
      },
      hold,
      unsaved,
    }),
    [state, panelPrefix, ask, go, hold, unsaved, base, win],
  );

  return (
    <RouterContext.Provider value={router}>
      {/* Before the page: closing the dialog gives the focus back, and only
          then does a new screen take it for its heading. */}
      {asked && (
        <ConfirmDialog
          open={asking !== null}
          title="Leave without saving?"
          files="Untouched."
          confirmLabel="Leave"
          cancelLabel="Stay"
          onConfirm={() => answer("leave")}
          onCancel={() => answer("stay")}
        >
          <p>This page has changes that are not saved. Leaving it loses them.</p>
        </ConfirmDialog>
      )}
      {children}
    </RouterContext.Provider>
  );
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
// entry), for the redirects between sign-in, setup and the screens. Only from
// the page it was rendered on: inside Home Assistant, the address Home
// Assistant names can arrive between the render and the move, and then wins.
export function Redirect({ to, quiet = false, note }: { to: string; quiet?: boolean; note?: RouteNote }) {
  const { navigate, path } = useRouter();
  const from = note?.from;
  useEffect(
    () => navigate(to, { replace: true, quiet, note: { from }, onlyFrom: path }),
    [navigate, to, quiet, from, path],
  );
  return null;
}
