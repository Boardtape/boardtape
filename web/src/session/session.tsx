// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Who is signed in, for the whole UI. The shell asks once when it loads, again
// after a sign-in, a sign-out or setup, and again whenever an API call answers
// 401, which is a session that has ended (or, inside Home Assistant, a Home
// Assistant session that has).

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { api } from "../api";
import { currentSession, signOut as callSignOut } from "./calls";
import { SessionContext, type Loaded } from "./context";
import { useFetch } from "./http";

export function SessionProvider({ children }: { children: ReactNode }) {
  const fetchFn = useFetch();
  const [state, setState] = useState<Loaded>({ kind: "loading" });

  const refresh = useCallback(async () => {
    setState(await currentSession(fetchFn));
  }, [fetchFn]);

  useEffect(() => {
    let live = true;
    void currentSession(fetchFn).then((next) => live && setState(next));
    return () => {
      live = false;
    };
  }, [fetchFn]);

  // A 401 from any call through the generated client ends the signed-in state.
  useEffect(() => {
    const ended = {
      onResponse({ response }: { response: Response }) {
        if (response.status === 401) void refresh();
        return undefined;
      },
    };
    api().use(ended);
    return () => api().eject(ended);
  }, [refresh]);

  const signOut = useCallback(async () => {
    const error = await callSignOut(fetchFn);
    if (!error) await refresh();
    return error;
  }, [fetchFn, refresh]);

  const session = useMemo(() => ({ state, refresh, signOut }), [state, refresh, signOut]);
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}
