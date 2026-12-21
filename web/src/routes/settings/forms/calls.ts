// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Creating, changing and deleting a plugin instance, for every section's forms.

import type { PluginInfo, PluginInstanceCreate, PluginInstanceOut, PluginInstanceUpdate } from "../../../api/schema";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";

// A plugin that loaded, which alone can be configured: one that did not may
// have no kind.
export type LoadedPlugin = PluginInfo & { kind: string };

export function createInstance(fetchFn: Fetch, body: PluginInstanceCreate): Promise<Result<PluginInstanceOut>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/plugins/instances", { body }));
}

export function updateInstance(
  fetchFn: Fetch,
  id: number,
  body: PluginInstanceUpdate,
): Promise<Result<PluginInstanceOut>> {
  return attempt(() =>
    clientFor(fetchFn).PATCH("/api/v1/plugins/instances/{instance_id}", { params: { path: { instance_id: id } }, body }),
  );
}

// CFG-12. A refusal (409 plugin_instance.in_use) names what uses the instance.
export async function deleteInstance(fetchFn: Fetch, id: number): Promise<Result<undefined>> {
  const result = await attempt(() =>
    clientFor(fetchFn).DELETE("/api/v1/plugins/instances/{instance_id}", { params: { path: { instance_id: id } } }),
  );
  // A 204 has no body, which attempt() takes for no answer.
  return !result.ok && result.status === 204 ? { ok: true, data: undefined } : result;
}
