// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  SCHEMA,
  SELECTORS,
  buildExport,
  exportFileName,
  extractHeader,
  extractRows,
  findYouTubeIds,
  isTracklistPage,
  parseYouTubeId,
  splitArtistTitle,
} from "../src/extract.js";
import { LOCATION, el, tracklistPage } from "./fake-dom.mjs";

test("schema id matches the Python parser", () => {
  const parser = readFileSync(
    new URL("../../../packages/server/src/boardtape/builtin/setlist_1001tl/parser.py", import.meta.url),
    "utf8",
  );
  assert.match(parser, new RegExp(`SCHEMA_ID = "${SCHEMA.replace(/[./]/g, "\\$&")}"`));
  // The prototype's schema is still read, so exports made before ADR-0010 import.
  assert.match(parser, /LEGACY_SCHEMA_ID = "superset\.tracklist\/1"/);
});

test("splitArtistTitle", () => {
  assert.deepEqual(splitArtistTitle("A ft. B - Title (Remix)"), { artist: "A ft. B", title: "Title (Remix)" });
  assert.deepEqual(splitArtistTitle("ID"), { artist: "", title: "ID" });
});

test("page guard", () => {
  assert.ok(isTracklistPage(LOCATION));
  assert.ok(!isTracklistPage({ hostname: "www.1001tracklists.com", pathname: "/dj/x/" }));
  assert.ok(!isTracklistPage({ hostname: "evil-1001tracklists.com", pathname: "/tracklist/x" }));
});

test("parseYouTubeId accepts ids and URL forms", () => {
  for (const value of [
    "Synth_ID-01",
    " https://www.youtube.com/watch?feature=x&v=Synth_ID-01 ",
    "https://youtu.be/Synth_ID-01",
    "https://www.youtube.com/live/Synth_ID-01",
    "https://i.ytimg.com/vi_webp/Synth_ID-01/hq.webp",
  ]) {
    assert.equal(parseYouTubeId(value), "Synth_ID-01", value);
  }
  assert.equal(parseYouTubeId("too-short"), null);
});

test("extractRows maps rows, w/ flags and first-row zero", () => {
  const rows = extractRows(tracklistPage(SELECTORS));
  assert.equal(rows.tracks.length, 4);
  assert.deepEqual(rows.tracks[0], {
    row: 0, number: "01", is_with: false, artist: "Synthetic Artist 01",
    title: "Opening Theme", label: null, timestamp: "0:00",
  });
  assert.equal(rows.tracks[2].is_with, true);
  assert.equal(rows.tracks[2].timestamp, null);
  assert.equal(rows.tracks[3].label, "SYNTH");
  assert.equal(rows.withCount, 1);
  assert.equal(rows.missingCount, 1);
});

test("extractRows fails loudly when the layout changes", () => {
  assert.throws(() => extractRows(el()), /no track rows/);
});

test("findYouTubeIds collects distinct ids in source order", () => {
  assert.deepEqual(findYouTubeIds(tracklistPage(SELECTORS)), ["SyntheticB2"]);
  const ids = findYouTubeIds(tracklistPage(SELECTORS, { videoIds: ["SyntheticB2", "SyntheticC3"] }));
  assert.deepEqual(ids, ["SyntheticB2", "SyntheticC3"]);
});

test("SELECTORS are pinned to the prototype's literals", () => {
  // fake-dom keys pages by SELECTORS itself, so only this test catches a typo.
  assert.deepEqual(SELECTORS, {
    row: "div.tlpItem",
    number: '[id$="_tracknumber_value"]',
    cue: "div.cue",
    name: 'meta[itemprop="name"]',
    trackValue: ".trackValue",
    label: ".trackLabel",
    setTitle: '#tlTab > meta[itemprop="name"]',
    dj: '#tlTab > meta[itemprop="author"]',
    djLinks: 'h1 a[href^="/dj/"]',
    ldJson: 'script[type="application/ld+json"]',
    microdata:
      'meta[itemprop="embedUrl"], meta[itemprop="contentUrl"], meta[itemprop="thumbnailUrl"], link[itemprop="embedUrl"]',
    dataIds: "[data-video-id], [data-ytid], [data-youtube-id]",
    mediaLink: '.mediaLink[class*="mediaItem"]',
    iframes: "iframe",
    links: 'a[href*="youtube.com/watch"], a[href*="youtu.be/"], a[href*="youtube.com/live/"]',
  });
});

test("findYouTubeIds reads every source and skips non-YouTube media and embed modes", () => {
  const page = el({
    children: {
      [SELECTORS.dataIds]: [el({ attrs: { "data-video-id": "DataAttr_01" } }), el({ attrs: { "data-ytid": "DataAttr_02" } })],
      [SELECTORS.microdata]: el({ attrs: { content: "https://i.ytimg.com/vi/Microdata_1/hqdefault.jpg" } }),
      [SELECTORS.mediaLink]: [
        el({ classes: ["mediaLink", "mediaItemMediaItem01"], attrs: { "data-idsource": "13" } }),
        el({ classes: ["mediaLink", "mediaItemSoundcloud"], attrs: { "data-idsource": "10" } }),
      ],
      [SELECTORS.iframes]: [
        el({ attrs: { "data-src": "https://www.youtube-nocookie.com/embed/LazyIframe1?autoplay=0" } }),
        el({ attrs: { src: "https://www.youtube.com/embed/videoseries?list=PLsynthetic" } }),
        el({ attrs: { src: "https://www.youtube.com/embed/live_stream?channel=UCsynthetic" } }),
      ],
      [SELECTORS.links]: el({ attrs: { href: "https://www.youtube.com/watch?v=TooLongIdXXXX" } }),
    },
  });
  assert.deepEqual(findYouTubeIds(page), ["DataAttr_01", "DataAttr_02", "Microdata_1", "MediaItem01", "LazyIframe1"]);
});

test("parseYouTubeId rejects over-long ids and embed modes", () => {
  assert.equal(parseYouTubeId("https://www.youtube.com/watch?v=abcdefghijkLMNOP"), null);
  assert.equal(parseYouTubeId("videoseries"), null);
});

test("extractRows falls back to .trackValue and tolerates a missing number", () => {
  const sel = SELECTORS;
  const page = el({
    children: {
      [sel.row]: [
        el({ classes: ["tlpItem"], children: { [sel.trackValue]: el({ text: "ID - ID" }), [sel.cue]: el({ text: "" }) } }),
      ],
    },
  });
  const [track] = extractRows(page).tracks;
  assert.equal(track.number, null);
  assert.equal(track.title, "ID");
  assert.equal(track.timestamp, "0:00");
});

test("extractHeader falls back to DJ links, then to the title prefix", () => {
  const links = el({
    children: {
      h1: el({ text: "A & B @ Synthetic Hall" }),
      [SELECTORS.djLinks]: [el({ text: "Synthetic A" }), el({ text: "Synthetic B" })],
    },
  });
  assert.deepEqual(extractHeader(links), { setTitle: "A & B @ Synthetic Hall", dj: "Synthetic A & Synthetic B" });
  const radio = el({ children: { h1: el({ text: "Synthetic DJ - Radio Show 062" }) } });
  assert.equal(extractHeader(radio).dj, "Synthetic DJ");
});

test("buildExport produces a boardtape.tracklist/1 document", () => {
  const page = tracklistPage(SELECTORS);
  const doc = buildExport(page, LOCATION, "SyntheticB2", extractRows(page), new Date(Date.UTC(2026, 0, 1)));
  assert.equal(doc.schema, "boardtape.tracklist/1");
  assert.equal(doc.youtube_id, undefined);
  assert.deepEqual(doc.media, [
    { source: "youtube", id: "SyntheticB2", url: "https://www.youtube.com/watch?v=SyntheticB2" },
  ]);
  assert.equal(doc.source_url, "https://www.1001tracklists.com/tracklist/synthetic/synthetic-set.html");
  assert.equal(doc.set_title, "DJ Placeholder @ Synthetic Hall");
  assert.equal(doc.dj, "DJ Placeholder");
  assert.equal(doc.extracted_at, "2026-01-01T00:00:00.000Z");
});

test("buildExport names no recording when it has no video id (ING-9)", () => {
  const page = tracklistPage(SELECTORS);
  const doc = buildExport(page, LOCATION, null, extractRows(page), new Date(Date.UTC(2026, 0, 1)));
  assert.deepEqual(doc.media, []);
  assert.equal(exportFileName(doc), "tracklist.json");
});

test("exportFileName names the file for its recording, and only with safe characters", () => {
  assert.equal(exportFileName({ media: [{ source: "youtube", id: "SyntheticB2" }] }), "SyntheticB2.json");
  assert.equal(exportFileName({ media: [{ source: "fake", id: "../x" }] }), "tracklist.json");
  assert.equal(exportFileName({ media: [{ source: "fake", id: 7 }] }), "tracklist.json");
  assert.equal(exportFileName({}), "tracklist.json");
});

test("the export matches the fixture the Python parser test loads", () => {
  // packages/server/tests/test_bookmarklet_export.py parses this same file, so a
  // change on either side of the format fails one of the two test suites. To
  // update it after an intended change, write JSON.stringify(doc, null, 2) + "\n".
  const fixture = new URL(
    "../../../packages/server/tests/fixtures/tracklists/bookmarklet_export.json",
    import.meta.url,
  );
  const page = tracklistPage(SELECTORS);
  const doc = buildExport(page, LOCATION, "SyntheticB2", extractRows(page), new Date(Date.UTC(2026, 0, 1)));
  // Compare parsed values, so key order and whitespace don't matter.
  assert.deepEqual(JSON.parse(JSON.stringify(doc)), JSON.parse(readFileSync(fixture, "utf8")));
});

test("findYouTubeIds skips a non-YouTube media item even when its id looks like a YouTube id", () => {
  // "NotYouTube1" is 11 valid characters, so only the data-idsource check can reject it.
  const page = el({
    children: {
      [SELECTORS.mediaLink]: [
        el({ classes: ["mediaLink", "mediaItemNotYouTube1"], attrs: { "data-idsource": "10" } }),
        el({ classes: ["mediaLink", "mediaItemYouTubeId_1"], attrs: { "data-idsource": "13" } }),
        el({ classes: ["mediaLink", "mediaItemNoSourceId1"] }),
      ],
    },
  });
  assert.deepEqual(findYouTubeIds(page), ["YouTubeId_1", "NoSourceId1"]);
});

test("extractRows flags a .con row as w/ even without a w/ number", () => {
  const sel = SELECTORS;
  const page = el({
    children: {
      [sel.row]: [
        el({ classes: ["tlpItem"], children: { [sel.number]: el({ text: "01" }), [sel.name]: el({ attrs: { content: "Synthetic Artist 05 - Main Groove" } }) } }),
        el({ classes: ["tlpItem", "con"], children: { [sel.number]: el({ text: "" }), [sel.name]: el({ attrs: { content: "Synthetic Artist 06 - Vocal Layer" } }) } }),
      ],
    },
  });
  const rows = extractRows(page);
  assert.equal(rows.tracks[1].number, null);
  assert.equal(rows.tracks[1].is_with, true);
  assert.equal(rows.tracks[0].is_with, false);
  assert.equal(rows.withCount, 1);
});

test("findYouTubeIds still scans JSON-LD that does not parse", () => {
  const page = el({
    children: {
      // Trailing comma: JSON.parse throws, the raw-text scan must still find the id.
      [SELECTORS.ldJson]: el({ text: '{"video": {"embedUrl": "https://www.youtube.com/embed/BrokenJson1",}}' }),
    },
  });
  assert.deepEqual(findYouTubeIds(page), ["BrokenJson1"]);
});
