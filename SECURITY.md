# Security policy

## Supported versions

Boardtape is a pre-release. Only the latest pre-release (now `0.1.0a3`), and `main`, get security fixes. 0.x releases come with no security guarantees: they aren't meant for real use or for exposure to untrusted networks. Reports are still welcome, and we fix what they find.

## Reporting a vulnerability

Please **do not open a public issue.** Report it through GitHub's private vulnerability reporting instead: open [Report a vulnerability](https://github.com/Boardtape/boardtape/security/advisories/new) under the repository's Security tab.

Include:

- the affected version or commit;
- the configuration involved (homelab or cloud, the database, and which plugins are enabled);
- steps to reproduce;
- the impact you expect.

We aim to:

- acknowledge reports within 7 days;
- agree a disclosure timeline with you;
- credit you in the advisory, unless you'd rather not be named.

## What protects an instance today

`0.1.0a3` has one kind of account, the administrator. These controls are in place:

- **First-run setup.** Until an administrator exists, every page leads to setup and every API route but health and setup answers `503`. The setup routes answer only a loopback host name or address, or `server.base_url`'s host, and need the one-time setup token that the server prints in its log when it starts. The token lives only in the server's memory and stops working when the administrator is created, when the server stops, or after too many wrong tries. Inside Home Assistant (`home_assistant.enabled`) there is no setup token: Home Assistant's sign-in is used instead ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md)).
- **Accounts.** Every other route needs a signed-in administrator, by session or API key, checked by `authorize()` ([ADR-0003](docs/adr/0003-users-libraries-authz.md)). Passwords are hashed with Argon2id. API keys are stored only as hashes and shown once. Failed sign-ins are throttled per username and per address. Sign-ins and sign-outs, the creation of the administrator, and changes to passwords, API keys, libraries, plugin instances, performances, tracklists and subscriptions are recorded in an audit log.
- **Webhooks.** The webhook player signs its JSON deliveries with HMAC-SHA256 over a timestamp and the body, and gives each a delivery id, so a receiver can refuse one that was altered or replayed (the README's [webhook player](README.md#the-webhook-player)). Players send requests only to the address their instance is configured with, and never follow a redirect. Requests designed from a template are not signed.

- **Host names.** A request is answered only if its `Host` header is a loopback name, an IP address, the host of `server.base_url`, or a name in `server.allowed_hosts`. Any other name, or more than one `Host` header, gets a 400. This check is always on, and it stops DNS rebinding. The one exception is a request that really comes through Home Assistant's Ingress in app mode (`home_assistant.enabled`): it is answered under whatever single, well-formed name the browser used to reach Home Assistant, because Home Assistant's Supervisor has already refused a request on any name its sign-in cookie was not set for ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md) decision 18).
- **Cross-site requests.** Requests with an unsafe method (`POST`, `PUT`, `PATCH`, `DELETE`) are refused (403) when their `Origin` (including `null`) or `Sec-Fetch-Site` header shows they come from another site, `same-site` included, and (415) when their body is `text/plain` or `application/x-www-form-urlencoded`, which a page can send cross-site without a CORS preflight.
- **Limits.** Request bodies, header size, header-read time and concurrent connections are limited, and WebSockets are off; the numbers are in the README's [Request limits](README.md#request-limits). Error responses are JSON and never include a traceback.
- **Response headers.** Every response carries a Content Security Policy with `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cross-Origin-Opener-Policy: same-origin`. The one exception is a response to a request that came through Home Assistant's Ingress, with `home_assistant.enabled` on: it carries `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, so that Home Assistant's page can show it ([ADR-0023](docs/adr/0023-serving-inside-home-assistant.md)). A request counts as one only when it comes from the Supervisor's address, `172.30.32.2`, with well-formed Ingress headers; every other request has Home Assistant's headers removed and is served as by a standalone install.
- **Deployment.** The image runs as a non-root `PUID:PGID` on a read-only root filesystem, with every capability dropped, `no-new-privileges`, and no setuid or setgid files. Compose publishes the port on `127.0.0.1` only, unless you change `BT_BIND`. The PO-token sidecar runs read-only with every capability dropped and `no-new-privileges`, and publishes no port.
- **Startup checks.** Configuration and secret files are size-checked, and errors never echo a value: a database URL carries its password. The data and work directories are created `0700` and a new SQLite database `0600`, readable by the Boardtape user only, whatever the umask.

Keep an instance on a network you trust. To expose it beyond your LAN, put a reverse proxy with TLS (Caddy, Traefik or nginx) in front of it, set `server.base_url` to the public URL, and have the proxy forward the original `Host` header.

## Planned controls

None of these exist yet.

- **Phase 2** will add per-library roles, invitations and OIDC sign-in.

## Scope notes

These count as security issues today:

- **Host checks.** Any way past the `Host` check, such as DNS rebinding.
- **Cross-site requests.** Any way for another site to make a browser send an unsafe request that Boardtape accepts.
- **Path traversal.** Any way for the storage helpers to escape the configured import roots or the library root, or to follow a symlink planted in the library.
- **yt-dlp.** Any way past the `extra_args` checks (`DENIED_OPTIONS`, the `--extractor-args` allowlist and the combined `--match-filters`), any way for Boardtape's settings or the host's environment to reach the yt-dlp subprocess, any cookie value that `scrub_info_json()` leaves in an `info.json` file, and any way for text from a video (a title, say) to pass as one of the job's progress or file marker lines.
- **Secrets in output.** Any log line, error message or response that shows a password, a token or a secret file's content.
- **The image and Compose setup.** Anything that lets the container gain privileges or write outside `/data`, `/library` and `/tmp`.
- **Credentials.** API keys, session cookies, the setup token, and any YouTube cookies you configure, including a cookie value that reaches a log, the database or a published file.
- **Authorization.** Any route that skips `authorize()`, any way to use the API without signing in, or any way past the setup token.
- **Webhooks.** Signature bypasses or replay attacks on `player_webhook` deliveries.
