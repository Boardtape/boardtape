// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The sources' section's own call: what a source downloads with. The plugins
// and their instances are read by ../plugins/calls.ts.

import type { Downloader } from "../../../api/schema";
import { clientFor, type Fetch } from "../../../session/http";
import { attempt, type Result } from "../../archive/calls";

// Runs yt-dlp and Deno for their versions and asks the PO-token sidecar for
// its own, so it may take a few seconds (CFG-8).
export function readDownloader(fetchFn: Fetch, id: number): Promise<Result<Downloader>> {
  return attempt(() =>
    clientFor(fetchFn).GET("/api/v1/plugins/instances/{instance_id}/downloader", {
      params: { path: { instance_id: id } },
    }),
  );
}
