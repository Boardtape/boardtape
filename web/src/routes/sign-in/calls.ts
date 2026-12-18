// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The sign-in page's one call. STAND-IN: the path and body are this module's
// guess until work package 2.4 (#96) adds the route; the tests and `pnpm dev`
// with VITE_BOARDTAPE_MOCK=1 answer it from session/mock-server.ts. When #96
// merges, replace call() with the generated client's api().POST.

import type { ErrorResponse } from "../../api";
import { url } from "../../lib/prefix";
import { call, type Fetch } from "../../session/http";

export interface SignInForm {
  username: string;
  password: string;
}

// null when signed in; otherwise why not. A wrong username and a wrong
// password get the same answer from the server (AUTH-1), and so too many
// attempts (AUTH-3) gets one that says only to try again later.
export async function signIn(fetchFn: Fetch, form: SignInForm): Promise<ErrorResponse | null> {
  const answer = await call(fetchFn, "POST", url("/api/v1/auth/sign-in"), form);
  return answer.error;
}
