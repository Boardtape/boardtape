# ADR-0023: Serving Boardtape inside Home Assistant

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes what users observe, it relaxes the host check for requests that come through Home Assistant, and it accepts that Boardtape shares Home Assistant's origin.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-1 to HA-12, SEC-1 and ING-6, with decisions PD-11 and PD-12 ([section 12](../prd/0001-phase1-v0.1.md#12-home-assistant-app), revision 7).
- **Supersedes:** in part, [ADR-0004](0004-bookmarklet-handoff.md) and the framing rule in [SECURITY.md](../../SECURITY.md#what-protects-an-instance-today); [What this supersedes](#what-this-supersedes) lists the parts.
- **Deadline:** accepted before work package 1.8 of the [Phase 1 implementation plan](../plans/phase1-implementation-plan.md#m1-foundations) starts. Every screen is built on the prefix and framing rules below.
- **Informed by:** the [spike on serving inside Home Assistant](../spikes/2026-12-home-assistant-ingress.md) (work package 0.8, Home Assistant 2026.12.2, Chromium only).

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

Boardtape's Home Assistant app shows its UI inside Home Assistant's own page, through Ingress (PRD-0001 HA-7). Home Assistant authenticates the user before a request reaches the app, and Boardtape must accept that sign-in (PD-11) for administrators only (PD-12), and must not accept a forged one (HA-9). Two accepted decisions stand in the way: ADR-0004 serves the UI at `/` only and bakes an origin with no path into the bookmarklet, and every response today forbids framing ([SECURITY.md](../../SECURITY.md#what-protects-an-instance-today), `api/security.py`).

The spike ([Outcome](../spikes/2026-12-home-assistant-ingress.md#outcome), [Consequences](../spikes/2026-12-home-assistant-ingress.md#consequences)) found, on Home Assistant 2026.12.2:

- **The path.** The app is served under `/api/hassio_ingress/<token>/`, a prefix fixed for the app and sent with every request as `X-Ingress-Path`. The app receives paths from its own root. A root-absolute link or redirect leaves the app for Home Assistant's own interface. Reloading always opens the app's root; Home Assistant's page tells the app the rest of its address through `home-assistant/properties` and changes it on `home-assistant/navigate` ([Paths, links and reloads](../spikes/2026-12-home-assistant-ingress.md#paths-links-and-reloads)).
- **Identity.** The Supervisor sets `X-Remote-User-Id`, `X-Remote-User-Name`, `X-Remote-User-Display-Name` and `X-Remote-User-Groups` (`system-admin` for an administrator), replacing any copy the browser sends. Another container can send the same headers straight to the app; only the peer address, `172.30.32.2`, tells the two apart ([A request that does not come through Ingress](../spikes/2026-12-home-assistant-ingress.md#a-request-that-does-not-come-through-ingress)).
- **Host and origin.** `Host` and `Origin` are whatever name and port the user reached Home Assistant by, so they cannot be listed in advance. Home Assistant's page, every other Ingress app and Boardtape's frame are all on that one origin: each can script the others, and Boardtape's cross-site request guard cannot tell them apart ([Same origin](../spikes/2026-12-home-assistant-ingress.md#same-origin)).
- **Framing.** `frame-ancestors 'self'` lets Home Assistant's page frame the app; Boardtape's current `'none'` blocks it. Home Assistant overwrites `X-Frame-Options` with `SAMEORIGIN` on every response ([Framing](../spikes/2026-12-home-assistant-ingress.md#framing)).
- **Cookies.** A cookie the app sets with `Path=/` lands on all of Home Assistant's origin and is forwarded to every app. One scoped to the prefix stays with the app ([Cookies and sessions](../spikes/2026-12-home-assistant-ingress.md#cookies-and-sessions)).
- **Signing out.** An Ingress session outlives signing out of Home Assistant by up to 15 minutes after its last request, and an event stream opened before signing out is never checked again ([Identity and signing out](../spikes/2026-12-home-assistant-ingress.md#identity-and-signing-out)). Change request [#60](https://github.com/Boardtape/boardtape/issues/60) accepted that limit for HA-8, with a live stream ending within 5 minutes and its reconnection checked again.
- **The event stream** is live through Ingress, but after Home Assistant's tab has been hidden for five minutes its frontend calls `window.stop()`, which aborts the app's streams; an `EventSource` stopped that way never reconnects by itself ([The event stream](../spikes/2026-12-home-assistant-ingress.md#the-event-stream)).
- **The bookmarklet.** A link from another site to `/<slug>/ingest#tracklist=…` reaches the app inside Home Assistant's page with a 200 000-character fragment intact, readable and clearable through `window.top`. A link to the Ingress address itself is refused. Signed out, Home Assistant's sign-in keeps the path and drops the fragment; change request [#61](https://github.com/Boardtape/boardtape/issues/61) accepted that for launch, with the Ingest screen explaining it ([Reaching a page inside Home Assistant from another site](../spikes/2026-12-home-assistant-ingress.md#reaching-a-page-inside-home-assistant-from-another-site)).
- **The opener.** Home Assistant sends no `Cross-Origin-Opener-Policy`, so the page that opened the tab can navigate it until the app sets `window.top.opener = null` from its frame ([The opener](../spikes/2026-12-home-assistant-ingress.md#the-opener)).

The spike ran in Chromium only, over plain HTTP on loopback, with no Companion app; see [Not covered](../spikes/2026-12-home-assistant-ingress.md#not-covered).

The product owner has said in chat that the shared origin is acceptable only with these controls: identity headers honoured only from `172.30.32.2` in app mode; `frame-ancestors 'self'` in app mode and `'none'` otherwise; the strict Content Security Policy kept, with no inline or evaluated script; no Boardtape session cookie or token in app mode, and any cookie scoped to the app's path; `window.top.opener` cut first; HA-10's separate port off by default; and `SECURITY.md` saying that Boardtape inside Home Assistant is as trusted as the other installed apps. That is their stated direction, not yet a recorded decision. The decision below adopts every one of those controls; accepting this ADR records them.

## Options

### 1. How Boardtape knows it is inside Home Assistant

- **A. From each request alone:** the peer address and the Ingress headers. Costs nothing to configure, but a standalone install would then honour Home Assistant's headers from any peer that happens to have the address `172.30.32.2`, which on an ordinary Docker network is just another container.
- **B. From a setting alone,** set by the app's packaging. Then every request to the app would get Home Assistant's treatment, forged ones included (HA-9 fails).
- **C. Both** (chosen): a setting turns *app mode* on, and in app mode each request is checked for where it came from. A standalone install never honours the headers, and an app never honours a forged request.

### 2. The path prefix

- **A. From configuration,** read from the Supervisor's API at startup. Needs the app to be granted Supervisor API access, a new data flow, and breaks if the token changes while the app runs (the spike did not check reinstalls or restarts).
- **B. Per request, from `X-Ingress-Path`** (chosen), only on a request that really came through Ingress, and checked against the shape the Supervisor sends. No new permission, and the prefix always matches the address the browser used.

For the UI's own URLs:

- **A. A `<base>` element injected at serve time.** Needs `base-uri` relaxed from `'none'`, which widens what an HTML injection can do.
- **B. A build per prefix.** Impossible: the token is only known at run time.
- **C. Relative URLs only.** Breaks a reload of a deep link in a standalone install: from `/archive/123`, `./assets/…` resolves to `/archive/assets/…`.
- **D. Relative URLs in the build, made absolute at serve time** (chosen): the server rewrites the built `index.html`'s references to its own files and adds the prefix as a `<meta>` element, which is not script, so the CSP is unchanged. Every other URL is built from that prefix or relative to it.

### 3. Which origin may frame the UI

- **A. `frame-ancestors 'self'` on every response of an app.** A request that did not come through Ingress, such as one on HA-10's port, would be framable by any page on that host.
- **B. `frame-ancestors 'self'` only on responses to Ingress requests, `'none'` on every other** (chosen). A standalone install never sends `'self'`.
- **C. Name Home Assistant's origin in `frame-ancestors`.** It is the same origin as the frame, which is what `'self'` already says, and it is not known in advance.

`X-Frame-Options` cannot express the difference and Home Assistant overwrites it, so it only follows the CSP.

### 4. How Home Assistant's sign-in is trusted

- **A. Trust the identity headers from any peer in app mode.** Any other app's container could sign in as an administrator (spike, [forged request](../spikes/2026-12-home-assistant-ingress.md#a-request-that-does-not-come-through-ingress)).
- **B. Trust them only from `172.30.32.2`** (chosen), the Supervisor's address, which Home Assistant's documentation tells apps to accept and no other.
- **C. Also ask Home Assistant on each request whether the user is still signed in.** Needs a stored Home Assistant administrator token and a call on every request, to shorten a 15-minute window that #60 already accepted.

For who the user is in Boardtape:

- **A. Every Home Assistant administrator acts as one shared Boardtape administrator.** The audit log (AUTH-8) could not say which person acted.
- **B. One Boardtape user per Home Assistant user** (chosen), created on that user's first request, keyed by `X-Remote-User-Id`. Every such user is an administrator, which is the only role in v0.1 ([ADR-0003](0003-users-libraries-authz.md)).

For sessions:

- **A. Exchange the headers for a Boardtape session cookie** on the first request. The cookie would outlive the Ingress session it came from, and is one more secret on an origin every other app can script.
- **B. No Boardtape session in app mode** (chosen): every Ingress request is authenticated from its headers, so Boardtape's access ends exactly when Home Assistant's does.

### 5. The host check and the cross-site request guard

- **A. Keep the host check as it is.** Inside Home Assistant the `Host` is whatever name the user reached Home Assistant by (`homeassistant.local`, a domain, a Home Assistant Cloud address), so most installs would be refused until someone edits `server.allowed_hosts`, which HA-2 rules out.
- **B. Learn the names from the Supervisor's API** (the host name, Home Assistant's internal and external URLs). Needs Supervisor and Core API access, a new data flow, and still refuses a name that only a reverse proxy in front of Home Assistant knows.
- **C. For Ingress requests only, accept any single well-formed `Host`** (chosen). The host check stops DNS rebinding, a page on the attacker's name reading Boardtape's answers. Through Ingress, a request reaches Boardtape only if the Supervisor accepted its `ingress_session` cookie, which is `SameSite=Strict` and set for Home Assistant's own host: a page on a rebinding name has none, and the Supervisor answers `401` before Boardtape sees the request. That last step is inferred from the spike's `401` for a cross-site navigation, not tested against a rebinding name. Every other request keeps the full check.

The cross-site request guard needs no change: requests from Boardtape's UI inside Home Assistant carry `Sec-Fetch-Site: same-origin` and an `Origin` that matches their `Host`, so they pass, and a request from another site is still refused. What it cannot do is tell Boardtape's own UI from Home Assistant's page or another app on the same origin. No option removes that while Boardtape is shown through Ingress: it is how every Ingress app works.

### 6. Live update streams

- **A. Leave streams open until the client goes away.** A stream opened before signing out keeps delivering, as the spike saw for 35 minutes (HA-8 fails).
- **B. Bound every stream's lifetime on the server, and reconnect from the UI** (chosen). Each reconnection is a new request through Ingress, which the Supervisor checks. The UI needs its own reconnection anyway, for the streams Home Assistant aborts in a hidden tab.

### 7. How the bookmarklet reaches Ingest

- **A. HA-10's separate port.** HA-11 rules it out as the way in.
- **B. The Ingress address, `/api/hassio_ingress/<token>/ingest`.** Refused when opened from another site, and HA-12 forbids baking in an address that only works from inside Home Assistant.
- **C. Home Assistant's panel address, `<Home Assistant origin>/<slug>/ingest`** (chosen), which the spike showed carrying a 200 000-character fragment intact when signed in.

For telling that the Ingest screen was opened from the bookmarklet when the fragment was lost (HA-11):

- **A. A query parameter.** The spike recorded that Home Assistant's sign-in keeps the path; it did not check the query.
- **B. A path of its own, `/ingest/bookmarklet`** (chosen), which survives Home Assistant's sign-in as the rest of the path did.

### 8. What the UI may do with Home Assistant's page

Same-origin access lets Boardtape's frame read Home Assistant's tokens and drive its page. Boardtape needs four things from it: the opener cut, the fragment, the screen in the address, and the light or dark theme (HA-7).

- **A. Use whatever is convenient.** Every new use widens what a flaw in Boardtape's UI could do with the user's Home Assistant session.
- **B. A fixed list of uses, in one module** (chosen), that a test can enforce.

The Content Security Policy's `'self'` is Home Assistant's whole origin inside Home Assistant, so a script elsewhere on it, another app's or a file under Home Assistant's `/local/`, is allowed to load:

- **A. Keep `'self'`** (chosen). Loading such a script still needs an HTML injection in Boardtape first, which the UI's rule of showing untrusted strings only as text (ING-6) and the absence of inline script are there to prevent.
- **B. Narrow `default-src` to the app's own path, `<host><prefix>/`.** CSP matches a path in a source, but its matching of a host given as an IP address is not something this project has checked, and many users reach Home Assistant by IP. A policy that a browser reads as matching nothing would leave the UI blank. Worth revisiting once the release checks can test it.

### 9. HA-10's separate port

A cookie is sent to every port of the host it was set for. A Boardtape session cookie set on the separate port with `Path=/` would therefore also be sent to Home Assistant on the same host, and from there, through Ingress, to every app.

- **A. Serve the separate port at `/`** and accept that its session reaches the other apps.
- **B. Serve the separate port under `/boardtape/`** (chosen), with its session cookie scoped to that path, which no Home Assistant or Ingress address uses.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #64](https://github.com/Boardtape/boardtape/issues/64#issuecomment-7792586836):

> Accepted as recommended. CFG-7 and the SETUP-1/SETUP-2 reading confirmed.

The decisions below are the decision. The same comment confirms the two readings in [Consequences](#consequences): CFG-7 stands as written, and SETUP-1 and SETUP-2 apply outside Home Assistant only. The change request against SEC-1 that decision 18 needed was accepted with it, in a [comment on #63](https://github.com/Boardtape/boardtape/issues/63#issuecomment-7792580346):

> Accepted as recommended, with a DNS-rebinding test added to work package 2.10's verification.

PRD-0001's revision 8 makes that change to SEC-1.

### App mode and Ingress requests

1. **App mode** is the setting `home_assistant.enabled` (environment `BOARDTAPE__HOME_ASSISTANT__ENABLED`), off by default. The Home Assistant app's packaging (work package 7.9) turns it on. With it off, nothing below applies, and Boardtape behaves as a standalone install.
2. **An Ingress request** is one that arrives in app mode, on the Ingress port rather than HA-10's (decision 26), and meets all of:
   - its TCP peer address is exactly `172.30.32.2`. This address is a constant in the code, not a setting;
   - it has exactly one `X-Ingress-Path`, matching `^/api/hassio_ingress/[A-Za-z0-9_-]{1,128}$`;
   - it has exactly one `X-Remote-User-Id`, matching `^[0-9a-f]{32}$`.
3. **Every other request** is not an Ingress request, whatever it claims (HA-9). Before routing, the server removes `X-Ingress-Path`, `X-Forwarded-Prefix`, `X-Hass-Source` and every `X-Remote-User-*` header from it, so no later code can read them, and it is treated exactly as in a standalone install.
4. **The peer address is the socket's.** In app mode, `server.forwarded_allow_ips` must be unset, and startup fails with a configuration error if it is set: proxy-header handling would replace the peer with a value from `X-Forwarded-For`.

### The path prefix

5. **The prefix of an Ingress request** is its `X-Ingress-Path`. The prefix of a request on HA-10's port is `/boardtape` (decision 26). Every other request's prefix is empty.
6. **Routing does not change:** the Supervisor strips the prefix, so routes match from the app's root as they do today. On HA-10's port, where nothing strips it, the server removes `/boardtape` before routing. Every URL the server generates uses the prefix: redirects (`Location` is always the prefix plus a path, never root-absolute), the API documentation page, and the UI's own files.
7. **The UI is built with relative URLs** (Vite's `base: './'`) and the server, when it serves `index.html`, rewrites the build's references to its own files (`./assets/…`, `./cut-opener.js`, `./favicon.svg`) to the prefix plus the path, and adds `<meta name="boardtape-prefix" content="…">`. The prefix is HTML-escaped, though decision 2 already limits its characters. No inline script and no `<base>` element is added; `base-uri 'none'` stays.
8. **The UI builds every URL from that prefix:** the router's base, API calls, the event stream, links and images. No root-absolute URL appears in the UI or in a response; a test serves the UI and the API under a prefix and fails on one (work package 1.8). Identifiers in paths never rely on an encoded slash, which the Supervisor decodes.
9. **Screens and Home Assistant's address.** Inside Home Assistant, the UI posts `{type: "home-assistant/subscribe-properties"}` to `window.parent` and opens the screen named by `route.path` in the `home-assistant/properties` answer, so a reload or a link to `<panel>/<screen>` opens that screen (HA-7, UI-5). On each change of screen it posts `{type: "home-assistant/navigate", path: route.prefix + <screen path>}`. It accepts a message only when `event.source` is `window.parent` and `event.origin` is its own origin.

### Framing and response headers

10. **A response to an Ingress request** carries `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`. **Every other response,** in app mode or not, keeps `frame-ancestors 'none'` and `X-Frame-Options: DENY`. A standalone install therefore never sends `'self'`.
11. **The Content Security Policy is unchanged apart from `frame-ancestors`,** on every response: `default-src 'self'`, `object-src 'none'`, `base-uri 'none'`, `form-action 'self'`, with no `'unsafe-inline'`, no `'unsafe-eval'`, and no inline script or style.
12. `Cross-Origin-Opener-Policy`, `X-Content-Type-Options` and `Referrer-Policy` are sent as today on every response. Inside Home Assistant's frame the browser ignores COOP, which decision 21 covers.

### Home Assistant's sign-in

13. **An Ingress request is authenticated by its Home Assistant identity only.** A Boardtape session cookie or an API key it carries is ignored.
14. **Administrators only (PD-12).** An Ingress request whose `X-Remote-User-Groups`, read as a comma-separated list, does not contain `system-admin` is refused with `403` and a page, or for the API a JSON error, that says only Home Assistant administrators can open Boardtape. Home Assistant already refuses them for an app with `panel_admin: true`, which the app sets; this is the second check.
15. **One Boardtape user per Home Assistant user.** The first Ingress request from a Home Assistant user id creates a Boardtape user linked to that id (a unique column on `users`, in schema 0001, work package 1.4), with the administrator role and no password. Its display name is taken from `X-Remote-User-Display-Name`, treated as untrusted text of at most 255 characters, and updated when it changes. Creating it writes an audit entry; every action is audited with that user as the actor (AUTH-8).
16. **No Boardtape session in app mode.** The server sets no cookie on a response to an Ingress request, and the UI keeps no token in `localStorage`, `sessionStorage` or a cookie. Should a later feature need a cookie there, it is `HttpOnly`, `SameSite=Strict` and scoped to `Path=<prefix>/`, and never `Path=/`.
17. **No setup inside Home Assistant** (HA-8, [ADR-0018](0018-first-run-setup-and-write-routes.md#consequences)). In app mode the setup token is never created or printed, and the setup routes answer `404`. Inside Home Assistant the UI shows *Signed in through Home Assistant* in place of *Sign out*.

### The host check and the cross-site request guard

18. **For Ingress requests only,** the host check accepts any single, well-formed `Host` (one that `split_host` parses). Every other request, including every request on HA-10's port, keeps the full check. This relaxes a control `SECURITY.md` lists and SEC-1 names; see [Consequences](#consequences).
19. **The cross-site request guard is unchanged** on every request. It does not, and cannot, separate Boardtape's UI from other pages on Home Assistant's origin; decision 27 says so to users.

### Live update streams

20. **Every event stream ends from the server at most 4 minutes after it opened,** in app mode or not, with a final event that tells the client to reconnect. A stream open when its user signs out of Home Assistant therefore ends within 4 minutes, inside HA-8's 5. The reconnection is a new request, which the Supervisor checks against the Ingress session.
21. **The UI manages its own reconnection** and does not rely on `EventSource`'s. When a stream ends, fails, or is found closed (`readyState` 2, as after Home Assistant's `window.stop()`):
    - if the page is hidden, it waits until it is visible again, and on becoming visible it also checks a stream that looks open;
    - it then reconnects with backoff and fetches a fresh snapshot (ACT-5);
    - a reconnection or a snapshot refused with `401` or `403` stops the retries, and the screen says that the Home Assistant session has ended and offers to reload.

### The bookmarklet

22. **The build takes a path besides the origin.** `build.mjs` keeps `--base`, an origin validated as ADR-0004 says, and gains `--path`: one or two segments of `[A-Za-z0-9_-]`, with no query, fragment, dot segment, percent-encoding or trailing slash, never beginning `/api/`. Without `--path` the bookmarklet behaves as ADR-0004 describes. With it, it opens `<base><path>/ingest/bookmarklet#tracklist=…`, and each fallback points the tab at `<base><path>/ingest/bookmarklet#paste=<reason>`.
23. **Settings builds it for Home Assistant's panel.** Inside Home Assistant, the bookmarklet section offers as the origin the frame's own `location.origin`, which is Home Assistant's, the address in use, which the operator confirms as CFG-7 requires, and as the path the `route.prefix` that Home Assistant's page reports (`/<slug>` or `/app/<slug>`). The server's generator (work package 7.5) applies the same validation, so neither can bake in the Ingress address (HA-12). The section says the bookmarklet needs the browser signed in to Home Assistant.
24. **The Ingest screen at `/ingest/bookmarklet`** reads the fragment from `window.top.location` inside Home Assistant and from its own `location` otherwise, clears it at once with `history.replaceState` on the same window, handles it as ING-6 and ADR-0004 require, and moves to `/ingest`. If it opened with no `#tracklist=` or `#paste=`, then inside Home Assistant it says that Home Assistant's sign-in dropped the export, tells the user to click the bookmarklet again now that they are signed in, and points at the downloaded file (HA-11, ING-7).

### What the UI may do with Home Assistant's page

25. **Exactly four uses,** all in one module of the UI, which is the only code that names `window.top` or `window.parent`; a test fails on any other reference:
    - cut the opener: `cut-opener.js` stays the first, classic script in `<head>`, now loaded by a relative URL, and sets `window.opener = null` and, when framed, `window.top.opener = null`;
    - read and clear `window.top.location`'s fragment on `/ingest/bookmarklet` (decision 24);
    - the two messages of decision 9;
    - read whether Home Assistant is in dark mode (`hass.themes.darkMode` in Home Assistant's page, where the spike read it), falling back to `prefers-color-scheme` if it cannot be read, so that the UI follows Home Assistant's light or dark theme and keeps its own accent (HA-7, UI-1).

    The UI never reads Home Assistant's storage, tokens or cookies, never calls Home Assistant's API, and never changes Home Assistant's page beyond those messages and the fragment.

### HA-10's separate port

26. **Off by default.** When the operator turns it on, it is its own listener on its own container port. Identity headers are never honoured on it, whatever the peer (decision 3 treats its requests as standalone): the full host check, `frame-ancestors 'none'`, and Boardtape's own sign-in (section 9.1). It serves every route under `/boardtape/`, and its session cookie has `Path=/boardtape/`, so it is never sent to Home Assistant or through Ingress. A Home Assistant user signs in there with a password set in Settings inside Home Assistant, which needs no current password when the user has none (AUTH-2's rules apply); API keys (AUTH-7) work there too.

### SECURITY.md

27. **When the code exists** (work packages 1.8 and 2.10, then 8.4 for the documentation), `SECURITY.md` says that inside Home Assistant Boardtape is served on Home Assistant's own origin, like every app in Home Assistant's sidebar; that Home Assistant and every other installed app can act in Boardtape as the signed-in administrator, and a flaw in Boardtape's UI could expose the Home Assistant session; that Boardtape inside Home Assistant is therefore as trusted as the other installed apps; and, from #60, that on a shared computer signing out of Home Assistant ends access within 15 minutes. Its list of response headers says which responses frame as decision 10 says.

### What this supersedes

- **ADR-0004, *Build*:** "`--base` ... must be an `http`/`https` origin ... no credentials, path, query or fragment. (The SPA is only served at `/` for now, so a path prefix is rejected.)" The origin rule stands; decision 22 adds `--path`.
- **ADR-0004, *Requirements for the Phase 1 Ingest screen*, "Cut the opener first":** the script's `src` is relative, not `/cut-opener.js`, and the cut also covers `window.top.opener` (decision 25). "Clear the fragment" applies to `window.top` inside Home Assistant (decision 24).
- **ADR-0004's destination,** `<base>/ingest#tracklist=…`, for a bookmarklet built with `--path` (decision 22).
- **SECURITY.md, *Response headers*:** "Every response carries a Content Security Policy with `frame-ancestors 'none'`, `X-Frame-Options: DENY`" holds for every response except one to an Ingress request (decision 10).
- **SECURITY.md, *Host names*:** "This check is always on" holds for every request except an Ingress request (decision 18).

The rest of ADR-0004 stands: the extractor, the encoding, the pre-open, the fallbacks, `MAX_URL_CHARS`, and the Ingest screen's limits.

## Consequences

- **The PRD must agree before this is accepted.** SEC-1 says the host check stays in force on every route; decision 18 relaxes it for Ingress requests. A change request against SEC-1 asks the product owner to say so in the PRD. CFG-7 is unchanged: the operator still confirms an origin with no path, and the panel path comes from Home Assistant (decision 23). SETUP-1 and SETUP-2 are read as applying outside Home Assistant only, as HA-8 and ADR-0018 already say (decision 17).
- **Work package 1.8** builds decisions 5 to 12: the prefix, the `index.html` rewrite, prefix-aware URLs, and the two header policies, with tests under a prefix and at the root, and a standalone install that still refuses framing. **2.7** builds decision 9 and the module of decision 25. **2.10** builds decisions 1 to 4 and 13 to 18, with tests from `172.30.32.2` and from elsewhere, with and without the headers, as a non-administrator, and with `server.forwarded_allow_ips` set. **3.3** and the Activity screen build decisions 20 and 21, with a fake clock for the 4-minute bound, and a test that a reconnection after the Ingress session ends shows the signed-out state. **7.5** and **7.10** build decisions 22 to 24, including the signed-out case. **7.9** sets app mode, `panel_admin: true`, and HA-10's port off by default (decision 26). **8.4** writes decision 27 and the shared-computer line.
- **Schema 0001** gains a nullable, unique Home Assistant user id on `users` (decision 15), before the schema is frozen.
- **A Boardtape page left open keeps Home Assistant's Ingress session alive.** Every reconnection is a request, and every request extends the session by 15 minutes, as HA-8's wording counts it. Decision 21 limits this to a page someone has in front of them: a hidden tab does not reconnect. Home Assistant's own page renews the session every 60 seconds while it is visible anyway.
- **The opener has longer inside Home Assistant.** Until the frame's first script runs, the page that opened the tab can still navigate it: 221 ms on a warm cache in the spike, longer on a cold load or a sign-in. This is ADR-0004's plain-HTTP gap, lengthened by Home Assistant's own page loading first. Boardtape cannot close it; Home Assistant sending COOP would.
- **Boardtape depends on two of Home Assistant's frontend messages** (`home-assistant/properties`, `home-assistant/navigate`) and on `hass.themes.darkMode`. They are not a documented interface. If one changes, a reload opens the app's root and the theme follows the system; nothing else breaks. The release checks (PRD 11.2) open each screen by its address inside Home Assistant.
- **Easier:** no new permission for the app, no Supervisor or Core API access, no stored Home Assistant credential, and nothing for a Home Assistant user to configure. Access through Home Assistant ends when Home Assistant's own does, because Boardtape keeps no session of its own there.
- **Harder:** two header policies and two prefixes to test on every route; a UI that must never write a root-absolute URL; and a frame that shares an origin with code Boardtape does not control.
- **Still to verify,** as the spike did not: Safari, Firefox, the Companion apps for iOS and Android, phone widths, HTTPS (including Home Assistant Cloud), plain HTTP on a name other than loopback, whether the Ingress token changes on reinstall, whether `/<slug>` keeps working when the app is hidden from the sidebar (if not, decision 23 uses `/app/<slug>`), and that `/ingest/bookmarklet` survives Home Assistant's sign-in. Work packages 1.8 and 7.10 and the release checks cover these.
- **Revisit** if Home Assistant serves apps from an origin of their own, sends COOP, changes the Supervisor's address or the Ingress session's lifetime, or offers apps a way to learn of a sign-out.
