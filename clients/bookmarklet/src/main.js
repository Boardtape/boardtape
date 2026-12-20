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
  exportFileName,
  extractRows,
  findYouTubeIds,
  isTracklistPage,
  parseYouTubeId,
} from "./extract.js";
import { closeTab, deliver, download, ingestUrl, navigate, preopen } from "./handoff.js";

export var BASE = "__BOARDTAPE_BASE__";

/**
 * A prompt() that returns null faster than this was never shown: Firefox
 * suppresses a tab's dialogs after several in a row (ADR-0004). No one
 * cancels a dialog that fast.
 */
export var SUPPRESSED_PROMPT_MS = 100;

/** What the prompt asks, after a line that says what the page shows. */
export var PROMPT =
  "Enter the YouTube video ID or URL of this set, or leave it empty to choose the performance in Boardtape.";

var REASONS = {
  "popup-blocked": "the browser blocked the new tab",
  "tab-closed": "the new tab was closed, or would not open the Ingest screen",
  "no-compression": "this browser cannot compress the export",
  "too-long": "the export is too large for a link",
};

/** What the fallback saved, and what to do with it on the Ingest screen. */
function saved(result, name) {
  var file = result.downloaded ? "downloaded as " + name : null;
  if (file && result.copied) return "It is on your clipboard, and it was " + file + ". Paste it, or drop the file,";
  if (file) return "It was " + file + ". Drop the file";
  return "It could not be downloaded, but it is on your clipboard. Paste it";
}

/**
 * The clocks that time the prompt, chosen once per click: the wall clock,
 * plus performance.now() if a first reading gives a real number. The host page can
 * replace either, and the wall clock can jump, so a null counts as suppressed
 * only when every clock agrees it came back fast (env.now: tests).
 */
function promptClocks(env) {
  if (env.now) return [env.now];
  var list = [
    function () {
      return Date.now();
    },
  ];
  try {
    var perf = performance;
    var trial = perf.now();
    if (typeof trial === "number" && isFinite(trial)) {
      list.push(function () {
        return perf.now();
      });
    }
  } catch (e) {
    // no usable performance.now: the wall clock alone
  }
  return list;
}

function readClocks(list) {
  return list.map(function (clock) {
    try {
      var t = clock();
      return typeof t === "number" ? t : NaN;
    } catch (e) {
      return NaN; // an unreadable clock never says "fast"
    }
  });
}

/** True only if every clock moved forward by less than SUPPRESSED_PROMPT_MS. */
function allFast(before, after) {
  for (var i = 0; i < before.length; i++) {
    var elapsed = after[i] - before[i];
    if (!(elapsed >= 0 && elapsed < SUPPRESSED_PROMPT_MS)) return false;
  }
  return true;
}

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
  var clocks = promptClocks(env);
  while (!youtubeId) {
    var asked = readClocks(clocks);
    var answer = win.prompt(hint + PROMPT, found[0] || "");
    if (answer === null) {
      if (allFast(asked, readClocks(clocks))) {
        // The prompt was never shown, so no one chose a video or none: export
        // nothing, and say what happened (this alert may be suppressed too).
        win.alert(
          "Boardtape: the browser is blocking dialogs on this page, so it could not ask " +
            "which YouTube video this set is. Open the page in a new tab and click the bookmarklet again."
        );
      }
      return Promise.resolve(null); // cancelled, or the dialog was suppressed
    }
    // An empty answer names no recording: the export's media is [], and the
    // Ingest screen asks which performance it is for (ING-9).
    if (answer.trim() === "") break;
    youtubeId = parseYouTubeId(answer);
    if (!youtubeId) {
      hint = "'" + answer.trim() + "' is not a valid YouTube ID (11 characters: A-Z a-z 0-9 _ -).\n";
    }
  }

  var doc = buildExport(env.document, env.location, youtubeId, rows);
  // Synchronous, still inside the click's user activation: no await before this.
  var tab = preopen(win);
  var target = base || BASE;
  var screen = ingestUrl(target, null).replace(/#.*$/, "");
  var delivered = false;
  return deliver(env, tab, doc, target).then(function (result) {
    delivered = true;
    if (result.method !== "open") {
      win.alert(
        "Boardtape: exported " + doc.tracks.length + " rows (" + rows.withCount + " w/, " +
          rows.missingCount + " without timestamp), but " + (REASONS[result.reason] || result.reason) +
          ".\n" + saved(result, exportFileName(doc)) + " on the Ingest screen at " + screen + "."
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
    var downloaded = false;
    try {
      download(env, JSON.stringify(doc, null, 2) + "\n", exportFileName(doc));
      downloaded = true;
    } catch (ignored) {
      // said in the alert below
    }
    win.alert(
      "Boardtape: the hand-off failed (" + (e && e.message ? e.message : e) + "). " +
        (downloaded
          ? "The export was downloaded as " + exportFileName(doc) + "; drop it on " + screen + "."
          : "The export could not be saved either. Reload the page and click the bookmarklet again.")
    );
    return { method: "error", error: String(e) };
  });
}
