// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The addresses in the libraries' section (UI-5): the list, the form that
// creates a library, and a library.

import { settingsSectionPath } from "../../../router/routes";

export type Place = { at: "list" } | { at: "new" } | { at: "library"; id: number };

export const LIST = settingsSectionPath("libraries");
export const NEW_LIBRARY = `${LIST}/new`;

export function libraryPath(id: number): string {
  return `${LIST}/${id}`;
}

const LIBRARY = /^[1-9][0-9]{0,15}$/;

export function placeOf(path: string): Place | null {
  if (path === LIST) return { at: "list" };
  if (path === NEW_LIBRARY) return { at: "new" };
  if (!path.startsWith(`${LIST}/`)) return null;
  const below = path.slice(LIST.length + 1);
  return LIBRARY.test(below) ? { at: "library", id: Number(below) } : null;
}
