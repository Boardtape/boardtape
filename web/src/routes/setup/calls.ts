// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The setup page's one call: POST /api/v1/setup (work package 2.3, #121). It
// creates the administrator and signs them in, with a session cookie.

import type { components, ErrorResponse } from "../../api";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";

// null when the administrator was created; otherwise why not: a missing, wrong
// or used token (403 setup.token_refused, the same answer for all three,
// SETUP-4), a host the wizard is not served to (403 setup.host_not_allowed,
// whose hint says what to do, SETUP-3), or a field the server refuses (422,
// naming it in `fields`).
export type CreateAdmin = components["schemas"]["CreateAdmin"];

export async function createAdministrator(fetchFn: Fetch, form: CreateAdmin): Promise<ErrorResponse | null> {
  try {
    const { error, response } = await clientFor(fetchFn).POST("/api/v1/setup", { body: form });
    return response.ok ? null : errorOf(error);
  } catch {
    return UNREACHABLE;
  }
}
