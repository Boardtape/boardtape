// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Who is signed in, for every page (session.tsx provides it).

import { createContext, useContext } from "react";

import type { ErrorResponse } from "../api";
import type { SessionState } from "./calls";
import type { Fetch } from "./http";

export type Loaded = SessionState | { kind: "loading" };

export interface Session {
  state: Loaded;
  // The session ended under a screen that was open (#505, #506): a request of
  // the screen's was refused. Outside Home Assistant the server has also said
  // that nobody is signed in any more, or has not answered; the screen is kept
  // while the user signs in again. Inside it, `state` stays as it was, and the
  // shell says that Home Assistant's session has ended.
  ended: boolean;
  // Goes up when someone else signs in after a session ended: what the screen
  // held belonged to the user before, so the screen starts afresh.
  turn: number;
  // The page's fetch for the screens of a signed-in user (session.tsx).
  guarded: Fetch;
  // Ask the server again.
  refresh(): Promise<void>;
  signOut(): Promise<ErrorResponse | null>;
}

export const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession outside <SessionProvider>");
  return session;
}
