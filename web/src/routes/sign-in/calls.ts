// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The sign-in page's one call: POST /api/v1/auth/sign-in (work package 2.4,
// #128). It answers 204 and sets the session cookie.

import type { components, ErrorResponse } from "../../api";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";

export type SignInForm = components["schemas"]["SignIn"];

// null when signed in; otherwise why not. A wrong username and a wrong
// password get the same answer from the server (401 auth.sign_in_refused,
// AUTH-1), and too many attempts (429 auth.too_many_attempts, AUTH-3) gets one
// that says only to try again later. The call goes through its own client, not
// api(), so its 401 is the page's refusal and not "the session has ended".
export async function signIn(fetchFn: Fetch, form: SignInForm): Promise<ErrorResponse | null> {
  try {
    const { error, response } = await clientFor(fetchFn).POST("/api/v1/auth/sign-in", { body: form });
    return response.ok ? null : errorOf(error);
  } catch {
    return UNREACHABLE;
  }
}
