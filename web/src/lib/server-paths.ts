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

// The folder in Home Assistant's media folder that the Home Assistant app
// prepares for the first library (HA-3): its entrypoint creates it, if it is
// missing, each time the app starts, and gives it to the server's user
// (ADR-0030 decision 4). Music Assistant and Home Assistant's media browser
// read Home Assistant's media folder.
export const HOME_ASSISTANT_LIBRARY_FOLDER = "/media/boardtape";

// The folder that the form for the first library starts with.
export function firstLibraryFolder(insideHomeAssistant: boolean): string {
  return insideHomeAssistant ? HOME_ASSISTANT_LIBRARY_FOLDER : CONTAINER_LIBRARY_FOLDER;
}

// Whether a path starts at the root of a POSIX filesystem. The server decides
// what a full path is on its own system; the tests' stand-in for it uses this.
export function startsAtRoot(path: string): boolean {
  return path.startsWith("/");
}
