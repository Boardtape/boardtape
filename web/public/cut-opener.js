// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet opens this tab from the 1001tracklists page. Over plain HTTP
// COOP doesn't apply, so that page keeps a handle to the tab and could send it
// elsewhere until this line runs (ADR-0004). A classic script in <head>, so it
// runs before the app bundle does (the bundle, a module, is deferred; it may
// still download in parallel). CSP allows it: same origin.
window.opener = null;

// Inside Home Assistant this page is a frame, and the handle is on Home
// Assistant's page, the tab the bookmarklet opened: cut it there too (ADR-0023
// decision 25; src/lib/home-assistant.ts has the UI's other uses of that page).
// Only Home Assistant may frame the UI, on its own origin (decision 10), so the
// top is same-origin whenever it is not this window; the catch is for anything
// else.
if (window.top && window.top !== window) {
  try {
    window.top.opener = null;
  } catch {
    // A cross-origin top: nothing this frame may change.
  }
}
