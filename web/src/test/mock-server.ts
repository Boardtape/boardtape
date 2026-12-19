// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// An in-memory stand-in, as a fetch, for the setup routes of work package 2.3
// (#121) and the session, sign-in and sign-out routes of 2.4 (#128), answered
// as the real ones are, and for the lists the Archive opens with (4.3, 4.8),
// which are empty here. For the tests only; it is never part of a build. The
// browser end-to-end tests in e2e/ run the same flows against a real server.

import type { ErrorResponse } from "../api";
import type { Fetch } from "../session/http";

export interface MockOptions {
  // The path prefix the page is served under.
  prefix?: string;
  // Whether an administrator exists already.
  administrator?: { username: string; password: string } | null;
  // The one-time setup token (SETUP-2). Synthetic.
  setupToken?: string;
  // Who is signed in at the start.
  signedIn?: string | null;
  // Every request arrives through Home Assistant's Ingress, signed in as this
  // Home Assistant user (ADR-0023 decision 13): no setup, no sign-in.
  homeAssistantUser?: string | null;
}

export interface MockServer {
  fetch: Fetch;
  // The requests it has answered, as "METHOD path" with the path below the
  // prefix and no leading slash ("GET api/v1/auth/session").
  requests: string[];
  state: Required<Omit<MockOptions, "prefix">>;
}

const MIN_PASSWORD = 12;

function error(status: number, code: string, message: string, extra: Partial<ErrorResponse> = {}): Response {
  const body: ErrorResponse = { code, message, hint: null, retryable: false, fields: [], ...extra };
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export function mockServer(options: MockOptions = {}): MockServer {
  const base = options.prefix ?? "";
  const state: MockServer["state"] = {
    administrator: options.administrator ?? null,
    setupToken: options.setupToken ?? "synthetic-setup-token",
    signedIn: options.signedIn ?? null,
    homeAssistantUser: options.homeAssistantUser ?? null,
  };
  const requests: string[] = [];

  const routes: Record<string, (body: Record<string, unknown>) => Response> = {
    "GET api/v1/auth/session": () => {
      if (state.homeAssistantUser) {
        return json(200, { user_id: 1, username: null, display_name: state.homeAssistantUser, via: "home_assistant" });
      }
      if (!state.administrator) {
        return error(503, "setup.required", "Boardtape is not set up yet.", {
          hint: "Open the setup page and enter the setup token from the server's log.",
        });
      }
      if (!state.signedIn) return error(401, "auth.unauthenticated", "Sign in to continue.");
      return json(200, { user_id: 1, username: state.signedIn, display_name: null, via: "session" });
    },
    "POST api/v1/auth/sign-in": (body) => {
      const admin = state.administrator;
      if (admin && body.username === admin.username && body.password === admin.password) {
        state.signedIn = admin.username;
        return new Response(null, { status: 204 });
      }
      return error(401, "auth.sign_in_refused", "The username or password is not right.");
    },
    "POST api/v1/auth/sign-out": () => {
      state.signedIn = null;
      return new Response(null, { status: 204 });
    },
    "GET api/v1/libraries": () => json(200, { items: [], next_cursor: null }),
    "GET api/v1/performances": () => json(200, { items: [], next_cursor: null }),
    "POST api/v1/setup": (body) => {
      if (state.administrator || state.homeAssistantUser) return error(404, "http.not_found", "Not found.");
      if (body.token !== state.setupToken) {
        return error(403, "setup.token_refused", "That setup token is not valid.", {
          hint: "Copy the token from the server's log, where it was printed at startup.",
        });
      }
      const fields: ErrorResponse["fields"] = [];
      if (typeof body.username !== "string" || body.username.trim() === "") {
        fields.push({ location: "body", field: "username", message: "Enter a username.", code: "missing" });
      }
      if (typeof body.password !== "string" || body.password.length < MIN_PASSWORD) {
        fields.push({
          location: "body",
          field: "password",
          message: `Use at least ${MIN_PASSWORD} characters.`,
          code: "auth.password_too_short",
        });
      }
      if (fields.length) return error(422, "request.invalid", "Check the fields marked below.", { fields });
      state.administrator = { username: String(body.username), password: String(body.password) };
      // Setup signs the new administrator in (#121).
      state.signedIn = state.administrator.username;
      return json(201, { id: 1, username: state.administrator.username, role: "admin" });
    },
  };

  const fetchFn: Fetch = async (input, init) => {
    const method = (init?.method ?? "GET").toUpperCase();
    const pathname = new URL(input, "http://mock.test").pathname;
    const below = pathname.startsWith(base) ? pathname.slice(base.length) : pathname;
    const key = `${method} ${below.replace(/^\/+/, "")}`;
    requests.push(key);
    const route = routes[key];
    if (!route || !pathname.startsWith(base)) return error(404, "http.not_found", "Not found.");
    const body = typeof init?.body === "string" && init.body ? (JSON.parse(init.body) as Record<string, unknown>) : {};
    return route(body);
  };

  return { fetch: fetchFn, requests, state };
}
