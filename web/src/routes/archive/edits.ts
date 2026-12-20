// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's calls to the edit routes (work package 5.8): its
// title, performer and date (PUB-5), and its artwork (PUB-3). Each answers
// with whether anything changed and the job that will publish it (PIPE-4).
//
// The upload goes through the page's fetch directly, not the generated
// client, whose fetch sends a body as text: an image is sent as it is, in a
// multipart form, and the browser sets its boundary.

import type { PerformanceChanged, PerformanceDetail, PerformanceEdit } from "../../api/schema";
import { url } from "../../lib/prefix";
import { clientFor, errorOf, UNREACHABLE, type Fetch } from "../../session/http";
import { attempt, type Result } from "./calls";

// The largest image the server accepts (PUB-3): 10 MiB.
export const ARTWORK_MAX_BYTES = 10 * 1024 * 1024;

// Whether the performance can be edited: not one in the trash.
export function editable(p: PerformanceDetail): boolean {
  return p.deleted_at === null && p.state !== "deleted";
}

// The image types the server reads.
export const ARTWORK_TYPES = "image/jpeg,image/png,image/webp,image/gif";

export function editPerformance(fetchFn: Fetch, id: number, edit: PerformanceEdit): Promise<Result<PerformanceChanged>> {
  return attempt(() =>
    clientFor(fetchFn).PATCH("/api/v1/performances/{performance_id}", {
      params: { path: { performance_id: id } },
      body: edit,
    }),
  );
}

export async function replaceArtwork(fetchFn: Fetch, id: number, image: File): Promise<Result<PerformanceChanged>> {
  const form = new FormData();
  form.append("image", image, image.name);
  try {
    const response = await fetchFn(url(`/api/v1/performances/${id}/artwork`), {
      method: "PUT",
      body: form,
      credentials: "same-origin",
    });
    const body: unknown = await response.json().catch(() => undefined);
    if (response.ok && body !== undefined) return { ok: true, data: body as PerformanceChanged };
    const status = response.status;
    return { ok: false, status, denied: status === 401 || status === 403, error: errorOf(body) };
  } catch {
    return { ok: false, status: 0, denied: false, error: UNREACHABLE };
  }
}

export function removeArtwork(fetchFn: Fetch, id: number): Promise<Result<PerformanceChanged>> {
  return attempt(() =>
    clientFor(fetchFn).DELETE("/api/v1/performances/{performance_id}/artwork", {
      params: { path: { performance_id: id } },
    }),
  );
}

// The cover as it will be published. `version` changes whenever the image
// does, so the browser asks for the new one.
export function artworkUrl(id: number, version: string): string {
  return url(`/api/v1/performances/${id}/artwork?v=${encodeURIComponent(version)}`);
}
