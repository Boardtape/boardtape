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
// prepares for the first library (HA-3). It is not known yet: how the app gives
// Boardtape its folders is work package 7.15, issue 304. Until this is set, the
// form inside Home Assistant starts with no folder, and the user enters one.
export const HOME_ASSISTANT_LIBRARY_FOLDER: string | null = null;

// The folder that the form for the first library starts with; empty for none.
export function firstLibraryFolder(insideHomeAssistant: boolean): string {
  return insideHomeAssistant ? (HOME_ASSISTANT_LIBRARY_FOLDER ?? "") : CONTAINER_LIBRARY_FOLDER;
}

// Whether a path starts at the root of a POSIX filesystem. The server decides
// what a full path is on its own system; the tests' stand-in for it uses this.
export function startsAtRoot(path: string): boolean {
  return path.startsWith("/");
}
