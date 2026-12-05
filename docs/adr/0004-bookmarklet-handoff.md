# ADR-0004: Bookmarklet hand-off to the UI

- **Status:** accepted (2026-12-04). The three-browser spike is pending.

## Context

1001tracklists has the best timed setlists, but Boardtape must never fetch it server-side. The user's own browser exports the open tracklist page instead.

A bookmarklet runs *inside* `https://www.1001tracklists.com`, so it can't simply call a home instance:

- A `fetch` to `http://…` is blocked as mixed content.
- The page's CSP `connect-src` applies to the bookmarklet's requests too.
- Cross-origin requests to private IPs run into the browsers' local-network protections.

## Decision

**In Phase 1 the bookmarklet doesn't call the API.** The extractor (`clients/bookmarklet/src/extract.js`) is ported from the prototype: the selectors are unchanged, YouTube ID discovery is tightened (no truncated IDs; the `videoseries` and `live_stream` embed modes are skipped), and it still emits `superset.tracklist/1`. `handoff.js` then delivers the export by one of these routes:

1. **Open in Boardtape (primary).**
   - **Encoding:** the export is gzip-compressed (`CompressionStream`), then base64url-encoded.
   - **Navigation:** the bookmarklet opens `<base>/ingest#tracklist=<payload>`. A top-level navigation is not subject to `connect-src` or mixed-content blocking.
   - **Privacy:** the fragment never reaches a server log.
   - **Popup blockers:** browsers only allow `window.open` during the click's user activation, and compression is async. So `preopen()` calls `window.open('about:blank', '_blank')` **synchronously, before any `await`**. `deliver()` then sets the pre-opened tab's location once the payload is ready.
   - **Cutting the opener link:** the server sends `Cross-Origin-Opener-Policy: same-origin`. Browsers only apply COOP on HTTPS and `localhost`; there it severs the link in both directions (the 1001tracklists page's handle reports the tab as closed). On plain HTTP (`http://192.168.x.x`, `http://nas.local`) COOP is ignored, so the page keeps a handle to the tab, and the page's own scripts could navigate it (reverse tabnabbing). The UI also sets `window.opener = null` on load, but that only cuts the tab-to-opener direction.
2. **Fallback.** If the popup is blocked (`popup-blocked`), if the tab was closed in the meantime (`tab-closed`), if `CompressionStream` is missing (`no-compression`), or if the whole ingest URL exceeds `MAX_URL_CHARS` (32 000, provisional; `too-long`), the bookmarklet:
   - copies the JSON to the clipboard, using `navigator.clipboard`, or a hidden-textarea `execCommand('copy')` if that fails;
   - **downloads** `<id>.json`;
   - points any pre-opened tab that is still open at `<base>/ingest#paste=<reason>`, so the Ingest screen can explain the fallback even if the alert lands in a background tab;
   - explains in an alert which of these happened, and why.
3. **Direct `POST` (opt-in, later).** Offered only when the instance runs over HTTPS and the 1001tracklists origin is in `cors.allowed_origins`. If it fails, the bookmarklet falls back to route 1.

**Build.** `clients/bookmarklet/build.mjs` inlines the ES modules into one IIFE, bakes in the instance base URL and percent-encodes the result behind `javascript:void(…)`. `--base` is required. It is parsed with the URL API and must be an `http`/`https` origin, optionally with one trailing `/`: no credentials, path, query or fragment. (The SPA is only served at `/` for now, so a path prefix is rejected.) The origin replaces the quoted placeholder literal as a JSON string, so it can't reach code or comments. In Phase 1 the server's Settings generator does the same, with the same validation.

If anything in the hand-off throws, the bookmarklet still downloads the export and says what failed; it never fails silently. A pre-opened tab is pointed at `<base>/ingest#paste=error`, or closed if it can't be navigated, so it isn't left blank.

**Tests.** `node --test` covers:

- extraction against a fake DOM;
- that the schema ID matches the Python parser;
- the gzip/base64url round trip;
- that the tab opens synchronously before the first microtask;
- the popup-blocked, tab-closed and oversized-payload fallbacks;
- the *built* `javascript:` URL, run end to end in a `vm` sandbox;
- that the export of the fake DOM still matches `packages/server/tests/fixtures/tracklists/bookmarklet_export.json`, which a pytest loads through the server parser.

The MV3 extension (Phase 2) reuses `extract.js` and POSTs from its background worker, which isn't subject to the page's CSP.

## Consequences

- **One click in the common case,** with no CORS configuration and no API key in a bookmarklet.
- **Large tracklists may exceed URL limits,** so the fallback route must stay first-class.
- **If the page has several YouTube videos,** `prompt()` asks which one before `preopen()`. A slow answer may let the user activation expire. Whether to pre-open *before* the prompt instead is part of the spike.

## Requirements for the Phase 1 Ingest screen

Any site can link to `/ingest#tracklist=…`, so the fragment is untrusted input:

- **Confirm before importing.** Show the decoded preview and create jobs only after an explicit user action.
- **Bound decompression.** Stop inflating at the parser's `MAX_BYTES` (2 MB); a 32 000-character fragment can inflate to tens of MB.
- **Validate** against the same schema the server parser uses, and render only as text (never `dangerouslySetInnerHTML`).
- **Clear the fragment** with `history.replaceState` once read, so the export doesn't linger in (synced) browser history.
- **Explain fallbacks:** `#paste=<reason>` shows why the bookmarklet fell back.

## Phase 0 spike: three browsers

**Question.** In current Chrome, Safari and Firefox:

1. Does the synchronous `about:blank` pre-open survive popup blockers when the bookmarklet runs from the bookmarks bar?
2. Does it survive with a `prompt()` before it?
3. Does `navigator.clipboard.writeText` work, or does only the textarea fallback? In particular, does it still work in the fallback paths that run *after* the pre-open, when the page has lost focus to the new tab?
4. What fragment length is accepted end to end into the SPA, with `#tracklist=` read intact?
5. Do any CSP or extension interactions block the hand-off?
6. Over plain HTTP, where COOP is ignored, does the 1001tracklists page keep a usable handle to the tab (`closed`, `location`)? Over HTTPS, is it severed?

**Method.**

1. Build with `node clients/bookmarklet/build.mjs --base <dev instance origin>`.
2. Install the bookmarklet in each browser and run it on a real tracklist page, with no automation against 1001tracklists.
3. Force each fallback:
   - block popups;
   - feed an oversized synthetic export;
   - deny clipboard access.
4. Record the browser versions, the results, and the measured maximum fragment length.

**Pass criteria:**

- the primary route works in all three browsers, or a documented per-browser fallback does;
- `MAX_URL_CHARS` is set from the measured limits;
- the pre-open/prompt order is decided.

**Outcome:** _pending._
