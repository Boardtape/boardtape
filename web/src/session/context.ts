// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Who is signed in, for every page (session.tsx provides it).

import { createContext, useContext } from "react";

import type { ErrorResponse } from "../api";
import type { SessionState } from "./calls";

export type Loaded = SessionState | { kind: "loading" };

export interface Session {
  state: Loaded;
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
