# Spike: serving inside Home Assistant

- **Date:** 2026-12-16
- **Issue:** [#19](https://github.com/Boardtape/boardtape/issues/19), work package 0.8 of the [Phase 1 implementation plan](../plans/phase1-implementation-plan.md#m0-decisions-and-hygiene)
- **Informs:** work package 0.9, ADR-0023 ([#20](https://github.com/Boardtape/boardtape/issues/20)); PRD-0001 [HA-7, HA-8, HA-9, HA-11, HA-12 and SEC-1](../prd/0001-phase1-v0.1.md#12-home-assistant-app), [PD-11 and PD-12](../prd/0001-phase1-v0.1.md#62-decisions-made-here); [ADR-0004](../adr/0004-bookmarklet-handoff.md) and the framing rule in [SECURITY.md](../../SECURITY.md#what-protects-an-instance-today)
- **Tested against:** Home Assistant OS 18.4, Core 2026.12.2 (frontend 20261125.5) and Supervisor 2026.12.2 on the stable channel, in the disposable [dev VM](../development/home-assistant-dev-vm.md), reached through an SSH tunnel at `http://127.0.0.1:8124`. Chrome 159 on macOS, and the Claude desktop app's built-in browser (Chromium 156). The Ingress code of Core 2026.12.2 (`components/hassio/ingress.py`, `components/http/headers.py`), Supervisor 2026.12.2 (`api/ingress.py`, `ingress.py`) and the frontend 20261125.5 (`panels/app/ha-panel-app.ts`, `data/hassio/ingress.ts`) was read alongside.

## Question

Boardtape's Home Assistant app shows its UI inside Home Assistant's own page, through Ingress. Before ADR-0023 decides how, issue #19 asks, for a test app that serves a page and a live event stream under the Ingress path:

1. What does the app receive: which path, which headers, and who the user is?
2. How do framing and cookies behave?
3. Does a live event stream (server-sent events) work through Ingress?
4. Can a top-level link from another site, such as the bookmarklet's, reach a page inside Home Assistant with its URL fragment intact?

## Pass criteria

1. **Event stream.** Events sent one second apart arrive one second apart, each less than a second behind its send time, and a stream left idle survives or fails in a way a client can see.
2. **Identity.** From what each request carries, the app can tell who the Home Assistant user is and whether they are an administrator, and can tell a request that came through Ingress from one that did not.
3. **Framing.** There is a response header policy that lets Home Assistant's page frame the app, and that is not the policy a standalone install sends.
4. **Fragment.** A link opened from another site, the way ADR-0004's bookmarklet opens its tab, reaches the app inside Home Assistant's page, and the app can read a 200 000-character `#tracklist=` fragment intact and remove it from the address bar.

The rest (path, headers, cookies, reloads, opener) has no criterion: it records what Home Assistant does, for ADR-0023.

## Method

1. **The test app.** [`scripts/spikes/ha_ingress_app/`](../../scripts/spikes/ha_ingress_app/) is a local Home Assistant app: a standard-library Python server on the Ingress port 8099, built from the same pinned Python image as Boardtape's own. It has `panel_admin: true`, as PD-12 asks of Boardtape. Its page reports what it can see of its surroundings; `/events` sends a server-sent event every *n* seconds; `/probe` echoes a request; `/cookie` sets one cookie per `Path` and `SameSite` variant; `/redirect` answers with a relative, root-absolute or prefixed `Location`; `/frame-check` is framed by the page with each of four header policies (below). It records every request, with cookie values replaced by their length. It was installed by copying its folder into `/local_apps` on the dev VM.
2. **Another site.** [`scripts/spikes/ha_ingress_launcher.py`](../../scripts/spikes/ha_ingress_launcher.py) serves a page at `http://localhost:8765`, a different site from `http://127.0.0.1:8124`. It opens a Home Assistant address with `#tracklist=v1.<length>.<checksum>.<synthetic data>`, either as a plain link or as `handoff.js` does: a tab pre-opened on `about:blank`, then pointed at the address after an `await`. The test app checks the length and the checksum. The launcher then shows what it can still see of the tab, and tries to navigate it.
3. **Users.** The dev VM's owner, an administrator, and a second user created for the spike, *Spike Viewer* (`spike-viewer`), who is not an administrator.
4. **The browsers.** Everything ran in Chrome 159, driven by an agent, while signed in as the owner. Signing in from a link, signing out, and the second user ran in the desktop app's built-in browser, which keeps its own cookies; a person typed the passwords.
5. **A forged request.** From the Terminal & SSH app, `curl` called the test app's container address directly, with `X-Remote-User-*` and `X-Ingress-Path` headers of its own.

## Outcome

| Criterion | Result |
|---|---|
| 1. Event stream | **Pass, with a caveat.** Events arrive live, at most 85 ms behind, and idle streams survive the proxies. But Home Assistant's page aborts the app's streams after its tab has been hidden for five minutes, and an `EventSource` does not reconnect by itself after that ([The event stream](#the-event-stream)). |
| 2. Identity | **Pass.** Every request through Ingress names the user and their groups (`system-admin` for an administrator), set by the Supervisor, which discards any copy the browser sends. Only the peer address, `172.30.32.2`, tells an Ingress request from a forged one. But the identity is that of whoever opened the Ingress session, and it outlives signing out of Home Assistant. |
| 3. Framing | **Pass.** `frame-ancestors 'self'` works, because the frame is on Home Assistant's own origin. Boardtape's current `frame-ancestors 'none'` blocks it. Home Assistant overwrites any `X-Frame-Options` with `SAMEORIGIN`. |
| 4. Fragment | **Pass when signed in.** A 200 000-character fragment arrived intact through Home Assistant's page and could be cleared. **When signed out, it is lost**: Home Assistant's sign-in keeps the path and drops the fragment. A direct link to the Ingress address from another site is refused. |

Three findings matter beyond the criteria:

- **Boardtape inside Home Assistant is on Home Assistant's origin.** The frame and Home Assistant's page are same-origin, so the app's scripts can reach the user's Home Assistant tokens, and every other Ingress app, and Home Assistant itself, can script Boardtape's frame and call its API with the same credentials and the same `Origin`.
- **The opener link is not cut.** Home Assistant sends no `Cross-Origin-Opener-Policy`, so the page that opened the tab could navigate it away, until the app set `window.top.opener = null` from inside its frame, which stopped it.
- **Signing out does not end access at once.** An Ingress session stays valid for 15 minutes after its last request, whoever is signed in to Home Assistant in that browser by then.

## What the app receives

### Path and query

Home Assistant serves the app under `/api/hassio_ingress/<token>/`. The app receives the rest of the path, from its own root. Seen by the app, for a page request through the panel:

```
GET / HTTP/1.1
Host: 127.0.0.1:8124
Sec-Fetch-Site: same-origin
Sec-Fetch-Mode: navigate
Sec-Fetch-Dest: iframe
Referer: http://127.0.0.1:8124/local_boardtape_ingress_spike
Cookie: ingress_session=<128 hex characters>
X-Hass-Source: core.ingress
X-Ingress-Path: /api/hassio_ingress/<token>
X-Forwarded-Prefix: /api/hassio_ingress/<token>
X-Forwarded-For: 192.168.150.1
X-Forwarded-Host: 127.0.0.1:8124
X-Forwarded-Proto: http
X-Remote-User-Id: <32 hex characters>
X-Remote-User-Name: dev
X-Remote-User-Display-Name: HA Dev
X-Remote-User-Groups: system-admin
```

with the browser's own `User-Agent`, `Accept`, `Accept-Language`, `Accept-Encoding` and client hints, from the peer `172.30.32.2`.

- **The token** in the prefix belongs to the app, not to a session or a user: it was the same in both browsers, for both users, and across sign-ins. It was not checked whether it changes when the app is reinstalled.
- **`Host`, `Origin` and `X-Forwarded-Host`** are the browser's: the name and port the user reached Home Assistant by. A JSON `POST` from the page arrived with `Origin: http://127.0.0.1:8124` and `Sec-Fetch-Site: same-origin`.
- **An encoded slash in the path is decoded.** `/screen/a%20b/c%2Fd` arrived as `/screen/a%20b/c/d`.
- **The query is re-encoded.** `space=a%20b&enc=%2Fslash` arrived as `space=a+b&enc=%2Fslash`.
- **Request bodies** arrive whole. The Supervisor reads a `POST` body completely before forwarding it unless the app sets `ingress_stream: true` (from the source; not tested).

### Headers a browser can and cannot set

The page sent each of these headers on a request of its own, through Ingress:

| Header sent by the browser | What the app received |
|---|---|
| `X-Remote-User-Name: forged-name` | `dev`: the Supervisor sets the user headers after copying the request's, so a browser's copy is replaced |
| `X-Remote-User-Groups: system-admin` | the session user's real groups |
| `X-Ingress-Path: /forged/path` | the real prefix |
| `X-Hass-Source: forged` | `core.ingress` |
| `X-Forwarded-For: 203.0.113.7` | nothing: Home Assistant answered `400 Bad Request` |
| `X-Forwarded-Host: forged.example` | `forged.example`, unchanged |

### A request that does not come through Ingress

From the Terminal & SSH app, a request to the test app's own address on the internal network, `http://172.30.33.1:8099/probe`, with forged `X-Remote-User-Id`, `X-Remote-User-Name`, `X-Remote-User-Groups` and `X-Ingress-Path`, reached the app with every forged header as sent. Its peer address was `172.30.33.0`. **Nothing but the peer address distinguishes it** from a real Ingress request, which always came from `172.30.32.2`, the address Home Assistant's documentation tells apps to accept and no other. The test app has no published port, so this was reachable from other apps' containers only, not from the network.

## Framing

Home Assistant's page shows the app in an `<iframe>` with `src="/api/hassio_ingress/<token>/"` and no `sandbox` or `allow` attribute. The frame is on Home Assistant's own origin.

The test page framed `/frame-check` with four sets of response headers:

| Headers sent by the app | Framed inside Home Assistant |
|---|---|
| Boardtape's today: CSP `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy: same-origin` | **Blocked** |
| CSP `frame-ancestors 'self'`, no `X-Frame-Options` | Loads |
| CSP `frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN` | Loads |
| Neither | Loads |

- **Home Assistant rewrites three response headers.** Every response through Ingress reached the browser with `X-Frame-Options: SAMEORIGIN`, whatever the app sent, `DENY` or nothing, and with `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff` and an empty `Server`. Core's `http` middleware adds these to all its responses; an administrator can turn the `X-Frame-Options` one off with `http: use_x_frame_options: false`, and then the app's own value reaches the browser (from the source; not tested).
- **The CSP passes through unchanged,** and `frame-ancestors` is what decided each case above. `'none'` blocks the frame even though `X-Frame-Options: SAMEORIGIN` alone would allow it.
- **The app can also be opened on its own,** outside Home Assistant's page, at `/api/hassio_ingress/<token>/` by a same-site navigation: a typed address or a reload.

### Same origin

Because the frame is same-origin with Home Assistant's page, the app's script could:

- read and change `window.top.location`, and `window.top.history`;
- read Home Assistant's theme: dark mode, the theme name and its colour variables (`--primary-color` and so on), and whether the user is an administrator, from the page's `hass` object;
- read that Home Assistant's tokens are present in `window.top.localStorage` (the spike checked their presence only and never read them).

It follows, though the spike did not exercise it, that a script injected into Boardtape's UI could act as the signed-in Home Assistant user, and that Home Assistant's page and every other Ingress app's page, being on the same origin, can script Boardtape's frame and send requests to Boardtape's API with the user's Ingress cookie, an `Origin` of Home Assistant's own and `Sec-Fetch-Site: same-origin`. Boardtape's cross-site request guard cannot tell those apart from Boardtape's own UI.

## Cookies and sessions

- **The Ingress cookie.** Home Assistant's frontend creates an Ingress session over its WebSocket and sets `ingress_session=<token>; path=/api/hassio_ingress/; SameSite=Strict` from JavaScript (`Secure` on HTTPS only), so it is not `HttpOnly`: the app's own script saw it in `document.cookie`. There is one such cookie per browser, for every app; in the Supervisor's source a session is not tied to the app it was created for. Every request through Ingress forwarded it to the app.
- **Cookies the app sets pass through,** both ways. A cookie the app set with `Path=/` was stored for all of Home Assistant's origin: it reached the app again, was visible in Home Assistant's own page, and is sent with every request to Home Assistant and to every other app. A cookie with `Path=/api/hassio_ingress/<token>/`, or with no `Path` on a response at that level, stays with the app. `SameSite=Strict` and `Lax` cookies both came back on the app's own requests.
- **Session lifetime.** A session is valid for 15 minutes after its last request, and every request through it extends it (Supervisor source: `timedelta(minutes=15)`). While the panel is open, Home Assistant's frontend also renews it every 60 seconds over its WebSocket, and at once when the tab becomes visible again, replacing it with a new session if it has expired (frontend source).

## Identity and signing out

- **Administrators only.** For the non-administrator *Spike Viewer*, the panel was not in the sidebar, its address (`/local_boardtape_ingress_spike`) went to the overview, and the general address `/app/local_boardtape_ingress_spike` showed "You do not have permission to open this app." Asking for an Ingress session, or for the app's Ingress information, returned `Unauthorized`. In the Supervisor's source, a request through an Ingress session whose user is not an administrator is also refused (`403`) when the app has `panel_admin: true`.
- **Who the request is from** is whoever opened the Ingress session, resolved by the Supervisor from Home Assistant's user list.
- **Signing out of Home Assistant does not end the session.** In the built-in browser, signed in as the owner, the test app was open in a second tab. After signing out:
  - the second tab's event stream kept running;
  - a new request from that browser reached the app as `dev`, with `X-Remote-User-Groups: system-admin`;
  - after *Spike Viewer* signed in on the same browser, the leftover cookie still reached the app as `dev`, an administrator, although *Spike Viewer* could not open the app.
- **Expiry.** The leftover session, set aside and left unused, was still accepted 14 min 26 s after its last request (which extended it again) and refused with `401` 16 min 4 s after it. **A stream opened before signing out is not checked again:** the second tab's one-second stream was still live 36 minutes after it opened, 35 minutes after signing out and well after its session had expired.

## The event stream

- **It is live.** Through Home Assistant's page, with one event a second, the first event arrived 31 ms after the stream opened, and over 12 events none was more than 71 ms later than the server's own spacing (85 ms in a later run). Events 45 seconds apart arrived 44.9 to 45.1 s apart.
- **Why it is not buffered.** Core does not compress `text/event-stream` (`should_compress`), and both Core and the Supervisor pass a response without a `Content-Length` on chunk by chunk; the Supervisor adds `X-Accel-Buffering: no`. A response with a `Content-Length` under about 4 MB is read whole before it is sent on.
- **Idle streams survive the proxies.** Opened on the app's Ingress address on its own, outside Home Assistant's page, streams with 45, 300 and 600 seconds between events stayed open for 13 minutes, the 600-second gap included, with the tab mostly in the background.
- **Home Assistant's page stops them after five minutes in the background.** Inside Home Assistant's page, every stream the app had open, `EventSource` or `fetch`, failed with a network error five minutes after the tab was hidden. In the second run, which logged visibility, the tab was hidden at 01:09:23 UTC and the streams failed at 01:14:23; in the first, both streams failed together at 01:00:29, after the tab had been in the background for a few minutes. The cause is in the frontend's source: after five minutes hidden it calls `window.stop()` to close its own connection, and that aborts every load in the page, the app's frame included. **An `EventSource` stopped this way is closed for good:** its `readyState` was `2` and it did not reconnect, also after the tab was visible again, although a new request to the app then succeeded (`200`). The server learns of it only when its next write fails. The frontend skips it when its `suspendWhenHidden` setting is off, which is a per-user profile setting; an app cannot count on that.
- **Closing.** The app learns that a stream was closed only when its next write fails. A stream for a user who has signed out continues until the client goes away.

WebSockets also pass through Ingress, in the source; Boardtape has them turned off, and they were not tested.

## Paths, links and reloads

| From the app's page | Where it went |
|---|---|
| Link to `screen/b` (relative) | `/api/hassio_ingress/<token>/screen/b`, inside the frame |
| Link to `/api/hassio_ingress/<token>/screen/b` (prefixed) | the same |
| Link to `/screen/b` (root-absolute) | `/screen/b` on Home Assistant itself: Home Assistant's own interface, inside the frame |
| `302` to `screen/redirected` or to the prefixed address | stayed inside the app |
| `302` to `/screen/redirected` | left the app, as the root-absolute link did. The `Location` header is passed on unchanged. |

- **Reloading always opens the app's root.** The frame's `src` is always the root of the Ingress address, whatever screen the app was on.
- **Home Assistant tells the app the rest of the address.** Its panel accepts any path below it: `/local_boardtape_ingress_spike/screen/c` opened the panel. An app that posts `{type: "home-assistant/subscribe-properties"}` to its parent receives `{type: "home-assistant/properties", narrow, route: {prefix: "/local_boardtape_ingress_spike", path: "/screen/c"}}`, and again when the route or the width changes. An app that posts `{type: "home-assistant/navigate", path}` changes Home Assistant's address without reloading the frame. Together these let the app keep its screen in Home Assistant's address and restore it after a reload or from a link.
- **Two addresses open the panel:** the app's own, `/<slug>`, which the sidebar uses, and the general `/app/<slug>`. For a local app the slug is `local_<slug>`; for an app from a repository it starts with a hash of the repository's address (the Music Assistant app's is `d5369777_music_assistant`).
- **Narrow layouts** were not tested: Chrome's window could not be resized, and the built-in browser was signed in as the non-administrator. `narrow` was `false` at desktop width.

## Reaching a page inside Home Assistant from another site

From the launcher at `http://localhost:8765`, signed in to Home Assistant in Chrome:

| Opened | Payload | Result |
|---|---|---|
| Pre-opened tab, then `/local_boardtape_ingress_spike#tracklist=…` | 200 000 characters | The app read `window.top.location.hash` intact, cleared it with `window.top.history.replaceState`, and Home Assistant did not put it back |
| Link, `/app/local_boardtape_ingress_spike#tracklist=…` | 2 000 | Intact, cleared |
| Link, `/local_boardtape_ingress_spike/ingest#tracklist=…` | 2 000 | Intact, cleared; the app received the route `/ingest` |
| Link, `/api/hassio_ingress/<token>/ingest#tracklist=…` | 2 000 | **`401 Unauthorized`**: a navigation from another site does not carry a `SameSite=Strict` cookie. A reload of that tab, which is then same-site, opened the app on its own, outside Home Assistant's page, with the fragment intact |

**Signed out,** in the built-in browser, opening `/local_boardtape_ingress_spike/ingest#tracklist=…` went to Home Assistant's sign-in page. Its `redirect_uri` carried the path but not the fragment, and nothing in the page's storage held it. After signing in, Home Assistant opened `/local_boardtape_ingress_spike/ingest` with no fragment: the export was lost. This was opened by navigating the tab directly, not from the launcher, because the built-in browser blocks pop-ups that an agent opens. Since the fragment is lost in the sign-in redirect itself, the same is expected from another site; that is an inference.

### The opener

The page that opened the tab keeps a handle to it. Home Assistant sends no `Cross-Origin-Opener-Policy`, and the app's own is ignored because it is in a frame. In Chrome, on `127.0.0.1` (a secure context):

- **Without a cut,** the launcher navigated the Home Assistant tab to a page of its own (`/tabnabbed`): reverse tabnabbing.
- **After the app set `window.top.opener = null`** from inside its frame, the launcher's navigation threw `SecurityError` and the tab stayed. Reading the handle's `closed` still worked.
- **The exposure.** On a warm cache, the app's frame document started 221 ms after the tab's navigation to Home Assistant began, and its first script ran 3 ms later. Until then, and while the tab is still `about:blank`, the opener can navigate the tab. A cold load, a sign-in, or a slow device lengthens this.

The bookmarklet's build today accepts only an origin as its base, with no path (ADR-0004); a panel address has one.

## Not covered

- **Safari, Firefox**, mobile browsers, and the Home Assistant Companion apps for iOS and Android, which show Home Assistant in a web view. Only Chromium-based browsers ran: Chrome 159 and the built-in browser (Chromium 156).
- **HTTPS**, including Home Assistant Cloud remote access, and **plain HTTP on a name other than loopback**, such as `http://homeassistant.local:8123`. The tunnel's `127.0.0.1` is a secure context, so cookies, the opener and Cross-Origin-Opener-Policy may behave differently on plain HTTP.
- An app with `panel_admin: false`, a non-administrator's Ingress session (Home Assistant refused to create one), and the `ingress_stream` option.
- Narrow (phone) widths; the `narrow` property was seen only at desktop width.
- Whether the Ingress token changes when the app is reinstalled, or across a restart of the host.
- The bookmarklet itself (its build refuses a base with a path) and 1001tracklists: the launcher stood in for both, with synthetic data.
- WebSockets, request bodies over 1 MiB, responses over 4 MB, and HA-10's separate port.
- Arm64.

## Consequences

For ADR-0023, from what was observed:

- **The prefix comes with every request.** `X-Ingress-Path` (or `X-Forwarded-Prefix`) is the prefix, fixed for the app. The UI must build every URL from it or relative to it: a root-absolute link or redirect leaves the app. Identifiers in paths must not rely on an encoded slash.
- **Trust only `172.30.32.2`.** The user headers and `X-Ingress-Path` are meaningful only from that peer; any other container can forge them. `X-Forwarded-Host` is never trustworthy. `Host` is whatever name the user reached Home Assistant by, so the host check cannot list it in advance.
- **`frame-ancestors 'self'` inside Home Assistant, `'none'` standalone.** `X-Frame-Options` cannot express the difference, and Home Assistant overwrites it anyway.
- **`X-Remote-User-Groups` containing `system-admin` identifies an administrator** (PD-12). Home Assistant and the Supervisor already refuse a non-administrator for an app with `panel_admin: true`; Boardtape checking the header as well costs little.
- **Cookies must be scoped to the prefix**, or they land on all of Home Assistant.
- **The fragment is reachable through `window.top`.** The Ingest screen must read and clear `window.top.location.hash`, not its own, and the opener cut must set `window.top.opener = null`, first, from the frame.
- **The event stream works through Ingress, but the Activity screen must reconnect it itself** when Home Assistant's page has aborted it: an `EventSource` in `readyState` 2, at the latest when the tab becomes visible again, then catch up on what it missed (HA-7's live Activity updates).

## What 0.9 needs to decide

1. **How Boardtape knows it is inside Home Assistant,** and what changes when it is: from the peer address and headers of each request, from a setting the app sets, or both. That decides which requests get the Home Assistant sign-in (HA-9) and which framing policy.
2. **The path prefix:** whether the server takes it per request from `X-Ingress-Path` or from configuration, how the built UI's asset and API URLs follow it (relative URLs, a `<base>`, or a prefix injected at serve time), and how screens map to Home Assistant's address through `home-assistant/navigate` and `home-assistant/properties`, so that reloads and links between screens keep the screen (HA-7).
3. **Which origin may frame the UI:** `frame-ancestors 'self'` when inside Home Assistant, `'none'` otherwise, and how that supersedes SECURITY.md's framing rule and SEC-1's wording.
4. **How Home Assistant's sign-in is trusted:** the `system-admin` group as Boardtape's administrator, whether Boardtape keeps any session of its own inside Home Assistant, and what Boardtape does about a session that outlives signing out (HA-8), for example bounding how long an event stream stays open so that each reconnection is checked again.
5. **The host check and the cross-site request guard under Ingress,** given that `Host` is unknown in advance and that every app on Home Assistant's origin is `same-origin` to Boardtape. This weakens a control SECURITY.md lists, so it needs the product owner's approval as well ([escalation rule](../process.md#escalation)).
6. **How the bookmarklet reaches Ingest** (HA-11, HA-12): its base becomes Home Assistant's origin plus the panel's path, `/<slug>/ingest`, never the Ingress token's address; how Settings learns the app's slug, which depends on the repository it was installed from; what replaces ADR-0004's origin-only `--base` rule; and what happens when the user is signed out and the fragment is lost.
7. **What the UI may do with Home Assistant's page,** given same-origin access: whether to read Home Assistant's theme from it (HA-7), and how strictly Boardtape's content security policy must hold, given that a script injected into Boardtape could act as the Home Assistant user.

## For the product owner

These need your decision; this report does not make them.

1. **A signed-out user loses the bookmarklet's export.** When the browser is not signed in to Home Assistant, the export in the link does not survive Home Assistant's sign-in page, and the user lands on the Ingest screen with nothing. The user would have to click the bookmarklet again after signing in, or use the downloaded file (ING-7). Is that acceptable for HA-11, and should the documentation and the Ingest screen say so?
2. **Signing out of Home Assistant does not end access through Home Assistant at once.** An Ingress session in that browser keeps working until 15 minutes after its last use, even if someone else then signs in on that browser, and a page already open keeps its live updates for as long as it stays open (36 minutes in the spike). Boardtape can bound how long a stream stays open, so that each reconnection is checked again, but it cannot see Home Assistant's sign-out. Does HA-8's "Signing out of Home Assistant ends access through Home Assistant" accept this, or does it need a change request?
3. **Inside Home Assistant, Boardtape shares Home Assistant's origin** with every other app. Any of them, and Home Assistant itself, can drive Boardtape's UI as the signed-in administrator, and a flaw in Boardtape's UI exposes the user's Home Assistant session. That is how every Ingress app works. ADR-0023 will need your approval for the controls it relaxes under Ingress.

**Decided (2026-12-16):** questions 1 and 2 became change requests, both accepted as recommended and recorded in [PRD-0001's revision 7](../prd/0001-phase1-v0.1.md#revision-history). HA-11 accepts for launch that a signed-out browser loses the export, and the Ingest screen explains it ([#61](https://github.com/Boardtape/boardtape/issues/61)). HA-8 says that signing out ends access through Home Assistant within 15 minutes of the last request, and an open live update stream within 5 minutes ([#60](https://github.com/Boardtape/boardtape/issues/60)). Question 3 is decided with ADR-0023 ([#20](https://github.com/Boardtape/boardtape/issues/20)): [ADR-0023](../adr/0023-serving-inside-home-assistant.md), accepted on 2026-12-16 ([#64](https://github.com/Boardtape/boardtape/issues/64)), accepts the shared origin with the controls it lists, and PRD-0001's revision 8 changes SEC-1 to match ([#63](https://github.com/Boardtape/boardtape/issues/63)).
