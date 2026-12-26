// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The plugins' section's calls: the installed plugins, every instance, and a
// health check. The forms' own calls are in ../forms/calls.ts.

import type { PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";

// The API's largest page, and how many pages are read at most.
const PAGE_SIZE = 200;
const MAX_PAGES = 10;

export interface Installed {
  plugins: PluginInfo[];
  instances: PluginInstanceOut[];
}

export async function readInstalled(fetchFn: Fetch): Promise<Result<Installed>> {
  const [plugins, instances] = await Promise.all([
    attempt(() => clientFor(fetchFn).GET("/api/v1/plugins")),
    allInstances(fetchFn),
  ]);
  if (!plugins.ok) return plugins;
  if (!instances.ok) return instances;
  return { ok: true, data: { plugins: plugins.data.items, instances: instances.data } };
}

export async function allInstances(fetchFn: Fetch): Promise<Result<PluginInstanceOut[]>> {
  const found: PluginInstanceOut[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_PAGES; page++) {
    const result = await attempt(() =>
      clientFor(fetchFn).GET("/api/v1/plugins/instances", { params: { query: { limit: PAGE_SIZE, cursor } } }),
    );
    if (!result.ok) return result;
    found.push(...result.data.items);
    if (result.data.next_cursor === null) break;
    cursor = result.data.next_cursor;
  }
  return { ok: true, data: found };
}

// Runs an instance's health check now, which may take half a minute, and
// answers the instance with its result (CFG-5).
export function checkHealth(fetchFn: Fetch, id: number): Promise<Result<PluginInstanceOut>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/plugins/instances/{instance_id}/health", {
      params: { path: { instance_id: id } },
    }),
  );
}
