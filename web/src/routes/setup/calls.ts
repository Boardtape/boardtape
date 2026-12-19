// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The setup wizard's calls. The first step is POST /api/v1/setup (work package
// 2.3, #121): it creates the administrator and signs them in, with a session
// cookie, and closes the setup routes for good (SETUP-5). So the second step,
// the first library (work package 4.9), calls with that session the routes
// every client uses: POST /api/v1/plugins/instances for a local storage
// instance, then POST /api/v1/libraries on it, which writes the driver's
// library marker (LIB-1, LIB-3). There is no second way to make a library.

import type { components, ErrorResponse } from "../../api";
import type { LibraryOut, PluginInstanceOut } from "../../api/schema";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";

// null when the administrator was created; otherwise why not: a missing, wrong
// or used token (403 setup.token_refused, the same answer for all three,
// SETUP-4), a host the wizard is not served to (403 setup.host_not_allowed,
// whose hint says what to do, SETUP-3), or a field the server refuses (422,
// naming it in `fields`).
export type CreateAdmin = components["schemas"]["CreateAdmin"];
type LibraryCreate = components["schemas"]["LibraryCreate"];

export async function createAdministrator(fetchFn: Fetch, form: CreateAdmin): Promise<ErrorResponse | null> {
  try {
    const { error, response } = await clientFor(fetchFn).POST("/api/v1/setup", { body: form });
    return response.ok ? null : errorOf(error);
  } catch {
    return UNREACHABLE;
  }
}

// Whether any library exists: the first-library step is for an instance with
// none (LIB-4 allows more, made elsewhere).
export async function anyLibrary(fetchFn: Fetch): Promise<{ ok: true; any: boolean } | { ok: false; error: ErrorResponse }> {
  try {
    const { data, error } = await clientFor(fetchFn).GET("/api/v1/libraries", { params: { query: { limit: 1 } } });
    return data ? { ok: true, any: data.items.length > 0 } : { ok: false, error: errorOf(error) };
  } catch {
    return { ok: false, error: UNREACHABLE };
  }
}

export interface FirstLibrary {
  name: string;
  // The folder, as the server sees it (LIB-3).
  root: string;
}

// The plugin that holds a folder on the server's filesystem (work package 4.1).
export const LOCAL_STORAGE = { kind: "storage", plugin: "local" } as const;

export type FirstLibraryResult =
  | { ok: true; library: LibraryOut }
  // `instanceId`: the storage instance made or reused on the way, which a
  // retry points at the new folder instead of making another.
  | { ok: false; error: ErrorResponse; instanceId: number | null };

// The library's storage instance, named as the library: the one from an
// earlier try (by id, or after a reload by its name), pointed at `root`, or a
// new one. Reusing one is safe here: no library uses it, since none exists.
async function storageFor(
  fetchFn: Fetch,
  form: FirstLibrary,
  instanceId: number | null,
): Promise<{ ok: true; instance: PluginInstanceOut } | { ok: false; error: ErrorResponse; instanceId: number | null }> {
  const client = clientFor(fetchFn);
  const config = { root: form.root };
  const update = async (id: number) => {
    const { data, error } = await client.PATCH("/api/v1/plugins/instances/{instance_id}", {
      params: { path: { instance_id: id } },
      body: { name: form.name, config, enabled: true },
    });
    return data ? ({ ok: true, instance: data } as const) : ({ ok: false, error: errorOf(error), instanceId: id } as const);
  };
  if (instanceId !== null) return update(instanceId);

  const { data, error } = await client.POST("/api/v1/plugins/instances", {
    body: { ...LOCAL_STORAGE, name: form.name, enabled: true, config },
  });
  if (data) return { ok: true, instance: data };
  const refused = errorOf(error);
  if (refused.code !== "plugin_instance.name_taken") return { ok: false, error: refused, instanceId: null };
  // A storage instance has the name: this step's own, from before a reload.
  const listed = await client.GET("/api/v1/plugins/instances", {
    params: { query: { kind: LOCAL_STORAGE.kind, limit: 200 } },
  });
  const earlier = listed.data?.items.find((i) => i.plugin === LOCAL_STORAGE.plugin && i.name === form.name);
  return earlier ? update(earlier.id) : { ok: false, error: refused, instanceId: null };
}

export async function createFirstLibrary(
  fetchFn: Fetch,
  form: FirstLibrary,
  instanceId: number | null,
): Promise<FirstLibraryResult> {
  let held = instanceId;
  try {
    const storage = await storageFor(fetchFn, form, held);
    if (!storage.ok) return storage;
    const storageId = storage.instance.id;
    held = storageId;
    // The path layout and the genre are left out, so the server gives them its
    // defaults (LIB-2, PUB-6). The generated type lists every field that has a
    // default as required, which is true of the answer, not of the request.
    const body = { name: form.name, storage_instance_id: storageId } as LibraryCreate;
    const { data, error } = await clientFor(fetchFn).POST("/api/v1/libraries", { body });
    return data ? { ok: true, library: data } : { ok: false, error: errorOf(error), instanceId: held };
  } catch {
    return { ok: false, error: UNREACHABLE, instanceId: held };
  }
}
