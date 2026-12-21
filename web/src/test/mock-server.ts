// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// An in-memory stand-in, as a fetch, for the setup routes of work package 2.3
// (#121), the session, sign-in and sign-out routes of 2.4 (#128), what the
// setup wizard's first-library step calls of the plugin instance routes (4.2)
// and the library routes (4.3), answered as the real ones are, and the
// Archive's list of performances (4.8) and the Settings screen's list of
// subscriptions (6.4), which are empty here. For the tests only; it is never
// part of a build. The browser end-to-end tests in e2e/ run the same flows
// against a real server.

import type { ErrorResponse } from "../api";
import { CONTAINER_LIBRARY_FOLDER, startsAtRoot } from "../lib/server-paths";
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
  // The names of the libraries that exist at the start.
  libraries?: string[];
  // The folders the local storage driver finds on the "server": free, or
  // holding another library's marker. Any other path does not exist.
  folders?: Record<string, "free" | "other-library">;
}

export interface MockInstance {
  id: number;
  kind: string;
  plugin: string;
  name: string;
  config: Record<string, unknown>;
}

export interface MockLibrary {
  id: number;
  name: string;
  storage_instance_id: number;
}

export interface MockServer {
  fetch: Fetch;
  // The requests it has answered, as "METHOD path" with the path below the
  // prefix and no leading slash ("GET api/v1/auth/session").
  requests: string[];
  state: Required<Omit<MockOptions, "prefix" | "libraries">> & {
    libraries: MockLibrary[];
    instances: MockInstance[];
  };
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
    folders: options.folders ?? { [CONTAINER_LIBRARY_FOLDER]: "free" },
    libraries: (options.libraries ?? []).map((name, i) => ({ id: i + 1, name, storage_instance_id: 100 + i })),
    instances: [],
  };
  const requests: string[] = [];
  const signedIn = () => Boolean(state.signedIn || state.homeAssistantUser);
  const unauthenticated = () => error(401, "auth.unauthenticated", "Sign in to continue.");
  const instanceOut = (i: MockInstance) => ({
    ...i,
    enabled: true,
    secrets: [],
    state: "ready",
    message: null,
    hint: null,
    problems: [],
    health: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  });
  const libraryOut = (l: MockLibrary) => {
    const storage = state.instances.find((i) => i.id === l.storage_instance_id);
    return {
      id: l.id,
      name: l.name,
      storage: { id: l.storage_instance_id, plugin: storage?.plugin ?? "local", name: storage?.name ?? l.name },
      path_layout: "{performer}/{date} {title}/{performer} - {title}.m4a",
      genre: "DJ Set",
      player_instance_ids: [],
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };
  };
  // The local driver's config check: an absolute path.
  const rootRefused = (config: Record<string, unknown>): Response | null => {
    if (typeof config.root === "string" && startsAtRoot(config.root)) return null;
    return error(422, "plugin_instance.config_invalid", "The settings are not valid.", {
      fields: [{ location: "body", field: "config.root", message: "must be an absolute path", code: "value_error" }],
    });
  };
  const patchInstance = (id: number, body: Record<string, unknown>): Response => {
    if (!signedIn()) return unauthenticated();
    const instance = state.instances.find((i) => i.id === id);
    if (!instance) return error(404, "http.not_found", `There is no plugin instance ${id}.`);
    const config = (body.config as Record<string, unknown> | undefined) ?? instance.config;
    const refused = rootRefused(config);
    if (refused) return refused;
    if (typeof body.name === "string") instance.name = body.name;
    instance.config = config;
    return json(200, instanceOut(instance));
  };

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
    "GET api/v1/performances": () => json(200, { items: [], next_cursor: null }),
    "GET api/v1/subscriptions": () => json(200, { items: [], next_cursor: null }),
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
    "GET api/v1/libraries": () => {
      if (!signedIn()) return unauthenticated();
      return json(200, { items: state.libraries.map(libraryOut), next_cursor: null });
    },
    "GET api/v1/settings": () => {
      if (!signedIn()) return unauthenticated();
      return json(200, { items: [] });
    },
    "GET api/v1/plugins": () => {
      if (!signedIn()) return unauthenticated();
      return json(200, { items: [] });
    },
    "GET api/v1/plugins/instances": () => {
      if (!signedIn()) return unauthenticated();
      return json(200, { items: state.instances.map(instanceOut), next_cursor: null });
    },
    "POST api/v1/plugins/instances": (body) => {
      if (!signedIn()) return unauthenticated();
      const config = (body.config as Record<string, unknown> | undefined) ?? {};
      const refused = rootRefused(config);
      if (refused) return refused;
      if (state.instances.some((i) => i.kind === body.kind && i.name === body.name)) {
        return error(409, "plugin_instance.name_taken", `There is already a ${String(body.kind)} instance named ${JSON.stringify(body.name)}.`, {
          hint: "Choose another name.",
        });
      }
      const instance: MockInstance = {
        id: state.instances.length + 1,
        kind: String(body.kind),
        plugin: String(body.plugin),
        name: String(body.name),
        config,
      };
      state.instances.push(instance);
      return json(201, instanceOut(instance));
    },
    "POST api/v1/libraries": (body) => {
      if (!signedIn()) return unauthenticated();
      const storage = state.instances.find((i) => i.id === body.storage_instance_id);
      if (!storage) return error(422, "library.storage_unknown", "There is no storage instance.");
      if (state.libraries.some((l) => l.name === body.name)) {
        return error(409, "library.name_taken", `There is already a library named ${JSON.stringify(body.name)}.`);
      }
      // The local driver writes its marker first (LIB-3).
      const root = String(storage.config.root);
      const folder = state.folders[root];
      if (folder === undefined) {
        return error(409, "storage.not_a_library", `The storage instance cannot hold the library: the library folder ${root} does not exist`, {
          hint: "Create the folder, or mount the volume, first. Boardtape never creates it.",
        });
      }
      if (folder === "other-library") {
        return error(409, "storage.other_library", `The storage instance cannot hold the library: ${root} already holds another Boardtape library`, {
          hint: "Choose another folder. If that library is no longer used, remove its .boardtape-library file first.",
        });
      }
      const library: MockLibrary = { id: state.libraries.length + 1, name: String(body.name), storage_instance_id: storage.id };
      state.libraries.push(library);
      return json(201, libraryOut(library));
    },
  };

  const fetchFn: Fetch = async (input, init) => {
    const method = (init?.method ?? "GET").toUpperCase();
    const pathname = new URL(input, "http://mock.test").pathname;
    const below = pathname.startsWith(base) ? pathname.slice(base.length) : pathname;
    const key = `${method} ${below.replace(/^\/+/, "")}`;
    requests.push(key);
    const body = typeof init?.body === "string" && init.body ? (JSON.parse(init.body) as Record<string, unknown>) : {};
    const instance = /^PATCH api\/v1\/plugins\/instances\/([1-9][0-9]*)$/.exec(key);
    if (instance && pathname.startsWith(base)) return patchInstance(Number(instance[1]), body);
    const route = routes[key];
    if (!route || !pathname.startsWith(base)) return error(404, "http.not_found", "Not found.");
    return route(body);
  };

  return { fetch: fetchFn, requests, state };
}
