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
 * Popup blockers only allow window.open during the click's user activation,
 * and compression is async. So preopen() must run synchronously, before any
 * await; deliver() navigates the pre-opened tab once the payload is ready, or
 * falls back to clipboard + file download and says why. (ADR-0004)
 */

/** Conservative cross-browser budget for the whole ingest URL; the Phase 0 spike measures it. */
export var MAX_URL_CHARS = 32000;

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

/**
 * <base>/ingest#tracklist=<payload>, or <base>/ingest#paste[=<reason>] for the
 * fallback, so the Ingest screen can say why even if the alert lands in a
 * background tab.
 */
export function ingestUrl(base, payload, reason) {
  var root = base.replace(/\/+$/, "") + "/ingest";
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
 * Navigate the pre-opened tab to the Ingest screen, or fall back.
 * Resolves to {method: "open"|"fallback", reason?, copied?, url?}. reason is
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
  var copied = await copyText(env, json);
  download(env, json, doc.youtube_id + ".json");
  // Still open the Ingest screen so the user can paste or drop the file there.
  navigate(tab, ingestUrl(base, null, reason));
  return { method: "fallback", reason: reason, copied: copied };
}
