// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Ingest screen's calls to the local import routes (work package 6.7,
// ING-15), through the generated client with the page's fetch, so that the
// tests answer them. A 401 or a 403 is `denied`, as in calls.ts.

import type { ImportFolder, ImportQueued, ImportReport, ImportRoots } from "../../api/schema";
import { clientFor, type Fetch } from "../../session/http";
import { attempt, type Result } from "./calls";

export type { ImportFolder, ImportQueued, ImportReport, ImportRoots };

// The import roots the server may import from (IMP-1).
export function importRoots(fetchFn: Fetch): Promise<Result<ImportRoots>> {
  return attempt(() => clientFor(fetchFn).GET("/api/v1/ingest/import-roots"));
}

// The dry run: what importing the folder would do with each file (IMP-2).
export function scanImport(fetchFn: Fetch, libraryId: number, folder: ImportFolder): Promise<Result<ImportReport>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/imports/scan", {
      params: { path: { library_id: libraryId } },
      body: folder,
    }),
  );
}

// Queue one import job per file the scan accepts (IMP-3). Idempotent (IMP-5).
export function queueImport(fetchFn: Fetch, libraryId: number, folder: ImportFolder): Promise<Result<ImportQueued>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/libraries/{library_id}/ingest/imports", {
      params: { path: { library_id: libraryId } },
      body: folder,
    }),
  );
}
