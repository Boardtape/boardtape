// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the shell's pages share to call the API: the page's fetch, which the
// tests replace with test/mock-server.ts, and the generated client built on it.

import { createContext, useContext } from "react";

import { createApiClient, isErrorResponse, type ApiClient, type ErrorResponse } from "../api";

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

// The fetch the pages call with: the browser's, or the mock server's in tests.
export const FetchContext = createContext<Fetch>((input, init) => fetch(input, init));

export function useFetch(): Fetch {
  return useContext(FetchContext);
}

export const UNREACHABLE: ErrorResponse = {
  code: "client.unreachable",
  message: "Boardtape did not answer.",
  hint: "Check that the server is running, then try again.",
  retryable: true,
  fields: [],
};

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
// pages that use it can be tested against the mock server. Unlike api(), it
// has no middleware: a 401 here is the caller's to read, not "signed out".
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
