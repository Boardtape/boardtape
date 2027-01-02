// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Hand an export to the Boardtape UI without calling its API from the page.
 *
 * A fetch from https://www.1001tracklists.com to a home instance would be
 * blocked by mixed-content rules, the page's CSP connect-src, and the browsers'
 * local-network protections. A top-level navigation is not, so the export
 * travels gzip+base64url-encoded in the URL *fragment* (never sent to a server):
 *
 *   <base>/ingest#tracklist=<payload>
 *
 * or, through Home Assistant's panel, <base>/ingest/bookmarklet (ADR-0023
 * decision 22), a path of its own that survives Home Assistant's sign-in.
 *
 * Popup blockers only allow window.open during the click's user activation,
 * and compression is async. So preopen() must run synchronously, before any
 * await; deliver() navigates the pre-opened tab once the payload is ready, or
 * falls back to a file download, then a best-effort clipboard copy, and says
 * why. (ADR-0004)
 */

import { exportFileName } from "./extract.js";

/**
 * Budget for the whole ingest URL: the largest hand-off the Phase 0 spike
 * (ADR-0004) verified end to end through the bookmarklet, in Chrome 158,
 * Safari 27.2 and Firefox 161 (about 203 000 characters arrived intact).
 * The engines' own limits are far higher (Firefox about 1 046 600, Chrome and
 * Safari about 2 093 000), but a URL over the limit fails without any error
 * the bookmarklet can see, so the budget stays at what was proven. A typical
 * export is under 2 000 characters.
 */
export var MAX_URL_CHARS = 200000;

export function bytesToBase64Url(bytes) {
  var bin = "";
  for (var i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export async function encodePayload(json) {
  var stream = new Blob([json]).stream().pipeThrough(new CompressionStream("gzip"));
  var buf = await new Response(stream).arrayBuffer();
  return bytesToBase64Url(new Uint8Array(buf));
}

/** The Add screen's own address, which a person can open: <base>/add. */
export function screenUrl(base) {
  return base.replace(/\/+$/, "") + "/add";
}

/**
 * <address>#tracklist=<payload>, or <address>#paste[=<reason>] for the
 * fallback, so the Add screen can say why even if the alert lands in a
 * background tab. The address is <base>/ingest when base is an origin, and
 * <base>/ingest/bookmarklet when it has a path, Home Assistant's panel's. Both
 * are ADR-0004's and ADR-0023's, and lead to the Add screen.
 */
export function ingestUrl(base, payload, reason) {
  var panel = /^https?:\/\/[^/]+\/[^/]/.test(base);
  var root = base.replace(/\/+$/, "") + (panel ? "/ingest/bookmarklet" : "/ingest");
  if (payload) return root + "#tracklist=" + payload;
  return root + "#paste" + (reason ? "=" + encodeURIComponent(reason) : "");
}

/** True while the pre-opened tab exists and has not been closed. */
export function usable(tab) {
  try {
    return !!tab && !tab.closed;
  } catch (e) {
    return false;
  }
}

/** Point the pre-opened tab at url; false if it was closed or refused. */
export function navigate(tab, url) {
  if (!usable(tab)) return false;
  try {
    tab.location.href = url;
    return true;
  } catch (e) {
    return false;
  }
}

/** Close the pre-opened tab if it is still there; never throws. */
export function closeTab(tab) {
  try {
    if (usable(tab)) tab.close();
  } catch (e) {
    // already gone
  }
}

/** MUST be called synchronously from the click handler, before any await. */
export function preopen(win) {
  try {
    return win.open("about:blank", "_blank") || null;
  } catch (e) {
    return null;
  }
}

/**
 * How long the fallback waits for the clipboard. Chrome can hold the copy on
 * a permission prompt the user never answers; the alert and the tab must not
 * wait for it. The file is already downloading by then.
 */
export var COPY_TIMEOUT_MS = 3000;

/** copyText, but false once ms have passed without an answer. */
function copyWithin(env, value, ms) {
  var timer;
  var late = new Promise(function (resolve) {
    timer = setTimeout(function () {
      resolve(false);
    }, ms);
  });
  return Promise.race([copyText(env, value), late]).then(function (copied) {
    clearTimeout(timer);
    return copied;
  });
}

export async function copyText(env, value) {
  try {
    await env.navigator.clipboard.writeText(value);
    return true;
  } catch (e) {
    // Older engines, or no permission: the hidden-textarea route.
  }
  try {
    var ta = env.document.createElement("textarea");
    ta.value = value;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    env.document.body.appendChild(ta);
    ta.select();
    var ok = env.document.execCommand("copy");
    ta.remove();
    return !!ok;
  } catch (e) {
    return false;
  }
}

export function download(env, value, filename) {
  var blob = new Blob([value], { type: "application/json" });
  var url = URL.createObjectURL(blob);
  var a = env.document.createElement("a");
  a.href = url;
  a.download = filename;
  a.style.display = "none";
  env.document.body.appendChild(a);
  a.click();
  setTimeout(function () {
    URL.revokeObjectURL(url);
    a.remove();
  }, 1000);
}

/**
 * Navigate the pre-opened tab to the Add screen, or fall back.
 * Resolves to {method: "open"|"fallback", reason?, downloaded?, copied?, url?},
 * and rejects only when the export could be neither downloaded nor copied.
 * reason is
 * "popup-blocked" (window.open returned nothing), "tab-closed" (the tab was
 * closed or stopped accepting navigation), "no-compression" or "too-long".
 */
export async function deliver(env, tab, doc, base) {
  var reason = null;
  var url = null;
  if (!tab) {
    reason = "popup-blocked";
  } else if (!usable(tab)) {
    reason = "tab-closed";
  } else {
    try {
      // Compact JSON in the link (smaller); the downloaded file stays readable.
      url = ingestUrl(base, await encodePayload(JSON.stringify(doc)));
      if (url.length > MAX_URL_CHARS) {
        reason = "too-long";
        url = null;
      }
    } catch (e) {
      reason = "no-compression";
    }
  }
  if (url) {
    if (navigate(tab, url)) return { method: "open", url: url };
    reason = "tab-closed"; // closed while we were compressing
  }
  var json = JSON.stringify(doc, null, 2) + "\n";
  // The download first: it is the fallback that works everywhere, while the
  // copy is best effort and may wait on a permission prompt that never ends.
  var failure = null;
  try {
    download(env, json, exportFileName(doc));
  } catch (e) {
    failure = e; // the copy may still save the export
  }
  var copied = await copyWithin(env, json, env.copyTimeoutMs || COPY_TIMEOUT_MS);
  if (failure && !copied) throw failure; // nothing saved: run() reports the error
  // Still open the Add screen so the user can paste or drop the file there;
  // a tab that won't take it is closed rather than left blank.
  if (!navigate(tab, ingestUrl(base, null, reason))) closeTab(tab);
  return { method: "fallback", reason: reason, downloaded: !failure, copied: copied };
}
