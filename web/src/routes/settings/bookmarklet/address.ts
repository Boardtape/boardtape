// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the bookmarklet's section works out from an address before the server
// is asked for the link (CFG-7). The server decides what is accepted
// (boardtape.bookmarklet); this only says where an address leads, and to whom.

import type { BootSetting } from "../../../api/schema";
import { INGEST_BOOKMARKLET } from "../../../router/routes";

function parsed(address: string): URL | null {
  try {
    const url = new URL(address.trim());
    const bare = url.pathname.length <= 1 && !url.search && !url.hash && !url.username && !url.password;
    return bare && (url.protocol === "http:" || url.protocol === "https:") ? url : null;
  } catch {
    return null;
  }
}

// The screen a bookmarklet for this address opens, or null while it is not an
// address the server would accept. `panel` is the path of Home Assistant's panel
// for Boardtape (ADR-0023 decision 22), or the /boardtape of the Home Assistant
// app's own port (decision 26), or empty.
export function opens(address: string, panel = ""): string | null {
  const url = parsed(address);
  return url && `${url.origin}${panel}/${panel ? INGEST_BOOKMARKLET : "ingest"}`;
}

const LOOPBACK = /^(?:localhost|.*\.localhost|127\.[0-9.]+|0\.0\.0\.0|\[::1?\])$/;

// Whether the address names the computer the browser itself runs on, which
// no other browser on the network can reach this server by.
export function onlyThisComputer(address: string): boolean {
  const url = parsed(address);
  return url !== null && LOOPBACK.test(url.hostname);
}

// The address the form starts with: server.base_url's origin, or the address
// in use when it is not set (CFG-7).
export function defaultAddress(settings: readonly BootSetting[], inUse: string): string {
  const value = settings.find((s) => s.name === "server.base_url")?.value;
  if (typeof value !== "string" || value === "") return inUse;
  try {
    return new URL(value).origin;
  } catch {
    return inUse;
  }
}
