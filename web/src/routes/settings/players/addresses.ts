// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The addresses in the players' section (UI-5): the list, the form that adds a
// player, and a player.

import { settingsSectionPath } from "../../../router/routes";

export type Place = { at: "list" } | { at: "new"; plugin: string } | { at: "player"; id: number };

export const LIST = settingsSectionPath("players");

export function newPlayerPath(plugin: string): string {
  return `${LIST}/new/${plugin}`;
}

export function playerPath(id: number): string {
  return `${LIST}/${id}`;
}

// A plugin's id, as the server's registry requires it.
const NEW = /^new\/([a-z0-9][a-z0-9_-]{0,63})$/;
const PLAYER = /^[1-9][0-9]{0,15}$/;

export function placeOf(path: string): Place | null {
  if (path === LIST) return { at: "list" };
  if (!path.startsWith(`${LIST}/`)) return null;
  const below = path.slice(LIST.length + 1);
  const found = NEW.exec(below);
  if (found) return { at: "new", plugin: found[1] };
  return PLAYER.test(below) ? { at: "player", id: Number(below) } : null;
}
