// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { expect, test } from "vitest";

import { currentSession, signOut, UNNAMED_HOME_ASSISTANT_USER } from "./calls";
import { UNREACHABLE, type Fetch } from "./http";

function answering(status: number, body: unknown): Fetch {
  return async () =>
    new Response(body === null ? null : JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
}

const SETUP_REQUIRED = { code: "setup.required", message: "Not set up.", hint: null, retryable: false, fields: [] };

test("the session names the user by username, else by Home Assistant's name", async () => {
  expect(
    await currentSession(answering(200, { user_id: 1, username: "synthetic-admin", display_name: null, via: "session" })),
  ).toEqual({ kind: "signed-in", name: "synthetic-admin", via: "session" });
  expect(
    await currentSession(
      answering(200, { user_id: 2, username: null, display_name: "Synthetic Person", via: "home_assistant" }),
    ),
  ).toEqual({ kind: "signed-in", name: "Synthetic Person", via: "home_assistant" });
  expect(
    await currentSession(answering(200, { user_id: 3, username: null, display_name: null, via: "home_assistant" })),
  ).toEqual({ kind: "signed-in", name: UNNAMED_HOME_ASSISTANT_USER, via: "home_assistant" });
  // A `via` the UI does not know yet is shown as Boardtape's own sign-in.
  expect(
    await currentSession(answering(200, { user_id: 4, username: "synthetic-admin", display_name: null, via: "new" })),
  ).toMatchObject({ kind: "signed-in", via: "session" });
});

test("401 is signed out, 503 setup.required is setup, anything else failed", async () => {
  expect(await currentSession(answering(401, { ...SETUP_REQUIRED, code: "auth.unauthenticated" }))).toEqual({
    kind: "signed-out",
  });
  expect(await currentSession(answering(503, SETUP_REQUIRED))).toEqual({ kind: "setup" });
  expect(await currentSession(answering(502, "<html>Bad gateway</html>"))).toEqual({
    kind: "failed",
    error: UNREACHABLE,
  });
  expect(
    await currentSession(async () => {
      throw new TypeError("Failed to fetch");
    }),
  ).toEqual({ kind: "failed", error: UNREACHABLE });
});

test("signing out of a session that had already ended is not an error", async () => {
  expect(await signOut(answering(204, null))).toBeNull();
  expect(await signOut(answering(401, { ...SETUP_REQUIRED, code: "auth.unauthenticated" }))).toBeNull();
  expect(await signOut(answering(500, { ...SETUP_REQUIRED, code: "http.internal" }))).toMatchObject({
    code: "http.internal",
  });
});
