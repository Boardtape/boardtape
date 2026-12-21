// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the audit log (AUTH-8, AUTH-9) names an entry's action, who acted, what
// it was done to and its details. Actions, actor kinds and target types are
// open strings (ADR-0007): one this version does not name is still shown, from
// the server's own words.

import type { AuditEntryInfo } from "./calls";

// The actions whose words would read badly made from their names.
const ACTIONS: Record<string, string> = {
  "account.sign_in": "Signed in",
  "account.sign_in_failed": "Sign-in refused",
  "account.sign_out": "Signed out",
  "account.change_password": "Changed the password",
  "account.reset_password": "Reset the password",
  "account.end_other_sessions": "Ended the other sessions",
  "api_keys.create": "Created an API key",
  "api_keys.revoke": "Revoked an API key",
  "users.create_admin": "Created the administrator",
};

const words = (name: string) => name.replaceAll("_", " ");
const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

// "libraries.update" reads "Libraries: update".
export function actionText(action: string): string {
  if (Object.hasOwn(ACTIONS, action)) return ACTIONS[action];
  const dot = action.indexOf(".");
  if (dot <= 0) return capital(words(action));
  return `${capital(words(action.slice(0, dot)))}: ${words(action.slice(dot + 1))}`;
}

const ACTORS: Record<string, string> = {
  cli: "A command on the server",
  setup: "The setup wizard",
  system: "Boardtape",
  anonymous: "Nobody signed in",
};

export function actorText(entry: AuditEntryInfo): string {
  if (entry.actor_kind === "user") {
    const user = entry.actor_username ?? (entry.actor_user_id === null ? "A deleted user" : `User ${entry.actor_user_id}`);
    if (entry.actor_api_key_id === null) return user;
    const key = entry.actor_api_key_name ?? `key ${entry.actor_api_key_id}`;
    return `${user}, with the API key ${key}`;
  }
  return Object.hasOwn(ACTORS, entry.actor_kind) ? ACTORS[entry.actor_kind] : capital(words(entry.actor_kind));
}

const TARGETS: Record<string, string> = {
  api_key: "API key",
  plugin_instance: "Plugin instance",
};

export function targetText(entry: AuditEntryInfo): string | null {
  if (entry.target_type === null) return null;
  const kind = Object.hasOwn(TARGETS, entry.target_type) ? TARGETS[entry.target_type] : capital(words(entry.target_type));
  return entry.target_id === null ? kind : `${kind} ${entry.target_id}`;
}

const REASONS: Record<string, string> = {
  unknown_user: "no such username",
  wrong_password: "wrong password",
  no_password: "the user has no password",
};

const DETAILS: Record<string, string> = {
  name: "Name",
  reason: "Why",
  sessions_ended: "Sessions ended",
};

function valueText(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || (Array.isArray(value) && value.length === 0)) return "none";
  if (typeof value === "object" && Object.keys(value).length === 0) return "none";
  if (Array.isArray(value) && value.every((v) => typeof v === "string" || typeof v === "number")) return value.join(", ");
  return JSON.stringify(value);
}

// Each detail as a name and a value. The server keeps no secret in them (SEC-7).
export function detailsOf(entry: AuditEntryInfo): [string, string][] {
  return Object.entries(entry.details).map(([name, value]) => {
    const label = Object.hasOwn(DETAILS, name) ? DETAILS[name] : capital(words(name));
    if (name === "reason" && typeof value === "string" && Object.hasOwn(REASONS, value)) return [label, REASONS[value]];
    return [label, valueText(value)];
  });
}
