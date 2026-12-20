// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * 1001tracklists page -> boardtape.tracklist/1 document (ADR-0010). The
 * recording is named source-neutrally, in an optional media[] list of
 * {source, id, url}. The server still reads the prototype's
 * superset.tracklist/1 (a required youtube_id), so old exports stay importable.
 *
 * Pure DOM reading: no network requests, no dependencies, no dialogs. Shared by
 * the bookmarklet (built by build.mjs) and, from Phase 2, the MV3 extension.
 *
 * Selectors were checked against live tracklist pages (Dec 2026). If
 * 1001tracklists changes its markup, only SELECTORS should need updating.
 */

export var SCHEMA = "boardtape.tracklist/1";
export var YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;
export var YT_URL_RE =
  /(?:youtube(?:-nocookie)?\.com\/(?:watch\?(?:[^#\s"']*&)?v=|embed\/|shorts\/|live\/|v\/|vi\/)|youtu\.be\/|i\.ytimg\.com\/vi(?:_webp)?\/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])/g;
/** 11-character path words that are YouTube embed modes, not video ids. */
var NOT_IDS = ["videoseries", "live_stream"];

export var SELECTORS = {
  row: "div.tlpItem", // one per track row, incl. "w/" rows (which also carry class "con")
  number: '[id$="_tracknumber_value"]', // "01", "02", … or "w/"
  cue: "div.cue", // visible timestamp text: "", "04:04", "1:04:35"
  name: 'meta[itemprop="name"]', // "Artist ft. Guest - Title (Remix)"
  trackValue: ".trackValue", // visible "Artist - Title" fallback (ID tracks)
  label: ".trackLabel",
  setTitle: '#tlTab > meta[itemprop="name"]',
  dj: '#tlTab > meta[itemprop="author"]',
  djLinks: 'h1 a[href^="/dj/"]',
  // YouTube ID sources, most to least reliable
  ldJson: 'script[type="application/ld+json"]',
  microdata: 'meta[itemprop="embedUrl"], meta[itemprop="contentUrl"], meta[itemprop="thumbnailUrl"], link[itemprop="embedUrl"]',
  dataIds: "[data-video-id], [data-ytid], [data-youtube-id]",
  mediaLink: '.mediaLink[class*="mediaItem"]', // class "mediaItem<YOUTUBE_ID>", data-idsource=13
  iframes: "iframe",
  links: 'a[href*="youtube.com/watch"], a[href*="youtu.be/"], a[href*="youtube.com/live/"]',
};

function text(el) {
  return el ? (el.textContent || "").replace(/\s+/g, " ").trim() : "";
}

function attr(el, name) {
  return el ? (el.getAttribute(name) || "").trim() : "";
}

export function splitArtistTitle(value) {
  var idx = value.indexOf(" - ");
  if (idx < 0) return { artist: "", title: value };
  return { artist: value.slice(0, idx).trim(), title: value.slice(idx + 3).trim() };
}

export function isTracklistPage(loc) {
  return /(^|\.)1001tracklists\.com$/.test(loc.hostname) && loc.pathname.indexOf("/tracklist/") === 0;
}

/** Track rows plus counts; throws if the row selector matches nothing. */
export function extractRows(document) {
  var rowEls = document.querySelectorAll(SELECTORS.row);
  if (!rowEls.length) {
    throw new Error("no track rows found (selector " + SELECTORS.row + "). The page layout may have changed.");
  }
  var tracks = [];
  var withCount = 0;
  var missingCount = 0;
  Array.prototype.forEach.call(rowEls, function (row, index) {
    var number = text(row.querySelector(SELECTORS.number)) || null;
    var isWith = /^w\/$/i.test(number || "") || row.classList.contains("con");
    var full = attr(row.querySelector(SELECTORS.name), "content") || text(row.querySelector(SELECTORS.trackValue));
    var parts = splitArtistTitle(full);
    var cue = text(row.querySelector(SELECTORS.cue));
    // The hidden *_cue_seconds input reads "0" for unknown times, so only the
    // visible cue text is trusted. The first row with no cue starts the set.
    var timestamp = cue || (index === 0 ? "0:00" : null);
    if (isWith) withCount++;
    if (!timestamp) missingCount++;
    tracks.push({
      row: index,
      number: number,
      is_with: isWith,
      artist: parts.artist,
      title: parts.title,
      label: text(row.querySelector(SELECTORS.label)) || null,
      timestamp: timestamp,
    });
  });
  return { tracks: tracks, withCount: withCount, missingCount: missingCount };
}

/** Collect a YouTube id from text (URL or bare id); null if none. */
export function parseYouTubeId(value) {
  var answer = (value || "").trim();
  YT_URL_RE.lastIndex = 0;
  var m = YT_URL_RE.exec(answer);
  if (m !== null) answer = m[1];
  return YT_ID_RE.test(answer) && NOT_IDS.indexOf(answer) < 0 ? answer : null;
}

/** Every distinct YouTube id the page mentions, most reliable sources first. */
export function findYouTubeIds(document) {
  var found = [];
  function add(id) {
    if (id && YT_ID_RE.test(id) && NOT_IDS.indexOf(id) < 0 && found.indexOf(id) < 0) found.push(id);
  }
  function scan(value) {
    if (!value) return;
    var m;
    YT_URL_RE.lastIndex = 0;
    while ((m = YT_URL_RE.exec(value)) !== null) add(m[1]);
  }
  function walkJson(node) {
    if (!node) return;
    if (typeof node === "string") return scan(node);
    if (Array.isArray(node)) return node.forEach(walkJson);
    if (typeof node === "object") {
      Object.keys(node).forEach(function (k) {
        walkJson(node[k]);
      });
    }
  }

  // 1. JSON-LD (embedUrl / contentUrl / url / any YouTube URL)
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.ldJson), function (s) {
    try {
      walkJson(JSON.parse(s.textContent));
    } catch (e) {
      scan(s.textContent);
    }
  });
  // 2. data-video-id / data-ytid attributes (lazy-loaded players)
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.dataIds), function (el) {
    add(attr(el, "data-video-id"));
    add(attr(el, "data-ytid"));
    add(attr(el, "data-youtube-id"));
  });
  // 3. microdata embedUrl/thumbnailUrl
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.microdata), function (el) {
    scan(attr(el, "content") || attr(el, "href"));
  });
  // 4. 1001tracklists media player container: class="mediaLink mediaItem<ID>" (source 13 = YouTube)
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.mediaLink), function (el) {
    var src = attr(el, "data-idsource");
    if (src && src !== "13") return;
    Array.prototype.forEach.call(el.classList, function (c) {
      if (c.indexOf("mediaItem") === 0) add(c.slice("mediaItem".length));
    });
  });
  // 5. iframes (may still be lazy: check data-src too) and plain links
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.iframes), function (f) {
    scan(attr(f, "src"));
    scan(attr(f, "data-src"));
  });
  Array.prototype.forEach.call(document.querySelectorAll(SELECTORS.links), function (a) {
    scan(attr(a, "href"));
  });
  return found;
}

/** Set title and DJ name for the export header. */
export function extractHeader(document) {
  var setTitle = attr(document.querySelector(SELECTORS.setTitle), "content") || text(document.querySelector("h1"));
  // DJ: schema.org author (festival/club sets) → linked DJ names in the title →
  // the part of the title before " @ " / " - " (radio shows like "DJ - Show Ep. 62").
  var dj = attr(document.querySelector(SELECTORS.dj), "content");
  if (!dj) {
    dj = Array.prototype.map
      .call(document.querySelectorAll(SELECTORS.djLinks), text)
      .filter(Boolean)
      .join(" & ");
  }
  if (!dj) {
    var cut = setTitle.search(/ @ | - /);
    dj = cut > 0 ? setTitle.slice(0, cut).trim() : "";
  }
  return { setTitle: setTitle, dj: dj };
}

/** The media[] entry for a YouTube video: the source plugin's id, the video id and its link. */
export function youTubeMedium(youtubeId) {
  return { source: "youtube", id: youtubeId, url: "https://www.youtube.com/watch?v=" + youtubeId };
}

/** The name a downloaded export is saved under: its recording's id, as the server checks it. */
export function exportFileName(doc) {
  var first = doc && doc.media && doc.media[0];
  var id = first && typeof first.id === "string" ? first.id : "";
  return (/^[A-Za-z0-9_-]+$/.test(id) ? id : "tracklist") + ".json";
}

/** youtubeId may be null: a document that names no recording is accepted (ING-9). */
export function buildExport(document, loc, youtubeId, rows, now) {
  var header = extractHeader(document);
  return {
    schema: SCHEMA,
    media: youtubeId ? [youTubeMedium(youtubeId)] : [],
    source_url: loc.origin + loc.pathname,
    set_title: header.setTitle,
    dj: header.dj,
    extracted_at: (now || new Date()).toISOString(),
    tracks: rows.tracks,
  };
}
