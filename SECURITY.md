# Security policy

## Supported versions

Boardtape is a pre-release. Only the latest pre-release (now `0.1.0rc4`), and `main`, get security fixes. 0.x releases come with no security guarantees: they aren't meant for real use or for exposure to untrusted networks. Reports are still welcome, and we fix what they find.

## Reporting a vulnerability

Please **do not open a public issue.** Report it through GitHub's private vulnerability reporting, the only channel for reports: open [Report a vulnerability](https://github.com/Boardtape/boardtape/security/advisories/new) under the repository's Security tab. If you cannot use that form, open an issue that asks for a private contact, and give no details of the problem in it.

Include:

- the affected version or commit;
- the configuration involved (the install route: Home Assistant app, Compose, `docker run` or PyPI; the database; and which plugins are enabled);
- steps to reproduce;
- the impact you expect.

We aim to:

- acknowledge reports within 7 days;
- agree a disclosure timeline with you;
- credit you in the advisory, unless you'd rather not be named.

## What protects an instance today

`0.1.0rc4` has one kind of account, the administrator. These controls are in place:

- **First-run setup.** Until an administrator exists, every page leads to setup and every API route but health and setup answers `503`. The setup routes answer only a loopback host name or address, or `server.base_url`'s host, and need the one-time setup token that the server prints in its log when it starts. The token lives only in the server's memory and stops working when the administrator is created, when the server stops, or after too many wrong tries. Inside Home Assistant (`home_assistant.enabled`) there is no setup token: Home Assistant's sign-in is used instead ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md)).
- **Accounts.** Every other route needs a signed-in administrator, by session or API key, checked by `authorize()` ([ADR-0003](docs/adr/0003-users-libraries-authz.md)). Passwords are hashed with Argon2id. API keys are stored only as hashes and shown once. Failed sign-ins are throttled per username and per address. Sign-ins and sign-outs, the creation of the administrator, and changes to passwords, API keys, libraries, plugin instances, performances, tracklists and subscriptions, and each *Update yt-dlp now*, are recorded in an audit log. The session cookie is `HttpOnly`, `SameSite=Lax`, `Secure` when the instance is reached over HTTPS, and has no `Domain`, so it goes to this host only. A session ends 30 days after sign-in, or after 7 days without use, whichever comes first; session tokens, like API keys, are stored only as hashes.
- **Webhooks.** The webhook player signs its JSON deliveries with HMAC-SHA256 over a timestamp and the body, and gives each a delivery id, so a receiver can refuse one that was altered or replayed (see [the webhook player](docs/webhook-player.md)). Players send requests only to the address their instance is configured with, and never follow a redirect. Requests designed from a template are not signed.
- **Outbound requests.** Every plugin declares the hosts it contacts, in its `hosts` ([ADR-0028](docs/adr/0028-plugin-outbound-hosts.md)). The HTTP client that the server gives a plugin instance sends a request only to one of those hosts: it checks the first address and every redirect before the request is sent, and refuses any other host with the error `plugin.host_not_declared`. Each instance has a client of its own, so two instances share no cookies. The server fetches a source's thumbnail for the preview on the Add screen with its own client, only over `https` and only from the hosts the source declares for thumbnails. This check is narrower than it may sound:
  - **A plugin's own connections are declared, but not checked.** A request that a plugin makes with a tool or a library of its own does not go through the server's client, and nothing stops it reaching a host it does not declare. Among the built-in plugins, that is yt-dlp, which the YouTube source runs (YouTube, its media and image hosts, the PO-token sidecar and any proxy you configure), and the Music Assistant player's WebSocket. For yt-dlp the control is its arguments: the page address is made from a video, playlist or channel id, and extra options cannot add a host, a proxy or another extractor ([ADR-0005](docs/adr/0005-ytdlp-lifecycle.md)).
  - ***Update yt-dlp now* downloads code,** and only when an administrator starts it from the Settings screen: the newest yt-dlp and PO-token plugin from the Python package index, over HTTPS, never following a redirect, each file checked against the SHA-256 the index gives. Boardtape never checks for a newer yt-dlp by itself. The new yt-dlp runs only after a self-test, and only while it is newer than the image's; each update, and its removal when a newer image starts, is in the audit log ([ADR-0005](docs/adr/0005-ytdlp-lifecycle.md#bundled-versions-and-the-override)). Whoever controls the package index's yt-dlp release, or your HTTPS to it, controls the code an update installs, as with any `pip install`.
  - **A name is not checked against the address it resolves to,** and a declared private address is allowed, since a player on your network usually has one. Ports are not part of a declaration, so a plugin configured for one service on a machine may reach another service on the same machine. So whoever can edit settings can make the server send requests on the local network.
  - **Music Assistant discovery,** inside Home Assistant only, and only when the Players form asks, sends one `GET /info` to `http://172.30.32.1:8095`, the address at which one Home Assistant app reaches another.
  - **A plugin is trusted code** that runs inside the server's process. The check catches a plugin that is led astray, by a redirect or an address it read somewhere, not one written to do harm. Install only plugins you trust.

- **Host names.** A request is answered only if its `Host` header is a loopback name, an IP address, the host of `server.base_url`, or a name in `server.allowed_hosts`. Any other name, or more than one `Host` header, gets a 400. This check is always on, and it stops DNS rebinding. The one exception is a request that really comes through Home Assistant's Ingress in app mode (`home_assistant.enabled`): it is answered under whatever single, well-formed name the browser used to reach Home Assistant, because Home Assistant's Supervisor has already refused a request on any name its sign-in cookie was not set for ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md) decision 18).
- **Cross-site requests.** Requests with an unsafe method (`POST`, `PUT`, `PATCH`, `DELETE`) are refused (403) when their `Origin` (including `null`) or `Sec-Fetch-Site` header shows they come from another site, `same-site` included, and (415) when their body is `text/plain` or `application/x-www-form-urlencoded`, which a page can send cross-site without a CORS preflight. A `multipart/form-data` body, which uploads use and a page can also send without a preflight, relies on the `Origin` and `Sec-Fetch-Site` check alone. An origin listed in `cors.allowed_origins` passes that check: listing it trusts it to send writes.
- **Limits.** Request bodies, header size, header-read time and concurrent connections are limited, and WebSockets are off; the numbers are in the documentation's [Limits](https://docs.boardtape.org/developers/reference/api-conventions/#limits). Error responses are JSON and never include a traceback.
- **Response headers.** Every response carries a Content Security Policy with `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cross-Origin-Opener-Policy: same-origin`. The one exception is a response to a request that came through Home Assistant's Ingress, with `home_assistant.enabled` on: it carries `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, so that Home Assistant's page can show it ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md) decision 10). Only those responses can be framed, and only by a page on Home Assistant's own origin. A request counts as one only when it comes from the Supervisor's address, `172.30.32.2`, with well-formed Ingress headers; every other request has Home Assistant's headers removed and is served as by a standalone install.
- **Home Assistant's own port.** In app mode, `home_assistant.port` gives the Home Assistant app a second listener beside Ingress, for the bookmarklet and API clients ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md) decision 26). It is off by default. A request on it is told apart by the port it arrived on, never by a header, and is served as by a standalone install: Home Assistant's identity headers are never honoured there, and are removed whatever the request's address, the Supervisor's included; it has the full host check above, and its responses carry `frame-ancestors 'none'` and `X-Frame-Options: DENY`. Everything on it is under `/boardtape/`, any other path gets a 404, and its session cookie has `Path=/boardtape/`, so the cookie is never sent to Home Assistant. It has Boardtape's own sign-in and API keys, and no setup. The password used there is set in Settings inside Home Assistant, by the Home Assistant user who is signed in, for their own account only: the first one needs no current password, and follows the same rules as any other; once it is set, changing it needs the current one and signs out every browser on the port. A lost one can be reset there without the current one ([ADR-0032](docs/adr/0032-own-port-password-reset.md)), only by a request that comes through Home Assistant: a Boardtape session and an API key are each refused. A reset also signs out every browser on the port, and leaves the user's API keys working, so revoke those you no longer trust. Since every other installed app can act in Boardtape as the signed-in administrator ([below](#inside-home-assistant)), it can reset this password too. All three are recorded in the audit log.
- **Deployment.** The image runs as a non-root `PUID:PGID` on a read-only root filesystem, with every capability dropped, `no-new-privileges`, and no setuid or setgid files. Compose publishes the port on `127.0.0.1` only, unless you change `BT_BIND`. The PO-token sidecar runs read-only with every capability dropped and `no-new-privileges`, and publishes no port.
  - **The Home Assistant app** (in [Boardtape/home-assistant-app](https://github.com/Boardtape/home-assistant-app); released as `0.1.0rc4`, and experimental) cannot keep all of these, because Home Assistant's Supervisor offers no setting for the container's user, capabilities or root filesystem ([ADR-0030](docs/adr/0030-home-assistant-app-runtime.md)). Its container starts as root only to prepare `/data` and `/media/boardtape`: it gives them to the server's user, makes `/data` readable by that user alone, and follows no link. Boardtape and the PO-token sidecar, which runs inside the app as a user of its own, then run without root, with every capability dropped and `no-new-privileges`. Boardtape can write `/data`, `/media/boardtape` and `/tmp`, and nothing else in the media folder; the sidecar cannot read `/data`. The container's root filesystem stays writable, and it keeps Docker's default capabilities and AppArmor's default profile, which its first process, `tini`, holds as root for the life of the container. The sidecar listens on the container's loopback only, so no other app can reach it.
- **Startup checks.** Configuration and secret files are size-checked, and errors never echo a value: a database URL carries its password. The data and work directories are created `0700` and a new SQLite database `0600`, readable by the Boardtape user only, whatever the umask.
- **Secrets at rest.** The secrets of plugin instances, such as YouTube cookies, a proxy's password, the webhook secret and the Music Assistant token, are encrypted in the database with AES-256-GCM under `secrets.key` in the data directory. The secrets key and every backup of the database that Boardtape takes are created `0600`. A copy of the whole data directory holds the key with the secrets, so it is as sensitive as the secrets themselves ([Upgrades and backups](docs/database.md#backups)).
- **No telemetry.** Boardtape contacts no service that the project runs, and the UI loads nothing from another origin: its Content Security Policy has `default-src 'self'`, and source thumbnails are fetched by the server and served from Boardtape's own origin.

Keep an instance on a network you trust. Version 0.1 is meant for a home network: to expose it beyond your LAN, put a reverse proxy with TLS (Caddy, Traefik or nginx) in front of it, set `server.base_url` to the public URL, and have the proxy forward the original `Host` header. Set `server.forwarded_allow_ips` to the proxy's address only: without it every request has the proxy's address, so sign-in throttling counts all clients as one, and with `*` any client can claim any address in `X-Forwarded-For`.

## Inside Home Assistant

Inside Home Assistant, Boardtape is served through Home Assistant's Ingress, on Home Assistant's own origin, like every app in Home Assistant's sidebar ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md)). That has consequences that no setting in Boardtape changes:

- **Home Assistant and every other installed app can act in Boardtape** as the signed-in administrator. A page on Home Assistant's origin is the same site to the browser, so Boardtape's checks for cross-site requests cannot tell Boardtape's own page from another app's.
- **A flaw in Boardtape's UI could expose the Home Assistant session,** since Boardtape's page runs on the origin that holds it.
- **So Boardtape inside Home Assistant is as trusted as the other installed apps,** and they as trusted as it. Install only apps you trust.
- **On a shared computer, signing out of Home Assistant ends access to Boardtape within 15 minutes.** Home Assistant's Ingress session outlives the sign-out by up to 15 minutes after its last request, and a live update stream that was open ends within 5 minutes, when its reconnection is checked again (HA-8, [#60](https://github.com/Boardtape/boardtape/issues/60)).

Only Home Assistant administrators can open Boardtape there. The app's own port (`home_assistant.port`, above) is outside all of this: it has Boardtape's own sign-in, and its responses refuse framing.

## Plugins

A plugin is trusted code. It runs inside the server's process with the server's rights: it can read the database, the stored secrets and the secrets key, and write anything the server can write. Nothing in Boardtape contains a plugin that is written to do harm, and the outbound-request check above only catches one that is led astray. Install only plugins you trust, from people you trust, whatever their licence.

Third-party plugins are installed in `plugins` in the data directory ([ADR-0015](docs/adr/0015-plugin-install-directory.md)). Anyone who can write there can run code as Boardtape. So at each start, the server checks the data directory, the install directory and each entry at its top level, and logs one warning if any of them is owned by another user than the server's (or root), or can be written by others ([ADR-0024](docs/adr/0024-plugin-directory-writers.md)). The warning names the first path and its mode, and the fix: `chmod o-w` on the paths, and `chown` them to the server's user. It changes nothing else: plugins still load, and there is no setting to turn it off. The check guards against a misconfiguration, not against a malicious plugin. It is not run on Windows.

- **On Unraid,** run `chmod o-w` on the data directory and on `plugins` in it. Unraid's *New Permissions* tool makes them writable by others again, so run it again afterwards.
- **On Docker Desktop for Windows,** every bind mount shows as writable by others, so the warning appears whatever you do. Use a named volume for `/data` to avoid it.

## Planned controls

None of these exist yet.

- **Phase 2** will add per-library roles, invitations and OIDC sign-in.

## Scope notes

These count as security issues today:

- **Host checks.** Any way past the `Host` check, such as DNS rebinding.
- **Cross-site requests.** Any way for another site to make a browser send an unsafe request that Boardtape accepts.
- **Path traversal.** Any way for the storage helpers to escape the configured import roots or the library root, or to follow a symlink planted in the library.
- **yt-dlp.** Any way past the `extra_args` checks (`DENIED_OPTIONS`, the `--extractor-args` allowlist and the combined `--match-filters`), any way for Boardtape's settings or the host's environment to reach the yt-dlp subprocess, any cookie value that `scrub_info_json()` leaves in an `info.json` file, any way for text from a video (a title, say) to pass as one of the job's progress or file marker lines, and any way for *Update yt-dlp now* to install a file the package index did not describe, to unpack one outside its directory, or to use a yt-dlp that failed its self-test.
- **Secrets in output.** Any log line, error message or response that shows a password, a token or a secret file's content.
- **The image, Compose setup and the Home Assistant app.** Anything that lets the container gain privileges or write outside `/data`, `/library` (`/media/boardtape` in the app) and `/tmp`, and any way to have the app's root start change the owner or mode of anything but `/data`, what is in it, and `/media/boardtape`.
- **Credentials.** API keys, session cookies, the setup token, and any YouTube cookies you configure, including a cookie value that reaches a log, the database or a published file.
- **Authorization.** Any route that skips `authorize()`, any way to use the API without signing in, or any way past the setup token.
- **Webhooks.** Signature bypasses or replay attacks on `player_webhook` deliveries.
- **Outbound requests.** Any way for a request through the HTTP client the server gives a plugin, a redirect included, to reach a host the plugin does not declare. A plugin's own connections are not checked (see above), so a plugin that opens one is not a vulnerability in Boardtape.
- **Home Assistant's Ingress.** Any way to have a request treated as coming through Ingress when it is not from the Supervisor, or to have Home Assistant's identity headers honoured on `home_assistant.port`.
- **Framing.** Any way for another origin to frame Boardtape's pages, past the response headers above.
- **Stored secrets.** Any way to read a stored secret without `secrets.key`.

These are not, because the sections above say why they are outside what Boardtape protects against:

- a plugin written to do harm ([Plugins](#plugins));
- requests on your network by someone who can edit settings ([Outbound requests](#what-protects-an-instance-today));
- another Home Assistant app acting in Boardtape ([Inside Home Assistant](#inside-home-assistant));
- an instance exposed beyond your network without TLS.
