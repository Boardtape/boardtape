// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Who is signed in, for the whole UI. The shell asks once when it loads, again
// after a sign-in, a sign-out or setup, and again whenever an API call answers
// 401, which is a session that has ended (or, inside Home Assistant, a Home
// Assistant session that has).
//
// A session can end under a screen that is open, with edits on it that are
// not saved (#505, #506). So the screens of a signed-in user call through
// `guarded`, which sees every 401 before the screen does:
//
// - Outside Home Assistant it asks the server who is signed in. If nobody is
//   (or the server does not answer), the session has `ended`: App.tsx keeps
//   the screen, hidden, and shows sign-in in its place. A request that only
//   reads (GET) then waits, and is sent again once the same user has signed
//   in, so a screen that was loading goes on loading. A request that changes
//   something is answered with its 401 at once and never sent again by
//   itself: someone who signs in a day later is not the one to find that a
//   delete they asked for then has just happened. What was typed stays in the
//   screen, and the user asks again.
// - Inside Home Assistant there is no sign-in to show: the session has
//   `ended`, the screen stays as it is, and the shell says so and offers to
//   reload (Shell.tsx).

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { api } from "../api";
import { insideHomeAssistant } from "../lib/home-assistant";
import { currentSession, signOut as callSignOut, type SessionState } from "./calls";
import { SessionContext, type Loaded } from "./context";
import { useFetch, type Fetch } from "./http";

// A request that waits for the user to sign in again.
interface Waiting {
  input: string;
  init?: RequestInit;
  refused: Response;
  answer(response: Response | Promise<Response>): void;
}

function onlyReads(init?: RequestInit): boolean {
  const method = (init?.method ?? "GET").toUpperCase();
  return method === "GET" || method === "HEAD";
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const fetchFn = useFetch();
  const [state, setState] = useState<Loaded>({ kind: "loading" });
  const [ended, setEnded] = useState(false);
  const [turn, setTurn] = useState(0);
  // The same, as they are now: a request's answer cannot wait for a render.
  const now = useRef<{ state: Loaded; ended: boolean; user: string | null }>({ state, ended, user: null });
  const waiting = useRef<Waiting[]>([]);
  // Each question to the server, in order: an answer to an older one never
  // replaces the answer to a newer one.
  const asked = useRef(0);
  const shown = useRef(0);
  const guard = useRef<Fetch>(fetchFn);

  // What the server said last. `leaving`: the user signed out themself.
  const show = useCallback((next: SessionState, leaving = false) => {
    const before = now.current;
    let nowEnded = before.ended;
    let user = before.user;
    if (next.kind === "signed-in") {
      nowEnded = false;
      const same = user === null || user === next.name;
      if (!same) setTurn((n) => n + 1);
      user = next.name;
      // The requests that waited: sent again for the same user, refused for another.
      for (const held of waiting.current.splice(0)) {
        held.answer(same ? guard.current(held.input, held.init) : held.refused);
      }
    } else if (leaving || next.kind === "setup") {
      nowEnded = false;
      user = null;
      for (const held of waiting.current.splice(0)) held.answer(held.refused);
    } else if (before.state.kind === "signed-in" && !insideHomeAssistant()) {
      // Signed out, or no answer, under a screen that was open.
      nowEnded = true;
    }
    now.current = { state: next, ended: nowEnded, user };
    setState(next);
    setEnded(nowEnded);
  }, []);

  const ask = useCallback(
    async (leaving = false) => {
      const question = ++asked.current;
      const next = await currentSession(fetchFn);
      if (question < shown.current) return;
      shown.current = question;
      show(next, leaving);
    },
    [fetchFn, show],
  );

  const refresh = useCallback(() => ask(), [ask]);

  useEffect(() => {
    void ask();
  }, [ask]);

  // One question for all the requests refused together.
  const checking = useRef<Promise<void> | null>(null);
  const guarded = useCallback<Fetch>(
    async (input, init) => {
      const response = await fetchFn(input, init);
      if (response.status !== 401) return response;
      if (insideHomeAssistant()) {
        now.current = { ...now.current, ended: true };
        setEnded(true);
        return response;
      }
      if (now.current.state.kind !== "signed-in" && !now.current.ended) return response;
      if (!now.current.ended) {
        checking.current ??= ask().finally(() => {
          checking.current = null;
        });
        await checking.current;
      }
      // Still signed in, or signed out by the user meanwhile: the screen's to read.
      if (!now.current.ended || !onlyReads(init)) return response;
      return new Promise<Response>((answer) => {
        waiting.current.push({ input, init, refused: response, answer });
      });
    },
    [fetchFn, ask],
  );
  useEffect(() => {
    guard.current = guarded;
  }, [guarded]);

  // A 401 from any call through the generated client ends the signed-in state.
  useEffect(() => {
    const watch = {
      onResponse({ response }: { response: Response }) {
        if (response.status === 401) void refresh();
        return undefined;
      },
    };
    api().use(watch);
    return () => api().eject(watch);
  }, [refresh]);

  const signOut = useCallback(async () => {
    const error = await callSignOut(fetchFn);
    if (!error) await ask(true);
    return error;
  }, [fetchFn, ask]);

  const session = useMemo(
    () => ({ state, ended, turn, guarded, refresh, signOut }),
    [state, ended, turn, guarded, refresh, signOut],
  );
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}
