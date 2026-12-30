// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the players that come with Boardtape are called and do. Another
// plugin's is called by its id: a plugin declares no name of its own.

import type { PluginInfo, PluginInstanceOut } from "../../../api/schema";

type Named = Pick<PluginInfo, "id">;

const NAMES: Record<string, { name: string; does: string }> = {
  music_assistant: {
    name: "Music Assistant",
    does: "Rescans the library source that reads Boardtape's folder.",
  },
  webhook: {
    name: "Webhook",
    does: "Sends a signed message, or a request you design, to a server such as Jellyfin, Plex or Navidrome.",
  },
};

export function isMusicAssistant(plugin: Named): boolean {
  return plugin.id === "music_assistant";
}

export function isWebhook(plugin: Named): boolean {
  return plugin.id === "webhook";
}

// Music Assistant's setting that holds the chosen library source's id.
export const LIBRARY_SOURCE = "library_source";

// Whether it is a Music Assistant player that is still to be given its library
// source (CFG-11): until then, nothing is rescanned.
export function lacksLibrarySource(player: Pick<PluginInstanceOut, "plugin" | "config">): boolean {
  return isMusicAssistant({ id: player.plugin }) && !player.config[LIBRARY_SOURCE];
}

export function playerKind(id: string): string {
  return NAMES[id]?.name ?? id;
}

export function whatItDoes(id: string): string | undefined {
  return NAMES[id]?.does;
}
