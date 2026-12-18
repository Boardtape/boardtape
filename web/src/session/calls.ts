// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The shell's two calls: who is signed in (GET /api/v1/auth/session), and sign
// out (POST /api/v1/auth/sign-out), from work package 2.4 (#128). Both go
// through the generated client with the page's fetch (clientFor), so the tests
// can answer them from test/mock-server.ts.

import type { ErrorResponse } from "../api";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "./http";

// How the actor was signed in (the server's Actor.via). The server may add
// values; anything else is shown as a Boardtape session.
export type Via = "session" | "home_assistant";

export type SessionState =
  // `name` is the name to show: the username, or for a user Home Assistant's
  // sign-in created (who has none) the name Home Assistant gave them.
  | { kind: "signed-in"; name: string; via: Via }
  | { kind: "signed-out" }
  // No administrator yet: outside Home Assistant the API answers 503 until
  // setup is done (SETUP-1, #121).
  | { kind: "setup" }
  | { kind: "failed"; error: ErrorResponse };

// The ErrorResponse code of the 503 before setup (api/errors.py SetupRequired).
export const SETUP_REQUIRED = "setup.required";

// Shown for a Home Assistant user whose name Home Assistant did not send.
export const UNNAMED_HOME_ASSISTANT_USER = "Home Assistant user";

export async function currentSession(fetchFn: Fetch): Promise<SessionState> {
  try {
    const { data, error, response } = await clientFor(fetchFn).GET("/api/v1/auth/session");
    if (data) {
      const via: Via = data.via === "home_assistant" ? "home_assistant" : "session";
      const name = data.username ?? data.display_name ?? UNNAMED_HOME_ASSISTANT_USER;
      return { kind: "signed-in", name, via };
    }
    if (response.status === 401) return { kind: "signed-out" };
    const failure = errorOf(error);
    if (response.status === 503 && failure.code === SETUP_REQUIRED) return { kind: "setup" };
    return { kind: "failed", error: failure };
  } catch {
    return { kind: "failed", error: UNREACHABLE };
  }
}

export async function signOut(fetchFn: Fetch): Promise<ErrorResponse | null> {
  try {
    const { error, response } = await clientFor(fetchFn).POST("/api/v1/auth/sign-out");
    // A 401 is a session that had already ended: signed out either way.
    return response.ok || response.status === 401 ? null : errorOf(error);
  } catch {
    return UNREACHABLE;
  }
}
