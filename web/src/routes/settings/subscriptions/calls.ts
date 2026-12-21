// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's calls to the subscription routes (work package 6.4),
// through the generated client with the page's fetch (clientFor), so that the
// tests answer them. A 401 or a 403 is `denied`: the session has ended, or, in
// Home Assistant, its sign-in has.

import type { ErrorResponse, SubscriptionOut } from "../../../api/schema";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../../session/http";

export type { SubscriptionOut };

export type Result<T> = { ok: true; data: T } | { ok: false; status: number; denied: boolean; error: ErrorResponse };

async function attempt<T>(call: () => Promise<{ data?: T; error?: unknown; response: Response }>): Promise<Result<T>> {
  try {
    const { data, error, response } = await call();
    if (response.ok && (data !== undefined || response.status === 204)) return { ok: true, data: data as T };
    const status = response.status;
    return { ok: false, status, denied: status === 401 || status === 403, error: errorOf(error) };
  } catch {
    return { ok: false, status: 0, denied: false, error: UNREACHABLE };
  }
}

// The API's largest page, and how many pages are read at most.
const PAGE_SIZE = 200;
const MAX_PAGES = 10;

// Every subscription, by id, page by page (SUB-5).
export async function allSubscriptions(fetchFn: Fetch): Promise<Result<SubscriptionOut[]>> {
  const found: SubscriptionOut[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_PAGES; page++) {
    const result = await attempt(() =>
      clientFor(fetchFn).GET("/api/v1/subscriptions", { params: { query: { limit: PAGE_SIZE, cursor } } }),
    );
    if (!result.ok) return result;
    found.push(...result.data.items);
    if (result.data.next_cursor === null) break;
    cursor = result.data.next_cursor;
  }
  return { ok: true, data: found };
}

export type Action = "pause" | "resume" | "run";

// Pause, resume or run a subscription now (SUB-4). Each answers the subscription.
export function act(fetchFn: Fetch, id: number, action: Action): Promise<Result<SubscriptionOut>> {
  const params = { params: { path: { subscription_id: id } } };
  const client = clientFor(fetchFn);
  if (action === "pause") return attempt(() => client.POST("/api/v1/subscriptions/{subscription_id}/pause", params));
  if (action === "resume") return attempt(() => client.POST("/api/v1/subscriptions/{subscription_id}/resume", params));
  return attempt(() => client.POST("/api/v1/subscriptions/{subscription_id}/run", params));
}

// Delete a subscription; its performances are kept (SUB-4).
export function deleteSubscription(fetchFn: Fetch, id: number): Promise<Result<undefined>> {
  return attempt(() =>
    clientFor(fetchFn).DELETE("/api/v1/subscriptions/{subscription_id}", { params: { path: { subscription_id: id } } }),
  );
}
