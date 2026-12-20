# ADR-0004: Bookmarklet hand-off to the UI

- **Status:** accepted (2026-12-04). The three-browser spike is done (2026-12-06), and the changes made after it were rerun in Chrome 159 (2026-12-15); see the outcome and the rerun below.

## Context

1001tracklists has the best timed setlists, but Boardtape must never fetch it server-side. The user's own browser exports the open tracklist page instead.

A bookmarklet runs *inside* `https://www.1001tracklists.com`, so it can't simply call a home instance:

- A `fetch` to `http://…` is blocked as mixed content.
- The page's CSP `connect-src` applies to the bookmarklet's requests too.
- Cross-origin requests to private IPs run into the browsers' local-network protections.

## Decision

**In Phase 1 the bookmarklet doesn't call the API.** The extractor (`clients/bookmarklet/src/extract.js`) is ported from the prototype: the selectors are unchanged, YouTube ID discovery is tightened (no truncated IDs; the `videoseries` and `live_stream` embed modes are skipped), and since work package 5.1 it emits `boardtape.tracklist/1` ([ADR-0010](0010-source-neutral-tracklists-and-tags.md)), where it first emitted `superset.tracklist/1`. `handoff.js` then delivers the export by one of these routes:

1. **Open in Boardtape (primary).**
   - **Encoding:** the export is gzip-compressed (`CompressionStream`), then base64url-encoded.
   - **Navigation:** the bookmarklet opens `<base>/ingest#tracklist=<payload>`. A top-level navigation is not subject to `connect-src` or mixed-content blocking.
   - **Privacy:** the fragment never reaches a server log.
   - **Popup blockers:** browsers only allow `window.open` during the click's user activation, and compression is async. So `preopen()` calls `window.open('about:blank', '_blank')` **synchronously, before any `await`**. `deliver()` then sets the pre-opened tab's location once the payload is ready.
   - **Cutting the opener link:** the server sends `Cross-Origin-Opener-Policy: same-origin`. Browsers only apply COOP on HTTPS and `localhost`. On `localhost` the spike saw it sever the link (the 1001tracklists page's handle reports the tab as closed); HTTPS should behave the same, but wasn't tested. On plain HTTP (`http://192.168.x.x`, `http://nas.local`) COOP is ignored, so the page keeps a handle to the tab. The UI therefore sets `window.opener = null` from a tiny classic script, `web/public/cut-opener.js`, which is the first script in `<head>` and runs before the app bundle does (the bundle is a deferred module; it may download in parallel). The server serves it with `Cache-Control: no-cache`, and answers a missing `.js` with a 404 rather than the SPA page; the wheel check and the image smoke test fail without it. In the spike, the opener could no longer navigate the tab (reverse tabnabbing) in all three browsers once a stand-in Ingest page had run this line. A one-off control in Chrome (not part of the harness) pointed to the line as the cause; in Safari and Firefox that is inferred. What it can't stop: the handle's `closed` stays readable, and until the line has run the tab can still be navigated, first as `about:blank`, then while the Ingest page's HTML loads and while `cut-opener.js` is fetched (served `no-cache`, so every load revalidates it: one round trip, traded for getting fixes to browsers after a release). Without a built UI the server's bare placeholder page has no script, so over plain HTTP it never cuts the link.
2. **Fallback.** If the popup is blocked (`popup-blocked`), if the tab was closed in the meantime (`tab-closed`), if `CompressionStream` is missing (`no-compression`), or if the whole ingest URL exceeds `MAX_URL_CHARS` (200 000, the largest hand-off the spike verified end to end; `too-long`), the bookmarklet:
   - **downloads** `<id>.json` first: the fallback that worked in every case the spike reached;
   - then tries to copy the JSON to the clipboard, using `navigator.clipboard`, or a hidden-textarea `execCommand('copy')` if that fails, and waits at most 3 s for it (`COPY_TIMEOUT_MS`), so a permission prompt left unanswered holds nothing back. The spike found the copy is best-effort only: once a tab has been pre-opened, every browser refuses both;
   - points any pre-opened tab that is still open at `<base>/ingest#paste=<reason>`, so the Ingest screen can explain the fallback even if the alert lands in a background tab;
   - explains in an alert why it fell back, what was actually saved (the file, the clipboard, or both), and the Ingest screen's address. If the download fails and the copy works, it says only the clipboard has the export; if neither works, the hand-off counts as failed (below).
3. **Direct `POST` (opt-in, later).** Offered only when the instance runs over HTTPS and the 1001tracklists origin is in `cors.allowed_origins`. If it fails, the bookmarklet falls back to route 1.

**Build.** `clients/bookmarklet/build.mjs` inlines the ES modules into one IIFE, bakes in the instance base URL and percent-encodes the result behind `javascript:void(…)`. `--base` is required. It is parsed with the URL API and must be an `http`/`https` origin, optionally with one trailing `/`: no credentials, path, query or fragment. (The SPA is only served at `/` for now, so a path prefix is rejected.) The origin replaces the quoted placeholder literal as a JSON string, so it can't reach code or comments. In Phase 1 the server's Settings generator does the same, with the same validation.

If anything in the hand-off throws, the bookmarklet still tries to download the export, and its alert says what failed and whether the file was saved; it never fails silently. A pre-opened tab is pointed at `<base>/ingest#paste=error`, or closed if it can't be navigated, so it isn't left blank.

**Tests.** `node --test` covers:

- extraction against a fake DOM;
- that the schema ID matches the Python parser;
- the gzip/base64url round trip;
- that the tab opens synchronously before the first microtask;
- the popup-blocked, tab-closed and oversized-payload fallbacks;
- a failed download, a clipboard copy that never answers, and a tab that refuses navigation (closed, never left blank);
- the suppressed-prompt timing, with a clock that moves only while the prompt is open, and the default clocks when the page has broken `performance` or `Date.now`;
- the *built* `javascript:` URL, run end to end in a `vm` sandbox;
- that the export of the fake DOM still matches `packages/server/tests/fixtures/tracklists/bookmarklet_export.json`, which a pytest loads through the server parser.

The MV3 extension (Phase 2) reuses `extract.js` and POSTs from its background worker, which isn't subject to the page's CSP.

## Consequences

- **One click in the common case,** with no CORS configuration and no API key in a bookmarklet.
- **Large tracklists may exceed URL limits,** so the fallback route must stay first-class.
- **If the page has several YouTube videos,** `prompt()` asks which one before `preopen()`. The spike kept that order: pre-opening first loses the export in Chrome. A slow answer lets the user activation expire in Chrome and Firefox, and the export then falls back to a download. Answers within 1 s were fine, but in Chrome 159 an answer after 5 s was already too late, which is well within an ordinary user's reading time.

## Requirements for the Phase 1 Ingest screen

Any site can link to `/ingest#tracklist=…`, so the fragment is untrusted input:

- **Confirm before importing.** Show the decoded preview and create jobs only after an explicit user action.
- **Bound decompression.** Stop inflating at the parser's `MAX_BYTES` (2 MiB); a 200 000-character fragment (about 150 kB of gzip) can inflate to over 100 MB.
- **Validate** against the same schema the server parser uses, and render only as text (never `dangerouslySetInnerHTML`).
- **Clear the fragment** with `history.replaceState` once read, so the export doesn't linger in (synced) browser history.
- **Explain fallbacks:** `#paste=<reason>` shows why the bookmarklet fell back. Point the user at the **downloaded file** first (drop or pick it); a paste box is secondary, since the clipboard copy fails after the pre-open.
- **Cut the opener first.** Keep `<script src="/cut-opener.js">` as the first script in `index.html`'s `<head>`, classic (not a module, so not deferred), so it runs before the bundle runs (see *Cutting the opener link*). `web/src/cut-opener.test.ts` checks this.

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

**Outcome (2026-12-06): pass.** The primary route works in all three browsers. The download worked in every case that reached it. `MAX_URL_CHARS` is now 200 000, and the prompt stays before the pre-open. Not everything was met as written: `MAX_URL_CHARS` is the size tested, not a measured limit (see *Decisions*); Method step 3's denied clipboard wasn't run; and the variants were built by the harness, not with `build.mjs --base`. The bookmarklet changes made after the spike (download before copy, the copy timeout, closing a tab that won't navigate, the suppressed-prompt alert, the alert wording) and the UI's `<head>` script are covered by unit tests, and were rerun by hand in Chrome 159 only (see *Rerun*).

*Setup.* Chrome 158.0.8127.108, Safari 27.2 and Firefox 161.0.1 on macOS, each running the bookmarklet from its bookmarks bar on a real tracklist page (25 rows), clicked by hand.
- **Harness.** `scripts/spikes/bookmarklet_browsers.mjs` serves an install page of spike variants of the bookmarklet. The harness bundles them from the real sources (`bundle()` from `build.mjs`, rather than `build.mjs --base` as the Method says), with a probe that reports activation, clipboard and handle state in a box on the page. The harness also serves a stand-in `/ingest` page with the production security headers. That page decodes the fragment, checks the schema, sets `window.opener = null` and logs only lengths and counts. A `/selftest` page tries the fallback copy with a synthetic export on a local page; none of the results here come from it.
- **Two bases.** The instance was reached over plain HTTP on the LAN (`http://192.168.x.x:8765`, where COOP is ignored) and over `http://localhost:8765` (a secure context, where COOP applies).
- **Ladder.** A local ladder page measured the fragment limit with synthetic payloads. It pre-opened a tab, doubled the fragment length from 16 384, and then bisected.
- **Extensions.** Chrome had six extensions enabled, none of them ad, content or script blockers. Safari had none. Firefox was a fresh install with only its default plugins.

| | Chrome 158 | Safari 27.2 | Firefox 161 |
|---|---|---|---|
| **Q1** Pre-open from the bookmarks bar | Opens | Opens | Opens |
| **Q2** Prompt, then pre-open, quick answer (< 1 s) | Opens | Opens | Opens |
| **Q2** Prompt, then pre-open, slow answer (15–24 s) | Activation expired, so `popup-blocked`, and the export was downloaded | **Still opens** (Pop-up Windows set to "Block and Notify") | Activation expired, so `popup-blocked`, and the export was downloaded |
| **Q2** Pre-open, then prompt | **Export lost:** `prompt()` in the now-background page returns `null` at once, which reads as Cancel | Opens; the prompt waits in the original tab | Opens, even after a 35 s answer |
| **Q3** Clipboard after the pre-open (`too-long`) | Both refused ("Document is not focused") | Both refused (`NotAllowedError`) | Both refused (no user activation) |
| **Q3** Clipboard without a tab (`popup-blocked` after a slow prompt) | `writeText` worked after a permission prompt | Not run | Both refused (no user activation) |
| **Q3** Download | Works | Works | Works |
| **Q4** Longest fragment read intact | 2 093 056 (2 093 124-character URL) | 2 093 056 (2 093 129-character URL) | 1 046 528 (1 046 601-character URL) |
| **Q4** First length that failed | 2 097 152: the tab stayed on `about:blank#blocked` | 2 097 152: the navigation was silently ignored | 1 048 576: never arrived |
| **Q5** CSP or extensions | No interference | No interference | No interference |
| **Q6** Handle over HTTP, after the UI loads | `closed: false`; navigating it fails (reading `location` throws, as for any cross-origin tab) | Same as Chrome | Same as Chrome |
| **Q6** Handle on `localhost` (COOP applies; HTTPS not tested) | `closed: true` within 3 s | `closed: true` within 3 s | `closed: true` within 3 s |

A 200 000-character padded export (about 203 000-character URL) opened intact in all three. The page's CSP didn't block the `javascript:` bookmarklet in any browser.

**Rerun (2026-12-15): Chrome 159 only.** After the changes made since the spike, the variants were run by hand from the plain-HTTP base, on a real tracklist page (12 rows). Safari and Firefox weren't rerun: nothing in those changes is engine-specific, but their dialog and clipboard behaviour wasn't observed again.

- **BT open:** opened, and the tab stayed open. The probe's navigation through the handle was refused, as in Q6.
- **BT fallback** (forced `too-long`): downloaded. The copy was refused at once ("Document is not focused"), with no permission prompt, so the copy timeout wasn't needed. The tab moved to the Ingest screen.
- **BT blocked:** the file downloaded and the copy worked. The alert read as designed: "…It is on your clipboard, and it was downloaded as `<id>`.json. Paste it, or drop the file, on the Ingest screen at `<base>`/ingest."
- **BT prompt>open:** Cancel after 1.1 s did nothing, with no suppressed-prompt alert. OK after 0.9 s opened the tab. OK after **5.0 s** found the activation already expired: `popup-blocked`, then download and copy.
- **Downloads:** with Chrome's "Ask where to save each file" turned on, the download opens a Save dialog.

A separate automated check in the same Chrome ran the real server and UI over plain HTTP, opened from a synthetic page on `localhost` (never 1001tracklists). `cut-opener.js` loaded first and was revalidated (304). The opener's navigation of the Ingest tab threw `SecurityError` and never reached the server, while the same navigation of a Boardtape page without the script (`/licenses.md`) went through.

**Decisions.**

- **`MAX_URL_CHARS` = 200 000.** That is the size tested, not a limit the spike found: the one large export sent through the real bookmarklet, from 1001tracklists to a new tab, which arrived intact in all three browsers (BT big, about 203 000 characters). Nothing between that and the ladder's limits went through the bookmarklet. The engines accept far more: Firefox, the lowest, read a 1 046 601-character URL intact and lost a 1 048 649-character one. But those figures come from the ladder, which navigated a tab from the instance's own origin, and a URL over the limit fails without any error the bookmarklet can see: Chrome lands on `about:blank#blocked`, Safari ignores the navigation, and `deliver()` reports success. A budget that is too high therefore loses the export silently, while one that is too low only costs a download. A real 25-row export is about 1 750 characters, so the `too-long` fallback is for pathological pages, not ordinary ones.
- **The prompt stays before the pre-open.** Pre-opening first is more forgiving in Safari and Firefox, but Chrome suppresses the prompt and the export is lost without a word. Prompting first costs only a download when the answer is slow. When Firefox suppresses the prompt, either order loses the video ID: the bookmarklet then exports with no recording, and the Ingest screen asks for the performance (see the caveats).
- **The download is the real fallback.** The bookmarklet now starts it before the clipboard copy and gives the copy at most 3 s. The copy stays a best-effort extra: Chrome can hold it on a permission prompt, and no message or screen may rely on it after a pre-open. Not run: Safari's case without a tab, and a denied clipboard permission.
- **The opener can't navigate the tab once the UI cuts it.** Over HTTP, `navigate()` on the handle failed in all three browsers once the stand-in UI had set `window.opener = null`. A one-off control in Chrome 158, with two HTTP origins and no COOP, pointed to the cause: the opener could navigate the tab without that line, and got `SecurityError` with it. That control is not part of the harness, so it can't be rerun from the repo. The reverse-tabnabbing risk over HTTP is therefore limited to the moment before the cut runs. The stand-in ran it as its first statement. The real UI runs it from a classic script in `<head>` (it used to run only after the whole app bundle had loaded), so the window also covers the Ingest page's HTML and that small script loading, while the tab already shows the instance's own `/ingest` page.

**Caveats, for Phase 1.**

- **Firefox can suppress dialogs for a tab** (after several in a row). `prompt()` then returns `null` in 0 ms with no dialog, which would read as a cancel. Opening the page in a new tab cleared it. The bookmarklet treats a `null` that comes back in under 100 ms, by both the wall clock and `performance.now()` when the page left it working, as suppressed, not cancelled, and exports the tracklist with no recording (`"media": []`), delivered as for an empty answer; the Ingest screen then asks which performance it is for (PRD-0001 ING-9). A slower `null` is a cancel and exports nothing. If the new tab is blocked too, the fallback's alert is most likely suppressed, since Firefox's suppression covers all of a tab's dialogs (not tested), but the download still starts.
- **The downloaded file can be refused while the link works.** The link carries compact JSON and the file is indented, and nothing in the bookmarklet checks the parser's limits (2 MiB, 1 000 rows, 1 000 characters per field). A pathological page can therefore produce a link that opens but an export the parser refuses, or a file over 2 MiB from an export whose link fit. The Ingest screen must explain those refusals plainly.
- **When the activation has expired** (`popup-blocked` after a slow prompt: answers within 1 s kept the activation; in Chrome 159 an answer after 5 s lost it, and in the spike answers of 15–24 s lost it in Chrome and Firefox; the exact cutoff wasn't measured), the alert should say so and suggest clicking the bookmarklet again. For a user, that is quicker than handling a downloaded file.
- **The fallback alert's "w/" count is jargon.** It should say "played with" in plain words. The alert's lowercase "it was downloaded" when nothing was copied is fixed, and the alert now gives the Ingest screen's address.
- **The bookmarklet can't see a cancelled Save dialog.** With a browser set to ask where to save each file, it reports the download whether or not the user saves. The clipboard (when the copy worked) and the Ingest screen's paste box are what's left if they cancel.
- **No ad or script blockers were installed** in any browser, and this was run on macOS only. Retest if users report a blank tab.
- **Safari's tolerance of a slow prompt is observed behaviour, not a guarantee.** Don't rely on it.
