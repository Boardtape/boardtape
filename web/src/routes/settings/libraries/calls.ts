// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The libraries' section's calls: the libraries, with the storage and the
// players they can use; creating and changing one (LIB-1 to LIB-5); the
// preview of a layout (PUB-6); moving files to a new one (PUB-12); and
// checking files, now or on a schedule (REC-2, REC-9).

import type {
  CheckSchedule,
  CheckScheduleOut,
  ErrorResponse,
  JobSummary,
  LayoutPreview,
  LibraryUpdate,
  PluginInfo,
  PluginInstanceOut,
} from "../../../api/schema";
import { allLibraries, type LibraryOut } from "../../../lib/libraries";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";
import { createInstance, updateInstance, type LoadedPlugin } from "../forms/calls";
import type { Submission } from "../forms/fields";
import { readInstalled } from "../plugins/calls";

export interface Libraries {
  libraries: LibraryOut[];
  plugins: PluginInfo[];
  // Every plugin instance: the storage and the players are among them.
  instances: PluginInstanceOut[];
}

export async function readLibraries(fetchFn: Fetch): Promise<Result<Libraries>> {
  const [installed, libraries] = await Promise.all([readInstalled(fetchFn), allLibraries(fetchFn)]);
  if (!installed.ok) return installed;
  if (!libraries.ok) return { ok: false, status: 0, denied: false, error: libraries.error };
  return { ok: true, data: { ...installed.data, libraries: libraries.libraries } };
}

// What a library is, apart from where it is stored.
export type Details = Required<{ [K in keyof LibraryUpdate]: NonNullable<LibraryUpdate[K]> }>;

// Where a new library is stored: a storage instance that is made for it, or
// one that is set up already and holds no library.
export type Storage = { plugin: LoadedPlugin; settings: Submission } | { instance: PluginInstanceOut };

export type Created =
  | { ok: true; library: LibraryOut; storage: PluginInstanceOut }
  | {
      ok: false;
      denied: boolean;
      error: ErrorResponse;
      // Whether the library was refused, once its storage instance was there.
      about: "storage" | "library";
      // The storage instance made on the way, which another try changes
      // instead of making one more.
      held: PluginInstanceOut | null;
    };

// A name no other storage instance has, after the library's: a library that
// was renamed leaves its old name on its storage instance.
export function freeName(name: string, taken: readonly string[]): string {
  let free = name;
  for (let n = 2; taken.includes(free); n++) free = `${name} ${n}`;
  return free;
}

export async function createLibrary(
  fetchFn: Fetch,
  details: Details,
  storage: Storage,
  held: PluginInstanceOut | null,
  instances: readonly PluginInstanceOut[],
): Promise<Created> {
  let made: PluginInstanceOut;
  if ("instance" in storage) {
    made = storage.instance;
  } else {
    const { kind, id: plugin } = storage.plugin;
    const again = held?.plugin === plugin ? held : null;
    const taken = instances.filter((i) => i.kind === kind && i.id !== again?.id).map((i) => i.name);
    const body = {
      name: freeName(details.name, taken),
      enabled: true,
      config: storage.settings.config,
      secrets: storage.settings.secrets,
    };
    const result = again
      ? await updateInstance(fetchFn, again.id, body)
      : await createInstance(fetchFn, { kind, plugin, ...body });
    if (!result.ok) return { ok: false, denied: result.denied, error: result.error, about: "storage", held };
    made = result.data;
    held = made;
  }
  const result = await attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries", { body: { ...details, storage_instance_id: made.id } }),
  );
  return result.ok
    ? { ok: true, library: result.data, storage: made }
    : { ok: false, denied: result.denied, error: result.error, about: "library", held };
}

const at = (id: number) => ({ params: { path: { library_id: id } } });

export function updateLibrary(fetchFn: Fetch, id: number, body: LibraryUpdate): Promise<Result<LibraryOut>> {
  return attempt(() => clientFor(fetchFn).PATCH("/api/v1/libraries/{library_id}", { ...at(id), body }));
}

// The paths a layout gives the server's own sample performance.
export function previewLayout(fetchFn: Fetch, layout: string): Promise<Result<LayoutPreview>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/libraries/layout-preview", { body: { path_layout: layout } }));
}

export function moveFiles(fetchFn: Fetch, id: number): Promise<Result<JobSummary>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/relayout", at(id)));
}

export function checkFiles(fetchFn: Fetch, id: number): Promise<Result<JobSummary>> {
  return attempt(() => clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/check", at(id)));
}

export function readSchedule(fetchFn: Fetch, id: number): Promise<Result<CheckScheduleOut>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/libraries/{library_id}/check-schedule", at(id)));
}

export function setSchedule(fetchFn: Fetch, id: number, body: CheckSchedule): Promise<Result<CheckScheduleOut>> {
  return attempt(() => clientFor(fetchFn).PUT("/api/v1/libraries/{library_id}/check-schedule", { ...at(id), body }));
}
