// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The path prefix the UI is served under (ADR-0023 decisions 7 and 8). Empty in
// a standalone install; inside Home Assistant, the Ingress path, such as
// /api/hassio_ingress/<token>. The server puts it in
// <meta name="boardtape-prefix"> when it serves index.html. Every URL the UI
// builds (API calls, the event stream, links, images, the router's base) goes
// through url(), never a root-absolute "/..." of its own: one would leave the
// app for Home Assistant's own interface.

export const PREFIX_META = "boardtape-prefix";

// What the server sends: empty, or "/" and path segments of the characters the
// Ingress path allows, with no trailing slash. Anything else is ignored, so a
// tampered value can never make url() point at another origin ("//host").
const PREFIX_SHAPE = /^(\/[A-Za-z0-9_-]+)*$/;

export function parsePrefix(value: string | null | undefined): string {
  return value != null && PREFIX_SHAPE.test(value) ? value : "";
}

export function readPrefix(doc: Pick<Document, "querySelector"> = document): string {
  const meta = doc.querySelector<HTMLMetaElement>(`meta[name="${PREFIX_META}"]`);
  return parsePrefix(meta?.content);
}

let cached: string | undefined;

// The prefix of this page, read once.
export function prefix(): string {
  cached ??= readPrefix();
  return cached;
}

// An app path ("/api/v1/system/health") as a URL under the prefix.
export function url(path: `/${string}`, base: string = prefix()): string {
  if (!path.startsWith("/") || path.startsWith("//")) {
    throw new Error(`not an app path: ${path}`);
  }
  return base + path;
}
