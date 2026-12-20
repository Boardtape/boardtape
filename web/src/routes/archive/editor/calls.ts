// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The chapter editor's calls (work package 5.7): a tracklist with its rows and
// plan, the plan an edit would give, and saving the edit (SET-4 to SET-7).

import type { EditedRow, EditPreview, TracklistDetail, TracklistEdited } from "../../../api/schema";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../calls";

export function readTracklist(fetchFn: Fetch, performanceId: number, tracklistId: number): Promise<Result<TracklistDetail>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/performances/{performance_id}/tracklists/{tracklist_id}", {
      params: { path: { performance_id: performanceId, tracklist_id: tracklistId } },
    }),
  );
}

export function previewEdit(
  fetchFn: Fetch,
  performanceId: number,
  tracklistId: number,
  edit: { rows: EditedRow[] },
): Promise<Result<EditPreview>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/tracklists/{tracklist_id}/edits/preview", {
      params: { path: { performance_id: performanceId, tracklist_id: tracklistId } },
      body: edit,
    }),
  );
}

export function saveEdit(
  fetchFn: Fetch,
  performanceId: number,
  tracklistId: number,
  edit: { rows: EditedRow[] },
): Promise<Result<TracklistEdited>> {
  return attempt(() =>
    clientFor(fetchFn).POST("/api/v1/performances/{performance_id}/tracklists/{tracklist_id}/edits", {
      params: { path: { performance_id: performanceId, tracklist_id: tracklistId } },
      body: edit,
    }),
  );
}
