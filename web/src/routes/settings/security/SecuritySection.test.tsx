// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import type { ApiKeyInfo, AuditEntryInfo } from "../../../api/schema";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, field, queryText, render, servePage, settle, timesWithoutZone, type, unmount, violations } from "../../../test/dom";
import { actionText, actorText, detailsOf, targetText } from "./audit";
import { SecuritySection } from "./SecuritySection";

// The security section (AUTH-5, AUTH-7, AUTH-9), against a stand-in for the
// server that keeps what it is sent. All data is synthetic, the key too.

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

const SHOWN_ONCE = "synthetic-key-shown-once";
const CURRENT = "synthetic-password-0123";

let keys: ApiKeyInfo[];
let audit: AuditEntryInfo[];
let requests: { key: string; body: unknown }[];
let otherSessions: number;
// Inside Home Assistant: whether the user has a Boardtape password, and the own port.
let hasPassword: boolean;
let portSetting: number | null;
// What a call answers in place of its own answer.
let refusals: Record<string, () => Response>;

const json = (status: number, body: unknown) =>
  new Response(body === null ? null : JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const refusal = (status: number, code: string, message: string, fields: [string, string][] = []) =>
  json(status, {
    code,
    message,
    hint: "Synthetic hint.",
    retryable: false,
    fields: fields.map(([name, text]) => ({ location: "body", field: name, message: text, code })),
  });

const entry = (id: number, action: string, fields: Partial<AuditEntryInfo> = {}): AuditEntryInfo => ({
  id,
  occurred_at: `2026-12-${String(10 + (id % 10)).padStart(2, "0")}T10:00:00Z`,
  action,
  actor_kind: "user",
  actor_user_id: 1,
  actor_username: "synthetic-admin",
  actor_api_key_id: null,
  actor_api_key_name: null,
  target_type: "user",
  target_id: "1",
  library_id: null,
  details: {},
  ...fields,
});

const key = (id: number, name: string, fields: Partial<ApiKeyInfo> = {}): ApiKeyInfo => ({
  id,
  name,
  created_at: "2026-12-01T09:00:00Z",
  last_used_at: null,
  ...fields,
});

beforeAll(() => servePage(""));
beforeEach(() => {
  homeAssistant.inside = false;
  keys = [key(1, "Synthetic script", { last_used_at: "2026-12-02T09:00:00Z" })];
  audit = [entry(2, "account.sign_in"), entry(1, "users.create_admin", { actor_kind: "setup", actor_user_id: null, actor_username: null })];
  requests = [];
  otherSessions = 2;
  hasPassword = false;
  portSetting = null;
  refusals = {};
});
afterEach(() => {
  unmount();
  vi.unstubAllGlobals();
});

const fetchFn: Fetch = async (input, init) => {
  const url = new URL(input, "http://mock.test");
  const name = `${init?.method ?? "GET"} ${url.pathname}`;
  const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
  requests.push({ key: name, body });
  if (refusals[name]) return refusals[name]();
  const via = homeAssistant.inside ? "home_assistant" : "session";
  if (name === "GET /api/v1/auth/session") {
    const username = homeAssistant.inside && !hasPassword ? null : "synthetic-admin";
    return json(200, { user_id: 1, username, display_name: null, via, has_password: !homeAssistant.inside || hasPassword });
  }
  if (name === "GET /api/v1/settings") {
    const setting = {
      name: "home_assistant.port",
      environment_variable: "BOARDTAPE__HOME_ASSISTANT__PORT",
      value: portSetting,
      secret: false,
      is_set: portSetting !== null,
      origin: portSetting === null ? "default" : "environment",
      origin_name: portSetting === null ? null : "BOARDTAPE__HOME_ASSISTANT__PORT",
    };
    return json(200, { items: [setting] });
  }
  if (name === "POST /api/v1/auth/first-password") {
    if (body?.username === "taken-name") {
      return refusal(422, "auth.username_taken", "Another user has this username.", [
        ["username", "Another user has this username."],
      ]);
    }
    hasPassword = true;
    return json(204, null);
  }
  if (name === "POST /api/v1/auth/reset-password") {
    audit = [entry(200 + audit.length, "account.reset_password", { details: { sessions_ended: 1 } }), ...audit];
    return json(204, null);
  }
  if (name === "GET /api/v1/auth/keys") return json(200, { items: keys, next_cursor: null });
  if (name === "POST /api/v1/auth/keys") {
    const made = key(10 + keys.length, String(body?.name), { created_at: "2026-12-21T09:00:00Z" });
    keys = [made, ...keys];
    audit = [entry(100 + audit.length, "api_keys.create", { target_type: "api_key", target_id: String(made.id), details: { name: made.name } }), ...audit];
    return json(201, { ...made, key: SHOWN_ONCE });
  }
  if (name.startsWith("DELETE /api/v1/auth/keys/")) {
    const id = Number(name.split("/").at(-1));
    keys = keys.filter((k) => k.id !== id);
    return json(204, null);
  }
  if (name === "GET /api/v1/audit-log") {
    // Two entries a page, so that paging is seen.
    const start = Number(url.searchParams.get("cursor") ?? 0);
    const next = start + 2 < audit.length ? String(start + 2) : null;
    return json(200, { items: audit.slice(start, start + 2), next_cursor: next });
  }
  if (name === "POST /api/v1/auth/password") {
    if (body?.current_password !== CURRENT) {
      return refusal(422, "auth.current_password_incorrect", "The current password is not correct.", [
        ["current_password", "The current password is not correct."],
      ]);
    }
    return json(204, null);
  }
  if (name === "POST /api/v1/auth/end-other-sessions") {
    const ended = otherSessions;
    otherSessions = 0;
    return json(200, { ended });
  }
  if (name === "POST /api/v1/auth/sign-out") return json(204, null);
  return json(404, { code: "not_found", message: "Not found.", hint: null, retryable: false, fields: [] });
};

async function open() {
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <h1>Settings</h1>
            <h2>Security</h2>
            <SecuritySection />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
  await settle();
}

const page = () => document.querySelector("main")!.textContent!;
const headings = () => [...document.querySelectorAll("main h3")].map((h) => h.textContent);
const asked = (prefix: string) => requests.filter((r) => r.key.startsWith(prefix));
const button = (text: string) => byText<HTMLButtonElement>("button", text);
const said = () => [...document.querySelectorAll('[role="status"]')].map((s) => s.textContent?.trim()).filter(Boolean);

function dialog(): HTMLDialogElement | undefined {
  return [...document.querySelectorAll<HTMLDialogElement>("dialog.confirm-dialog")].find((d) => d.open);
}

test("outside Home Assistant it shows the password, the sessions, the API keys and the audit log", async () => {
  await open();
  expect(headings()).toEqual(["Password", "Sessions", "API keys", "Audit log"]);
  expect(field("Current password").type).toBe("password");
  expect(field("New password").getAttribute("autocomplete")).toBe("new-password");
  expect(page()).toContain("At least 12 characters");
  expect(page()).toContain("Synthetic script");
  expect(page()).toContain("Signed in");
  expect(await violations()).toEqual([]);
});

test("inside Home Assistant it shows the own port, the API keys and the audit log, and no sessions", async () => {
  homeAssistant.inside = true;
  await open();
  expect(headings()).toEqual(["Boardtape\u2019s own port", "API keys", "Audit log"]);
  expect(page()).toContain("Home Assistant signs you in here");
  expect(page()).toContain("It is off.");
  expect(page()).toContain("/boardtape/");
  expect(queryText("button", "Change password")).toBeUndefined();
  expect(queryText("button", "Sign out every other browser")).toBeUndefined();
  expect(queryText("button", "Sign out of this browser")).toBeUndefined();
  expect(page()).toContain("Synthetic script");
  expect(button("Create key")).toBeDefined();
  // Nothing was asked of the routes that answer 409 through Home Assistant.
  expect(asked("POST /api/v1/auth")).toEqual([]);
  expect(await violations()).toEqual([]);
});

test("inside Home Assistant it says which port is on, and how to reach it", async () => {
  homeAssistant.inside = true;
  portSetting = 8124;
  await open();
  expect(page()).toContain("It is on, at the app\u2019s port 8124.");
  // The names it answers to are set in the app, under the option's own name (#544).
  expect(page()).toContain("a name listed under Host names for the own port");
  expect(page()).toContain("on the Boardtape app\u2019s Configuration tab in Home Assistant");
  expect(page()).not.toContain("server.allowed_hosts");
});

test("inside Home Assistant a first username and password need no current password", async () => {
  homeAssistant.inside = true;
  await open();
  expect(page()).toContain("You have no Boardtape password yet.");
  expect(queryText("label", "Current password")).toBeUndefined();
  await click(button("Set username and password"));
  expect(field("Username").getAttribute("aria-invalid")).toBe("true");
  expect(asked("POST /api/v1/auth/first-password")).toEqual([]);

  await type(field("Username"), "  synthetic-port  ");
  await type(field("Password"), "synthetic-new-password");
  await type(field("Confirm the password"), "synthetic-new-password");
  await click(button("Set username and password"));
  expect(asked("POST /api/v1/auth/first-password").map((r) => r.body)).toEqual([
    { username: "synthetic-port", new_password: "synthetic-new-password" },
  ]);
  expect(said()).toContain("Your username and password are set. Sign in with them on Boardtape's own port.");
  // Set: the change form, which needs the current one, takes its place.
  expect(page()).toContain("You sign in there as synthetic-admin.");
  expect(field("Current password").type).toBe("password");
  expect(queryText("button", "Set username and password")).toBeUndefined();
  expect(await violations()).toEqual([]);
});

test("inside Home Assistant a username another user has is refused on its field", async () => {
  homeAssistant.inside = true;
  await open();
  await type(field("Username"), "taken-name");
  await type(field("Password"), "synthetic-new-password");
  await type(field("Confirm the password"), "synthetic-new-password");
  await click(button("Set username and password"));
  expect(field("Username").getAttribute("aria-invalid")).toBe("true");
  expect(page()).toContain("Another user has this username.");
  expect(document.activeElement).toBe(field("Username"));
});

test("inside Home Assistant a password is changed with the current one, signing out the own port", async () => {
  homeAssistant.inside = true;
  hasPassword = true;
  await open();
  expect(headings()).toEqual(["Boardtape\u2019s own port", "API keys", "Audit log"]);
  expect(page()).toContain("signs out every browser signed in as you on Boardtape's own port");
  await type(field("Current password"), CURRENT);
  await type(field("New password"), "synthetic-new-password");
  await type(field("Confirm the new password"), "synthetic-new-password");
  await click(button("Change password"));
  expect(asked("POST /api/v1/auth/password").map((r) => r.body)).toEqual([
    { current_password: CURRENT, new_password: "synthetic-new-password" },
  ]);
  expect(said()).toContain(
    "Your password is changed. Every browser signed in as you on Boardtape's own port is signed out.",
  );
});

const RESET = "POST /api/v1/auth/reset-password";
const resetForm = () => document.querySelector<HTMLFormElement>('form[aria-label="Reset the password without the current one"]');
const resetField = (name: string) => resetForm()!.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;

test("inside Home Assistant a lost password is reset without the current one, and the form says what that does", async () => {
  homeAssistant.inside = true;
  hasPassword = true;
  await open();
  // Said before the form is opened, let alone sent.
  expect(page()).toContain("Resetting it signs out every browser signed in as you on Boardtape\u2019s own port.");
  expect(page()).toContain("Your API keys keep working");
  expect(resetForm()).toBeNull();
  await click(button("Reset a lost password"));
  expect(document.activeElement).toBe(resetField("new-password"));
  expect(resetForm()!.querySelector('[autocomplete="current-password"]')).toBeNull();
  // The change form stays beside it.
  expect(button("Change password")).toBeDefined();
  expect(await violations()).toEqual([]);

  await type(resetField("new-password"), "synthetic-new-password");
  await type(resetField("confirm-password"), "synthetic-new-password");
  await click(button("Reset password"));
  expect(asked(RESET).map((r) => r.body)).toEqual([{ new_password: "synthetic-new-password" }]);
  expect(said()).toContain(
    "Your password is reset. Every browser signed in as you on Boardtape's own port is signed out. Your API keys still work.",
  );
  expect(resetForm()).toBeNull();
  expect(document.activeElement).toBe(button("Reset a lost password"));
  expect(page()).toContain("Reset the password"); // the audit log, read again
});

test("the reset form checks the rule first, and puts the server's refusal beside its field", async () => {
  homeAssistant.inside = true;
  hasPassword = true;
  await open();
  await click(button("Reset a lost password"));
  await type(resetField("new-password"), "short");
  await click(button("Reset password"));
  expect(resetForm()!.textContent).toContain("Use at least 12 characters.");
  expect(document.activeElement).toBe(resetField("new-password"));
  await type(resetField("new-password"), "synthetic-new-password");
  await type(resetField("confirm-password"), "synthetic-other-password");
  await click(button("Reset password"));
  expect(resetForm()!.textContent).toContain("The two new passwords are not the same.");
  expect(document.activeElement).toBe(resetField("confirm-password"));
  expect(asked(RESET)).toEqual([]);

  await type(resetField("confirm-password"), "synthetic-new-password");
  refusals[RESET] = () => refusal(422, "auth.password_too_long", "Synthetic rule.", [["new_password", "Synthetic rule."]]);
  await click(button("Reset password"));
  expect(resetField("new-password").getAttribute("aria-invalid")).toBe("true");
  expect(resetForm()!.textContent).toContain("Synthetic rule.");
  refusals[RESET] = () => refusal(409, "auth.no_password", "You have no Boardtape password to change.");
  await click(button("Reset password"));
  expect(resetForm()!.querySelector('[role="alert"]')!.textContent).toContain("You have no Boardtape password to change.");
});

test("cancelling the reset puts its form away and returns the focus", async () => {
  homeAssistant.inside = true;
  hasPassword = true;
  await open();
  await click(button("Reset a lost password"));
  await type(resetField("new-password"), "synthetic-new-password");
  await click(button("Cancel"));
  expect(resetForm()).toBeNull();
  expect(document.activeElement).toBe(button("Reset a lost password"));
  await click(button("Reset a lost password"));
  expect(resetField("new-password").value).toBe("");
  expect(asked(RESET)).toEqual([]);
});

test("a reset is offered only inside Home Assistant, to a user with a password", async () => {
  await open();
  expect(queryText("button", "Reset a lost password")).toBeUndefined();
  unmount();
  homeAssistant.inside = true;
  await open();
  expect(page()).toContain("You have no Boardtape password yet.");
  expect(queryText("button", "Reset a lost password")).toBeUndefined();
});

test("a new key is shown once, and once put away it is nowhere on the page", async () => {
  await open();
  await click(button("Create key"));
  expect(field("Name of a new key").getAttribute("aria-invalid")).toBe("true");
  expect(asked("POST /api/v1/auth/keys")).toEqual([]);

  await type(field("Name of a new key"), "  Synthetic backup  ");
  await click(button("Create key"));
  expect(asked("POST /api/v1/auth/keys").map((r) => r.body)).toEqual([{ name: "Synthetic backup" }]);
  expect(document.activeElement?.textContent).toBe("Copy the new key Synthetic backup now");
  expect(page()).toContain("This is the only time it is shown.");
  const shown = document.querySelector<HTMLTextAreaElement>(".security-key")!;
  expect(shown.value).toBe(SHOWN_ONCE);
  expect(field("Name of a new key").value).toBe("");

  // Only the panel holds it: the list's row has the name and not the key.
  const rows = [...document.querySelectorAll("tbody tr")].map((r) => r.textContent ?? "");
  expect(rows.find((r) => r.includes("Synthetic backup"))).not.toContain(SHOWN_ONCE);
  // And the audit log, read again, says it was made.
  expect(page()).toContain("Created an API key");

  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
  await click(button("Copy key"));
  expect(writeText).toHaveBeenCalledWith(SHOWN_ONCE);
  expect(said()).toContain("Copied.");

  await click(button("I have copied it"));
  expect(document.body.innerHTML).not.toContain(SHOWN_ONCE);
  expect(page()).toContain("Synthetic backup");

  // Opened again, the section never has it: the server cannot give it.
  await open();
  expect(document.body.innerHTML).not.toContain(SHOWN_ONCE);
  expect(await violations()).toEqual([]);
});

test("revoking a key asks first, then takes it out of the list", async () => {
  await open();
  await click(button("Revoke Synthetic script"));
  expect(dialog()?.querySelector("h2")?.textContent).toBe("Revoke Synthetic script?");
  expect(document.activeElement?.textContent).toBe("Cancel");
  await click(byText("button", "Cancel"));
  expect(asked("DELETE")).toEqual([]);

  await click(button("Revoke Synthetic script"));
  await click([...dialog()!.querySelectorAll("button")].find((b) => b.textContent === "Revoke key")!);
  expect(asked("DELETE").map((r) => r.key)).toEqual(["DELETE /api/v1/auth/keys/1"]);
  expect(dialog()).toBeUndefined();
  expect(page()).toContain("No API keys.");
  expect(said()).toContain("Revoked Synthetic script.");
});

test("the password form checks the rule first, and puts the server's refusal beside its field", async () => {
  await open();
  await type(field("Current password"), "wrong-synthetic-password");
  await type(field("New password"), "short");
  await click(button("Change password"));
  expect(asked("POST /api/v1/auth/password")).toEqual([]);
  expect(document.activeElement).toBe(field("New password"));

  await type(field("New password"), "synthetic-new-password-4567");
  await type(field("Confirm the new password"), "synthetic-new-password-0000");
  await click(button("Change password"));
  expect(document.activeElement).toBe(field("Confirm the new password"));
  expect(asked("POST /api/v1/auth/password")).toEqual([]);

  await type(field("Confirm the new password"), "synthetic-new-password-4567");
  await click(button("Change password"));
  const current = field("Current password");
  expect(document.activeElement).toBe(current);
  expect(current.getAttribute("aria-invalid")).toBe("true");
  expect(page()).toContain("The current password is not correct.");
  expect(await violations()).toEqual([]);

  await type(current, CURRENT);
  await click(button("Change password"));
  expect(asked("POST /api/v1/auth/password").at(-1)?.body).toEqual({
    current_password: CURRENT,
    new_password: "synthetic-new-password-4567",
  });
  expect(field("New password").value).toBe("");
  expect(said().join(" ")).toContain("Your password is changed.");
});

test("a refusal that names no field, such as the sign-in throttle, is shown above the form", async () => {
  refusals["POST /api/v1/auth/password"] = () =>
    refusal(429, "auth.too_many_attempts", "Too many attempts. Try again later.");
  await open();
  await type(field("Current password"), CURRENT);
  await type(field("New password"), "synthetic-new-password-4567");
  await type(field("Confirm the new password"), "synthetic-new-password-4567");
  await click(button("Change password"));
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Too many attempts.");
});

test("signing out every other browser says how many were signed out", async () => {
  await open();
  await click(button("Sign out every other browser"));
  expect(said()).toContain("Signed out 2 other browsers.");
  await click(button("Sign out every other browser"));
  expect(said()).toContain("No other browser was signed in.");
});

test("signing out of this browser ends the session", async () => {
  await open();
  await click(button("Sign out of this browser"));
  expect(asked("POST /api/v1/auth/sign-out")).toHaveLength(1);
});

test("the audit log is newest first, and pages", async () => {
  audit = [
    entry(5, "account.sign_in_failed", { actor_kind: "anonymous", actor_user_id: null, actor_username: null, details: { reason: "wrong_password" } }),
    entry(4, "libraries.update", { target_type: "library", target_id: "3", library_id: 3 }),
    entry(3, "api_keys.revoke", { actor_api_key_id: 9, actor_api_key_name: "Synthetic script", target_type: "api_key", target_id: "9" }),
  ];
  await open();
  const rowsText = () => [...document.querySelectorAll("tbody")].at(-1)!.textContent!;
  expect(rowsText()).toContain("Sign-in refused");
  expect(rowsText()).toContain("Why: wrong password");
  expect(rowsText()).toContain("Libraries: update");
  expect(rowsText()).not.toContain("Revoked an API key");

  await click(button("Show older entries"));
  expect(rowsText()).toContain("Revoked an API key");
  expect(queryText("button", "Show older entries")).toBeUndefined();
  // UI-7: each time names its zone.
  expect(timesWithoutZone(3)).toEqual([]);
  expect(await violations()).toEqual([]);
});

test("the audit log names what this version does not know from the server's own words", () => {
  const unknown = entry(1, "widgets.polish", {
    actor_kind: "robot",
    target_type: "widget_box",
    target_id: "7",
    details: { colour: "synthetic", count: 2, fields: [], names: ["a", "b"], nested: { a: 1 } },
  });
  expect(actionText(unknown.action)).toBe("Widgets: polish");
  expect(actorText(unknown)).toBe("Robot");
  expect(targetText(unknown)).toBe("Widget box 7");
  expect(detailsOf(unknown)).toEqual([
    ["Colour", "synthetic"],
    ["Count", "2"],
    ["Fields", "none"],
    ["Names", "a, b"],
    ["Nested", '{"a":1}'],
  ]);
  expect(actorText(entry(2, "x", { actor_api_key_id: 4, actor_api_key_name: "Synthetic" }))).toBe(
    "synthetic-admin, with the API key Synthetic",
  );
  expect(targetText(entry(3, "x", { target_type: null, target_id: null }))).toBeNull();
});
