// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, expectTypeOf, test } from "vitest";

import { createApiClient, isErrorResponse, type ErrorResponse } from ".";
import type { components } from "./schema";

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";
const ORIGIN = "http://boardtape.test";

// Node's Request needs an absolute URL; a browser resolves the client's
// prefix-relative one against the page, as this does against ORIGIN.
class PageRequest extends Request {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(typeof input === "string" ? new URL(input, ORIGIN) : input, init);
  }
}

function recording(status: number, body: unknown) {
  const seen: Request[] = [];
  const fetch = async (request: Request) => {
    seen.push(request);
    return new Response(typeof body === "string" ? body : JSON.stringify(body), {
      status,
      headers: { "Content-Type": typeof body === "string" ? "text/html" : "application/json" },
    });
  };
  return { seen, fetch };
}

const NOT_FOUND: ErrorResponse = {
  code: "http.not_found",
  message: "Not found.",
  hint: null,
  retryable: false,
  fields: [],
};

test("the client puts every path under the page's prefix", async () => {
  for (const prefix of [INGRESS, ""]) {
    const { seen, fetch } = recording(200, { status: "ok", version: "0.0.0" });
    const client = createApiClient({ prefix, fetch, Request: PageRequest });
    const { data } = await client.GET("/api/v1/system/health");
    expect(data).toEqual({ status: "ok", version: "0.0.0" });
    expect(seen.map((r) => r.url)).toEqual([`${ORIGIN}${prefix}/api/v1/system/health`]);
  }
});

test("an error answer is the generated ErrorResponse", async () => {
  const { fetch } = recording(404, NOT_FOUND);
  const client = createApiClient({ prefix: INGRESS, fetch, Request: PageRequest });
  const { data, error, response } = await client.GET("/api/v1/system/health");
  expect(data).toBeUndefined();
  expect(response.status).toBe(404);
  expect(error).toEqual(NOT_FOUND);
  expect(isErrorResponse(error)).toBe(true);
  // From the ErrorResponse component, the default response of every operation.
  expectTypeOf(error).toEqualTypeOf<components["schemas"]["ErrorResponse"] | undefined>();
});

test("a body that is not an ErrorResponse is told apart", async () => {
  const { fetch } = recording(502, "<html>Bad gateway</html>");
  const client = createApiClient({ prefix: INGRESS, fetch, Request: PageRequest });
  const { error } = await client.GET("/api/v1/system/health");
  expect(error).toBe("<html>Bad gateway</html>");
  expect(isErrorResponse(error)).toBe(false);
  expect(isErrorResponse(null)).toBe(false);
  expect(isErrorResponse({ ...NOT_FOUND, hint: 1 })).toBe(false);
  expect(isErrorResponse({ ...NOT_FOUND, fields: undefined })).toBe(false);
});
