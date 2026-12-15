// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet opens this tab from the 1001tracklists page. Over plain HTTP
// COOP doesn't apply, so that page keeps a handle to the tab and could send it
// elsewhere until this line runs (ADR-0004). A classic script in <head>, so it
// runs before the app bundle does (the bundle, a module, is deferred; it may
// still download in parallel). CSP allows it: same origin.
window.opener = null;
