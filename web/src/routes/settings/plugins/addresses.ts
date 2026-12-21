// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The addresses in the plugins' section (UI-5): the lists, the form that sets
// up a plugin, and an instance.

import { settingsSectionPath } from "../../../router/routes";

export type Place = { at: "lists" } | { at: "new"; kind: string; plugin: string } | { at: "instance"; id: number };

export const LISTS = settingsSectionPath("plugins");

export function newInstancePath(kind: string, plugin: string): string {
  return `${LISTS}/new/${kind}/${plugin}`;
}

export function instancePath(id: number): string {
  return `${LISTS}/${id}`;
}

// A plugin's id, as the server's registry requires it.
const NEW = /^new\/([a-z]+)\/([a-z0-9][a-z0-9_-]{0,63})$/;
const INSTANCE = /^[1-9][0-9]{0,15}$/;

export function placeOf(path: string): Place | null {
  if (path === LISTS) return { at: "lists" };
  if (!path.startsWith(`${LISTS}/`)) return null;
  const below = path.slice(LISTS.length + 1);
  const found = NEW.exec(below);
  if (found) return { at: "new", kind: found[1], plugin: found[2] };
  return INSTANCE.test(below) ? { at: "instance", id: Number(below) } : null;
}
