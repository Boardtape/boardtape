// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The security section's calls, to the routes of work package 2.4 (#128):
// changing the password and ending the other sessions (AUTH-5), the API keys
// (AUTH-7) and the audit log (AUTH-9); and work package 7.18's, for Boardtape's
// own port inside Home Assistant: who you sign in there as, a first username and
// password, a reset of a lost one (ADR-0032), and whether the port is on. Through the generated client with the
// page's fetch, so that the tests answer them.

import type {
  ApiKeyInfo,
  BootSetting,
  SessionInfo,
  AuditEntryInfo,
  CreatedApiKey,
  EndedSessions,
  PageApiKeyInfo,
  PageAuditEntryInfo,
} from "../../../api/schema";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";

export type { ApiKeyInfo, AuditEntryInfo, CreatedApiKey, SessionInfo };

// The boot-time setting that turns on Boardtape's own port (HA-10).
export const OWN_PORT_SETTING = "home_assistant.port";

// How many audit entries a page holds.
export const AUDIT_PAGE_SIZE = 50;

// The keys a page of the list holds: more than anyone keeps, so the list is one
// page in practice, and a further page is still offered.
export const KEY_PAGE_SIZE = 100;

export function changePassword(fetchFn: Fetch, current: string, next: string): Promise<Result<undefined>> {
  return done(() =>
    clientFor(fetchFn).POST("/api/v1/auth/password", { body: { current_password: current, new_password: next } }),
  );
}

export function firstPassword(fetchFn: Fetch, username: string, password: string): Promise<Result<undefined>> {
  return done(() =>
    clientFor(fetchFn).POST("/api/v1/auth/first-password", { body: { username, new_password: password } }),
  );
}

// Without the current password: the server takes it through Home Assistant only.
export function resetPassword(fetchFn: Fetch, next: string): Promise<Result<undefined>> {
  return done(() => clientFor(fetchFn).POST("/api/v1/auth/reset-password", { body: { new_password: next } }));
}

export function account(fetchFn: Fetch): Promise<Result<SessionInfo>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/auth/session"));
}

// The own port, or null when it is off; what the server started with.
export async function ownPort(fetchFn: Fetch): Promise<Result<number | null>> {
  const result = await attempt(() => clientFor(fetchFn).GET("/api/v1/settings"));
  if (!result.ok) return result;
  const setting: BootSetting | undefined = result.data.items.find((s) => s.name === OWN_PORT_SETTING);
  const value = setting?.value;
  return { ok: true, data: typeof value === "number" ? value : null };
}

export function endOtherSessions(fetchFn: Fetch): Promise<Result<EndedSessions>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/auth/end-other-sessions"));
}

export function listKeys(fetchFn: Fetch, cursor: string | null = null): Promise<Result<PageApiKeyInfo>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/auth/keys", {
      params: { query: { limit: KEY_PAGE_SIZE, cursor: cursor ?? undefined } },
    }),
  );
}

export function createKey(fetchFn: Fetch, name: string): Promise<Result<CreatedApiKey>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/auth/keys", { body: { name } }));
}

export function revokeKey(fetchFn: Fetch, id: number): Promise<Result<undefined>> {
  return done(() => clientFor(fetchFn).DELETE("/api/v1/auth/keys/{key_id}", { params: { path: { key_id: id } } }));
}

export function listAudit(fetchFn: Fetch, cursor: string | null = null): Promise<Result<PageAuditEntryInfo>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/audit-log", {
      params: { query: { limit: AUDIT_PAGE_SIZE, cursor: cursor ?? undefined } },
    }),
  );
}

// A call answered with 204 and no body.
async function done(call: () => Promise<{ error?: unknown; response: Response }>): Promise<Result<undefined>> {
  const result = await attempt(async () => {
    const { error, response } = await call();
    return { error, response, data: response.ok ? null : undefined };
  });
  return result.ok ? { ok: true, data: undefined } : result;
}
