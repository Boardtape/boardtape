// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The shell's two calls: who is signed in, and sign out. STAND-IN: the paths
// and bodies here are this module's guess until work package 2.4 (#96) adds
// the routes; the tests and `pnpm dev` with VITE_BOARDTAPE_MOCK=1 answer them
// from mock-server.ts. When #96 merges, replace each call() with the generated
// client's api().GET or api().POST, and keep the return types.

import type { ErrorResponse } from "../api";
import { url } from "../lib/prefix";
import { call, type Fetch } from "./http";

// How the actor was signed in (from the server's Actor.via, PR #117).
export type Via = "session" | "home_assistant";

export type SessionState =
  | { kind: "signed-in"; username: string; via: Via }
  | { kind: "signed-out" }
  // No administrator yet: outside Home Assistant the API answers 503 until
  // setup is done (SETUP-1).
  | { kind: "setup" }
  | { kind: "failed"; error: ErrorResponse };

// The ErrorResponse code of the 503 before setup. STAND-IN until #95.
export const SETUP_REQUIRED = "setup.required";

const UNEXPECTED: ErrorResponse = {
  code: "client.unexpected_answer",
  message: "Boardtape gave an answer this page does not understand.",
  hint: "Reload the page. If it happens again, the server and the page may be different versions.",
  retryable: false,
  fields: [],
};

export async function currentSession(fetchFn: Fetch): Promise<SessionState> {
  const answer = await call(fetchFn, "GET", url("/api/v1/auth/session"));
  if (answer.status === 200) {
    const body = answer.body as { username?: unknown; via?: unknown } | null;
    if (typeof body?.username === "string") {
      const via: Via = body.via === "home_assistant" ? "home_assistant" : "session";
      return { kind: "signed-in", username: body.username, via };
    }
  }
  if (answer.status === 401) return { kind: "signed-out" };
  if (answer.status === 503 && answer.error?.code === SETUP_REQUIRED) return { kind: "setup" };
  return { kind: "failed", error: answer.error ?? { ...UNEXPECTED } };
}

export async function signOut(fetchFn: Fetch): Promise<ErrorResponse | null> {
  const answer = await call(fetchFn, "POST", url("/api/v1/auth/sign-out"), {});
  // A 401 is a session that had already ended: signed out either way.
  return answer.error && answer.status !== 401 ? answer.error : null;
}
