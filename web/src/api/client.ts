// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI's API client: openapi-fetch, typed by the types that
// `pnpm generate:api` writes to ./schema.d.ts from the server's OpenAPI schema.
// Its base is the page's path prefix (ADR-0023 decision 8), the same one url()
// puts in front of every other URL: a call such as
// api().GET("/api/v1/system/health") goes to <prefix>/api/v1/system/health. The
// methods accept only paths in the schema, so a call cannot leave the prefix.

import createClient, { type Client, type ClientOptions } from "openapi-fetch";

import { prefix } from "../lib/prefix";
import type { ErrorResponse, paths } from "./schema";

export type ApiClient = Client<paths>;

export interface ApiClientOptions extends Omit<ClientOptions, "baseUrl"> {
  // The path prefix; the page's own (from <meta name="boardtape-prefix">) when
  // left out. Never an origin: the UI talks only to the server that served it.
  prefix?: string;
}

export function createApiClient(options: ApiClientOptions = {}): ApiClient {
  const { prefix: base = prefix(), ...rest } = options;
  return createClient<paths>({ ...rest, baseUrl: base });
}

let shared: ApiClient | undefined;

// The page's client, created on first use.
export function api(): ApiClient {
  shared ??= createApiClient();
  return shared;
}

// Whether an error body is the API's ErrorResponse. The client types `error`
// from the schema, where every operation's default response is an
// ErrorResponse, but a body that is not one can still arrive: a proxy's own
// 502 page, say, which openapi-fetch hands over as text.
export function isErrorResponse(body: unknown): body is ErrorResponse {
  if (typeof body !== "object" || body === null) {
    return false;
  }
  const b = body as Record<string, unknown>;
  return (
    typeof b.code === "string" &&
    typeof b.message === "string" &&
    (b.hint === null || typeof b.hint === "string") &&
    typeof b.retryable === "boolean" &&
    Array.isArray(b.fields)
  );
}
