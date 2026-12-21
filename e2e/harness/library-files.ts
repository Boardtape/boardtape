// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What a library's folder holds, for a test that polls it while the server's
// jobs change it.
//
// The walk never goes into a hidden folder, such as `.boardtape-trash`, and
// it never fails on a file or folder that a job removes while it runs. A
// restore removes `.boardtape-trash/<trash id>` once its file is back, and a
// publication, a move or a delete removes a folder it leaves empty. A walk
// that failed there would fail the test's poll at once, where the next poll
// would have found the folder as it now is.

import { createHash } from "node:crypto";
import type { Dirent } from "node:fs";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";

function isMissing(error: unknown): boolean {
  return (error as NodeJS.ErrnoException).code === "ENOENT";
}

// Every visible file below `root`, by its path there, with its SHA-256.
export async function libraryFiles(root: string): Promise<Record<string, string>> {
  const found: Record<string, string> = {};
  async function walk(folder: string, prefix: string): Promise<void> {
    let entries: Dirent[];
    try {
      entries = await readdir(folder, { withFileTypes: true });
    } catch (error) {
      if (isMissing(error)) return;
      throw error;
    }
    for (const entry of entries) {
      if (entry.name.startsWith(".")) continue;
      const path = join(folder, entry.name);
      const key = prefix + entry.name;
      if (entry.isDirectory()) {
        await walk(path, `${key}/`);
      } else if (entry.isFile()) {
        try {
          found[key] = createHash("sha256")
            .update(await readFile(path))
            .digest("hex");
        } catch (error) {
          if (!isMissing(error)) throw error;
        }
      }
    }
  }
  await walk(root, "");
  return found;
}
