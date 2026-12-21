// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Where a library is stored, as the server sees it (LIB-3).

import type { PluginInstanceOut } from "../../../api/schema";

// The storage plugin that holds a folder on the server's filesystem.
export const LOCAL = "local";

export function folderOf(storage: PluginInstanceOut | undefined): string | null {
  return storage?.plugin === LOCAL && typeof storage.config.root === "string" ? storage.config.root : null;
}
