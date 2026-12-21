// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The players' section's calls: the players, with the libraries that name them;
// the Music Assistant found inside Home Assistant, and the library sources of
// one (PLY-6); a test notification (PLY-7); and which libraries a player
// serves, which each library holds. The form's own calls are in
// ../forms/calls.ts.

import type {
  ErrorResponse,
  FoundMusicAssistantList,
  LibrarySource,
  NotificationResult,
  PluginInfo,
  PluginInstanceOut,
} from "../../../api/schema";
import { allLibraries, type LibraryOut } from "../../../lib/libraries";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";
import { readInstalled } from "../plugins/calls";

export interface Players {
  // The player plugins, one that failed to load included.
  plugins: PluginInfo[];
  players: PluginInstanceOut[];
  libraries: LibraryOut[];
}

export async function readPlayers(fetchFn: Fetch): Promise<Result<Players>> {
  const [installed, libraries] = await Promise.all([readInstalled(fetchFn), allLibraries(fetchFn)]);
  if (!installed.ok) return installed;
  if (!libraries.ok) return { ok: false, status: 0, denied: false, error: libraries.error };
  const ofPlayers = <T extends { kind: string | null }>(items: T[]) => items.filter((i) => i.kind === "player");
  return {
    ok: true,
    data: {
      plugins: ofPlayers(installed.data.plugins),
      players: ofPlayers(installed.data.instances),
      libraries: libraries.libraries,
    },
  };
}

// Looks for Music Assistant each time it is asked, for up to a few seconds,
// and only inside Home Assistant.
export function findMusicAssistant(fetchFn: Fetch): Promise<Result<FoundMusicAssistantList>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/plugins/music-assistant/found"));
}

export async function listLibrarySources(fetchFn: Fetch, id: number): Promise<Result<LibrarySource[]>> {
  const result = await attempt(() =>
    clientFor(fetchFn).GET("/api/v1/plugins/instances/{instance_id}/library-sources", {
      params: { path: { instance_id: id } },
    }),
  );
  return result.ok ? { ok: true, data: result.data.items } : result;
}

// Sends it now. One that was not delivered is an answer too, not a failed call.
export function sendTestNotification(fetchFn: Fetch, id: number): Promise<Result<NotificationResult>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/plugins/instances/{instance_id}/test-notification", {
      params: { path: { instance_id: id } },
    }),
  );
}

export interface Served {
  // The libraries that were changed, as they are now.
  changed: LibraryOut[];
  failed: { library: LibraryOut; error: ErrorResponse }[];
  denied: boolean;
}

// Makes a player one that `chosen` libraries tell, and no other of `libraries`
// does. A library is changed by sending all its players, so each is read again
// first: another player may have been added to it since.
export async function serveLibraries(
  fetchFn: Fetch,
  playerId: number,
  libraries: readonly LibraryOut[],
  chosen: ReadonlySet<number>,
): Promise<Served> {
  const served: Served = { changed: [], failed: [], denied: false };
  for (const library of libraries) {
    const wanted = chosen.has(library.id);
    if (library.player_instance_ids.includes(playerId) === wanted) continue;
    const path = { params: { path: { library_id: library.id } } };
    const now = await attempt(() => clientFor(fetchFn).GET("/api/v1/libraries/{library_id}", path));
    const others = now.ok ? now.data.player_instance_ids.filter((id) => id !== playerId) : [];
    const body = { player_instance_ids: wanted ? [...others, playerId] : others };
    const result = now.ok
      ? await attempt(() => clientFor(fetchFn).PATCH("/api/v1/libraries/{library_id}", { ...path, body }))
      : now;
    if (result.ok) served.changed.push(result.data);
    else {
      served.failed.push({ library, error: result.error });
      served.denied ||= result.denied;
    }
  }
  return served;
}
