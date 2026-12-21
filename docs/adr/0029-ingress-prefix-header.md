<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0029: The Ingress prefix comes from `X-Forwarded-Prefix`

- **Status:** accepted (2026-12-21). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes how a request is recognised as coming through Home Assistant, which is the control HA-9 asks for, and it sets the lowest Home Assistant release the app installs on, which users can observe.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-7, HA-9 and SEC-1, for issue [#194](https://github.com/Boardtape/boardtape/issues/194).
- **Supersedes:** in part, [ADR-0023](0023-serving-inside-home-assistant.md): the second condition of decision 2 and the first sentence of decision 5. [Decision](#decision) lists the parts. The rest of ADR-0023 stands.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

[ADR-0023](0023-serving-inside-home-assistant.md) recognises an Ingress request by its peer address, `172.30.32.2`, and two headers: exactly one well-formed `X-Ingress-Path` and exactly one well-formed `X-Remote-User-Id` (decision 2). The prefix the request is served under is its `X-Ingress-Path` (decision 5). `api/ingress.py` implements both.

Home Assistant has since changed the header:

- **Home Assistant 2026.12 sends `X-Forwarded-Prefix`** on every Ingress request, with the same value as `X-Ingress-Path`, `/api/hassio_ingress/<token>` with no trailing slash. `X-Ingress-Path` is deprecated, and Home Assistant 2027.12 stops sending it ([Home Assistant developer blog, 2026-12-09](https://contributors.home-assistant.io/blog/2026/12/09/ingress-path-deprecation/)). The spike already saw both headers, with the same value, on Home Assistant 2026.12.2 ([Path and query](../spikes/2026-12-home-assistant-ingress.md#path-and-query)).
- **From 2026.12, Home Assistant sets both headers itself.** Its Ingress proxy (`homeassistant/components/hassio/ingress.py`, `_init_header`) copies the browser's headers, then assigns `X-Ingress-Path` and `X-Forwarded-Prefix` from the app's token, which replaces any copy the browser sent. The spike saw the same for `X-Ingress-Path` ([Headers a browser can and cannot set](../spikes/2026-12-home-assistant-ingress.md#headers-a-browser-can-and-cannot-set)). **Releases before 2026.12 pass a browser's `X-Forwarded-Prefix` through unchanged**, and the blog tells apps to require `homeassistant: 2026.12.0` in their configuration before they trust it.
- **Home Assistant recommends** reading `X-Forwarded-Prefix` first and falling back to `X-Ingress-Path` for older releases, never applying both, and dropping the fallback once an app requires 2026.12.0.

Once `X-Ingress-Path` is gone, no request meets decision 2, so every request through Home Assistant gets the standalone treatment: no Home Assistant sign-in, no prefix, framing refused, and the full host check. Boardtape stops working inside Home Assistant on the day a user updates to 2027.12.

Two facts bound the choice. The Home Assistant app is not packaged yet (work package 7.9), so it can require any Home Assistant release from its first version, and no user has an older one installed. And none of the server's other layers reads `X-Forwarded-Prefix`: uvicorn, Starlette and FastAPI ignore it, and `server.forwarded_allow_ips` is refused in app mode (ADR-0023 decision 4), so the prefix cannot be applied twice.

## Options

- **A. Keep reading `X-Ingress-Path` only.** No change now, and Boardtape stops working inside Home Assistant at 2027.12, as above.
- **B. Read `X-Forwarded-Prefix`, falling back to `X-Ingress-Path`,** as Home Assistant recommends for apps that support releases before 2026.12. On such a release the header read first is the browser's own, passed through, so the prefix of a request would be whatever the page that sent it chose, within the shape decision 2 allows. The fallback serves only releases the app would not install on (option C's minimum), and it is two ways in to test on every route.
- **C. Read `X-Forwarded-Prefix` only, and have the app require Home Assistant 2026.12.0** (chosen). One header, set by Home Assistant on every release the app can be installed on. `X-Ingress-Path`, while Home Assistant still sends it, must agree, so a request that carries two different prefixes is not believed; after 2027.12 it is simply absent. Nothing needs removing when Home Assistant drops the old header. The cost is that the app cannot be installed on Home Assistant before 2026.12, the release the spike ran on and the development VM runs, and Boardtape has no release on Home Assistant yet.

## Decision

Accepted on 2026-12-21 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #369](https://github.com/Boardtape/boardtape/issues/369#issuecomment-7930290731):

> Decision: accepted as recommended, 2026-12-21. As product owner and engineering lead, I accept ADR-0029's *Decision* section as written, including decision 4: the Home Assistant app requires Home Assistant 2026.12.0 or later.

Option C. The decisions below are the decision.

1. **An Ingress request** is one that arrives in app mode, on the Ingress port rather than HA-10's (ADR-0023 decision 26), and meets all of:
   - its TCP peer address is exactly `172.30.32.2` (unchanged);
   - it has exactly one `X-Forwarded-Prefix`, matching `^/api/hassio_ingress/[A-Za-z0-9_-]{1,128}$`;
   - it has no `X-Ingress-Path`, or exactly one, byte for byte equal to its `X-Forwarded-Prefix`;
   - it has exactly one `X-Remote-User-Id`, matching `^[0-9a-f]{32}$` (unchanged).

   This replaces the second condition of ADR-0023 decision 2.
2. **The prefix of an Ingress request is its `X-Forwarded-Prefix`.** This replaces the first sentence of ADR-0023 decision 5; the prefix on HA-10's port and the empty prefix elsewhere are unchanged.
3. **Every other request is treated as ADR-0023 decision 3 says:** `X-Ingress-Path`, `X-Forwarded-Prefix`, `X-Hass-Source` and every `X-Remote-User-*` header are removed before routing. This is unchanged; both prefix headers are already in that list.
4. **The Home Assistant app requires Home Assistant 2026.12.0 or later** (`homeassistant: 2026.12.0` in the app's `config.yaml`, work package 7.9), so Home Assistant's Supervisor never installs or starts it on a release that passes a browser's `X-Forwarded-Prefix` through.

## Consequences

- **A small change in `api/ingress.py`** after this is accepted: `classify` reads `X-Forwarded-Prefix` and checks `X-Ingress-Path` against it, and the `Ingress` record's description names the new header. Its tests cover `X-Forwarded-Prefix` alone (as from 2027.12), both headers equal (as today), `X-Ingress-Path` alone (as before 2026.12), two different values, and a repeated or malformed `X-Forwarded-Prefix`, each from `172.30.32.2` and from another peer. Only the first two are Ingress requests. The test fixtures that send both headers stay as they are, since that is what Home Assistant sends today. `docs/requirement-checks.md` names the new tests under HA-9.
- **Work package 7.18 waits for that change,** because it changes the same classification for HA-10's port.
- **Work package 7.9** sets the minimum release in `config.yaml`. The app's documentation page says which Home Assistant release it needs.
- **A request through Home Assistant before 2026.12,** should one reach Boardtape despite the minimum, carries `X-Ingress-Path` only and gets the standalone treatment: it is refused, never served with Home Assistant's sign-in. That fails closed.
- **Still to verify on the development VM,** with its next update, as part of the release checks inside Home Assistant (PRD-0001 11.2): that Boardtape inside Home Assistant opens, reloads and signs in on the release the app pins, and that a browser's own `X-Forwarded-Prefix` is replaced there, as the spike checked for `X-Ingress-Path`.
- **Easier:** one header to read and test, nothing to remove at 2027.12, and the prefix is Home Assistant's on every release the app runs on.
- **Harder:** nothing for current users, since the app is not yet released. A user on an older Home Assistant must update it before installing Boardtape.
- **Revisit** if Home Assistant changes the shape of the prefix, sets the header from anywhere but its Ingress proxy, or brings `X-Ingress-Path` back.
