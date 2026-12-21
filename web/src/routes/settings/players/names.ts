// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the players that come with Boardtape are called and do. Another
// plugin's is called by its id: a plugin declares no name of its own.

import type { PluginInfo } from "../../../api/schema";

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

export function playerKind(id: string): string {
  return NAMES[id]?.name ?? id;
}

export function whatItDoes(id: string): string | undefined {
  return NAMES[id]?.does;
}
