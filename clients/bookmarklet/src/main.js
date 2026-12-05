// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Bookmarklet entry point: extract the open 1001tracklists page and hand it to
 * Boardtape. build.mjs inlines extract.js + handoff.js + this file into one
 * javascript: URL and bakes the instance URL into BASE.
 */

import {
  buildExport,
  extractRows,
  findYouTubeIds,
  isTracklistPage,
  parseYouTubeId,
} from "./extract.js";
import { closeTab, deliver, download, ingestUrl, navigate, preopen } from "./handoff.js";

export var BASE = "__BOARDTAPE_BASE__";

var REASONS = {
  "popup-blocked": "the browser blocked the new tab",
  "tab-closed": "the new tab was closed before the export was ready",
  "no-compression": "this browser cannot compress the export",
  "too-long": "the export is too large for a link",
};

export function run(env, base) {
  var win = env.window;
  if (!isTracklistPage(env.location)) {
    win.alert("Boardtape: open a 1001tracklists.com tracklist page first.");
    return Promise.resolve(null);
  }
  var rows;
  try {
    rows = extractRows(env.document);
  } catch (e) {
    win.alert("Boardtape: " + e.message);
    return Promise.resolve(null);
  }

  var found = findYouTubeIds(env.document);
  var youtubeId = found.length === 1 ? found[0] : null;
  var hint =
    found.length > 1
      ? "Several YouTube videos found: " + found.join(", ") + "\n"
      : "No YouTube video found on this page.\n";
  while (!youtubeId) {
    var answer = win.prompt(hint + "Enter the YouTube video ID or URL of this set:", found[0] || "");
    if (answer === null) return Promise.resolve(null); // cancelled
    youtubeId = parseYouTubeId(answer);
    if (!youtubeId) {
      hint = "'" + answer.trim() + "' is not a valid YouTube ID (11 characters: A-Z a-z 0-9 _ -).\n";
    }
  }

  var doc = buildExport(env.document, env.location, youtubeId, rows);
  // Synchronous, still inside the click's user activation: no await before this.
  var tab = preopen(win);
  var target = base || BASE;
  var delivered = false;
  return deliver(env, tab, doc, target).then(function (result) {
    delivered = true;
    if (result.method !== "open") {
      win.alert(
        "Boardtape: exported " + doc.tracks.length + " rows (" + rows.withCount + " w/, " +
          rows.missingCount + " without timestamp), but " + (REASONS[result.reason] || result.reason) +
          ".\n" + (result.copied ? "It is on your clipboard, and " : "") +
          "it was downloaded as " + youtubeId + ".json. Paste or drop it on the Ingest screen."
      );
    }
    return result;
  }).catch(function (e) {
    // Never fail silently: whatever went wrong, the user still gets the file.
    if (!delivered) {
      // Don't leave the pre-opened tab blank and focused: show why, or close it.
      try {
        if (!navigate(tab, ingestUrl(target, null, "error"))) closeTab(tab);
      } catch (ignored) {
        // the download and alert below must still happen
      }
    }
    try {
      download(env, JSON.stringify(doc, null, 2) + "\n", youtubeId + ".json");
    } catch (ignored) {
      // nothing more we can do
    }
    win.alert(
      "Boardtape: the hand-off failed (" + (e && e.message ? e.message : e) + "). The export was " +
        "downloaded as " + youtubeId + ".json; drop it on " + target + "/ingest."
    );
    return { method: "error", error: String(e) };
  });
}
