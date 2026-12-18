// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The setup page's one call. STAND-IN: the path and body are this module's
// guess until work package 2.3 (#95) adds the route; the tests and `pnpm dev`
// with VITE_BOARDTAPE_MOCK=1 answer it from session/mock-server.ts. When #95
// merges, replace call() with the generated client's api().POST.

import type { ErrorResponse } from "../../api";
import { url } from "../../lib/prefix";
import { call, type Fetch } from "../../session/http";

export interface SetupForm {
  token: string;
  username: string;
  password: string;
}

// null when the administrator was created; otherwise why not. A missing, wrong
// or used token gets the same answer from the server (SETUP-4).
export async function createAdministrator(fetchFn: Fetch, form: SetupForm): Promise<ErrorResponse | null> {
  const answer = await call(fetchFn, "POST", url("/api/v1/setup"), form);
  return answer.error;
}
