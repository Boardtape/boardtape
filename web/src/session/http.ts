// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the shell's pages share to call the routes that work packages 2.3
// (setup, #95) and 2.4 (sign-in, #96) are adding. Those routes are not in the
// generated client yet, so the calls go through call() below, with the page's
// fetch, to a URL that the caller builds with url(). Once they are, each call
// becomes one api().GET or api().POST, and this module goes.

import { createContext, useContext } from "react";

import { createApiClient, isErrorResponse, type ApiClient, type ErrorResponse } from "../api";

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

// The fetch the pages call with: the browser's, or the mock server's in tests
// and in `pnpm dev` with VITE_BOARDTAPE_MOCK=1 (see main.tsx).
export const FetchContext = createContext<Fetch>((input, init) => fetch(input, init));

export function useFetch(): Fetch {
  return useContext(FetchContext);
}

export interface Answer {
  status: number;
  body: unknown;
  // The body as the API's ErrorResponse when the answer is not ok: the server's
  // own, or one made here for an answer that has none (a proxy's 502 page, a
  // dropped connection), so a page always has a message to show.
  error: ErrorResponse | null;
}

export const UNREACHABLE: ErrorResponse = {
  code: "client.unreachable",
  message: "Boardtape did not answer.",
  hint: "Check that the server is running, then try again.",
  retryable: true,
  fields: [],
};

export async function call(
  fetchFn: Fetch,
  method: "GET" | "POST",
  target: string,
  body?: unknown,
): Promise<Answer> {
  let response: Response;
  try {
    response = await fetchFn(target, {
      method,
      headers:
        body === undefined
          ? { Accept: "application/json" }
          : { Accept: "application/json", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch {
    return { status: 0, body: null, error: UNREACHABLE };
  }
  const text = await response.text().catch(() => "");
  let parsed: unknown;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    parsed = text;
  }
  if (response.ok) return { status: response.status, body: parsed, error: null };
  return { status: response.status, body: parsed, error: isErrorResponse(parsed) ? parsed : UNREACHABLE };
}

// The message for a field from an ErrorResponse's `fields`, if it names it.
export function fieldError(error: ErrorResponse | null, field: string): string | undefined {
  return error?.fields.find((f) => f.field === field)?.message;
}

// A browser resolves the client's prefix-relative URLs against the page; Node,
// where the tests run, needs them absolute.
class PageRequest extends Request {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(typeof input === "string" ? new URL(input, document.baseURI) : input, init);
  }
}

// The generated client, calling through the page's fetch (useFetch), so the
// pages that use it can be tested against the mock server. For the routes that
// are in the schema; call() above is for those that are not yet.
export function clientFor(fetchFn: Fetch): ApiClient {
  return createApiClient({
    Request: PageRequest,
    fetch: async (request: Request) =>
      fetchFn(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body ? await request.text() : undefined,
        credentials: "same-origin",
      }),
  });
}

// The error of a call through the generated client: the server's
// ErrorResponse, or UNREACHABLE for an answer that is not one.
export function errorOf(error: unknown): ErrorResponse {
  return isErrorResponse(error) ? error : UNREACHABLE;
}
