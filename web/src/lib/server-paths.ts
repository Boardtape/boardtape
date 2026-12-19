// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Paths on the server's filesystem, which the UI shows and offers but never
// requests: a library's folder (LIB-3). They are not URLs, so they live here,
// apart from every other source, which prefix.test.ts scans for root-absolute
// URLs (ADR-0023 decision 8). Nothing here may be used as an address.

// Where the Docker image and the Compose file mount the library volume
// (deploy/docker/Dockerfile, deploy/compose/compose.yaml): the folder the
// setup wizard offers for the first library.
export const CONTAINER_LIBRARY_FOLDER = "/library";

// Whether a path starts at the root of a POSIX filesystem. The server decides
// what a full path is on its own system; the tests' stand-in for it uses this.
export function startsAtRoot(path: string): boolean {
  return path.startsWith("/");
}
