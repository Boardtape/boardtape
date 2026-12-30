// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Which folder on the server the container's library folder is, for someone
// who installed with deploy/compose/compose.yaml: its path reads as a folder at
// the root of the server (LIB-3, #618). Not for Home Assistant, which has no
// Compose file.

import { CONTAINER_LIBRARY_FOLDER } from "../lib/server-paths";

export function ComposeLibraryFolder() {
  return (
    <>
      With Boardtape&apos;s Docker Compose file, <code>{CONTAINER_LIBRARY_FOLDER}</code> is the <code>library</code> folder
      beside <code>compose.yaml</code>, unless <code>BT_LIBRARY</code> names another.
    </>
  );
}
