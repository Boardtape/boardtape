# ADR-0028: How a plugin declares its outbound hosts

- **Status:** accepted (2026-12-21). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it decides how the security control in SEC-5 works, and where it stops.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SEC-5, with SEC-10 for what `SECURITY.md` says.
- **Builds on:** [ADR-0011](0011-job-context.md) (the contexts a plugin gets), [ADR-0013](0013-sdk-public-surface.md) (the SDK's surface) and [ADR-0024](0024-plugin-directory-writers.md) (a plugin is trusted code). It supersedes none of them.
- **Deadline:** before work package 7.17, and so before `0.1.0b1`, when plugin authors are invited ([plan](../plans/phase1-implementation-plan.md#m7-settings-and-diagnostics)).
- **Informed by:** the code at `db6bdce`, and measurements on 2026-12-21. [What is contacted today](#what-is-contacted-today) and [Evidence](#evidence) say which is which.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

SEC-5, as [revision 16](https://github.com/Boardtape/boardtape/pull/302) left it, says that the server makes outbound requests only to hosts that a source, storage or player plugin instance is configured for, and to the PO-token sidecar. Its one exception is *Update yt-dlp now*, which is the core's own download and not a plugin's, so this ADR does not cover it. PRD-0001 [revision 17](https://github.com/Boardtape/boardtape/pull/331) has changed SEC-5 since this was drafted: see [Consequences](#consequences).

The SDK has one declaration, and it covers thumbnails only. A source may declare `thumbnail_hosts`, and the core fetches the Ingest preview's image only from those hosts, over `https`, checking every redirect ([#181](https://github.com/Boardtape/boardtape/pull/181)). Nothing checks any other request that a plugin makes. The product owner [asked for this ADR](https://github.com/Boardtape/boardtape/pull/181#issuecomment-7867772920) before the SDK's first release, because what a plugin must declare cannot change afterwards without breaking plugins.

### What a check can and cannot do

A plugin is trusted code that runs inside the server's process ([ADR-0024](0024-plugin-directory-writers.md#the-trust-model)). It can open its own connections, so no check in the same process stops a malicious one. What a check can catch is a plugin that is led astray: a redirect to another host, an address taken from a feed or a web page, or a mistake. An address supplied by someone else is how a server is made to call its own network.

### What is contacted today

Read from the code.

| Who | Contacts | How | Checked today |
|---|---|---|---|
| YouTube source | YouTube, and the media and image hosts that YouTube's answers name | the yt-dlp program, a process of its own | The page address is rebuilt from an id, and `extra_args` may not add hosts or proxies (ADR-0005). The hosts are not checked. |
| YouTube source, PO tokens | the sidecar at `pot_base_url` | yt-dlp's PO-token plugin | The address comes from the settings. |
| Core, for the Ingest preview | the thumbnail's host | the core's HTTP client | Yes: `thumbnail_hosts`, on every redirect. |
| Webhook player | the configured URL, often a private address | `ctx.http` | By the plugin itself. It never follows a redirect. |
| Music Assistant player | the configured URL, often a private address | a WebSocket the plugin opens with the `websockets` library | By the plugin itself. |
| Core, finding Music Assistant | `172.30.32.1:8095`, inside Home Assistant only | an HTTP client of its own | The address is fixed. SEC-5 allows it since [revision 17](https://github.com/Boardtape/boardtape/pull/331). |
| Local storage, and the three setlist plugins | nothing | | |

So of the built-in plugins, only the webhook player uses the HTTP client that the core gives it. A third-party plugin is more likely to use it, because it is there and the SDK's fakes work with it. An S3 or SMB driver would probably use a library with connections of its own.

A plugin gets a client in two places, `PluginContext.http` and `JobContext.http`. Every plugin instance shares one of each.

## Evidence

Measured on 2026-12-21 with httpx 0.29.0, the version in `uv.lock`, against a stand-in server.

| Question | Result |
|---|---|
| Does today's client let a plugin be redirected to another host? | Yes. With redirects on, a request to a stand-in API that answered with a redirect to `http://169.254.169.254/` was sent there. |
| Does a check in an httpx *request hook* see each redirect before it is sent? | Yes. The same redirect was refused, and only the first request was sent. |
| Do `host_declared`'s rules work on what httpx gives? | Yes, on `raw_host`: capital letters, a trailing dot, and an internationalised name in its `xn--` form all matched. |
| Does the check keep the server's proxy settings from the environment? | With a hook, yes. With a custom transport, no: httpx then ignores `HTTPS_PROXY`. |

## Options

### The declaration

**D1. One set of hosts for everything a plugin contacts itself.** An attribute `hosts`, with a default on the class that an instance may replace, as `rate_limit` and `thumbnail_hosts` work today. `thumbnail_hosts` stays beside it.

- *Buys:* one rule for every kind of plugin, and a pattern that the SDK already has.
- *Costs a plugin author:* one line. For a fixed service it is on the class, such as `hosts = frozenset({"api.example.org"})`. For an address from the settings it is in the constructor, such as `self.hosts = frozenset({url_host(config.url)})`.

**D2. One set for each purpose:** an API, downloads, thumbnails, sign-in.

- *Buys:* a tighter check, because an address meant for one purpose cannot be used for another.
- *Costs a plugin author:* several lists that overlap, and saying the purpose of each request. The core cannot tell one request's purpose from another's unless the author says so.

**D3. Derived from the settings.** The core finds the hosts itself, in fields of the `config_model` with a special URL type.

- *Buys:* nothing to declare when the address is a setting. It is close to SEC-5's word "configured".
- *Costs a plugin author:* a special field type, and a declaration anyway for every fixed host. An S3 driver's setting is a region and a bucket, not a host.

**D4. No declaration.** The documentation asks authors to contact only what they are configured for.

- *Costs a plugin author:* nothing.
- *Costs an operator:* nothing backs SEC-5 for third-party plugins, and the redirect measured above stays open. A declaration could not be required later without breaking plugins.

### What the core enforces

**E1. A checked client for each instance, in one place.** `PluginContext.http` belongs to the instance and refuses an undeclared host. `JobContext.http` goes from the SDK, so that there is one client and one check.

- *Costs a plugin author:* `self.context.http` in place of `ctx.http`. They also declare what a tool or a library of theirs contacts, which nothing checks.
- *Costs Boardtape:* one client per instance, closed with it.

**E2. The same check on both clients.** `JobContext.http` stays, and the core wraps the job's context each time it calls a plugin.

- *Costs a plugin author:* nothing.
- *Costs Boardtape:* a wrapper at each place that calls a plugin with a job context, about ten today. A new one that forgets it leaves a gap that no one sees.

**E3. A proxy that everything goes through,** yt-dlp included. The server runs a small proxy that allows declared hosts only.

- *Buys:* the only option that also covers yt-dlp, and any tool that takes a proxy setting.
- *Costs a plugin author:* passing the proxy to every tool and library, some of which cannot use one.
- *Costs Boardtape:* every byte of every download goes through the server's own process. It has to be combined with the operator's own proxy (SRC-5). And if YouTube moves its media to a new host, downloads stop until Boardtape's list is updated.

**E4. A check on every connection of the process,** below the HTTP client. Python can report each connection to a hook, but not which plugin made it, and not those of another process such as yt-dlp. It costs an author nothing, and is not reliable enough to be a control.

### What a plugin that declares nothing gets

- **Refused when it loads.** The author learns at once. But a driver for a local disk or a parser of files has to declare that it contacts nothing.
- **No hosts.** It loads, and its first request through the core's client is refused with a message that names the host and the attribute. `thumbnail_hosts` already works this way: without it, no thumbnail is fetched.
- **Any host, with a warning.** Nothing breaks, and nothing is enforced.

## Decision

Accepted on 2026-12-21 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #328](https://github.com/Boardtape/boardtape/issues/328#issuecomment-7920007372):

> Accepted as recommended.
>
> I accept the limit in decisions 11 and 12: requests that a plugin makes with its own tool or library are declared but not checked. SECURITY.md must say this plainly, so that the check is not taken for more than it is.

**D1 with E1**, and **no hosts** for a plugin that declares none. The decisions below are the decision.

D1 asks an author for one line and follows a pattern they already meet. E1 puts the check where it cannot be forgotten. E3 would cover yt-dlp too, but at a cost to every download, for a program whose arguments Boardtape already controls.

### 1. The declaration

1. **`hosts`** is an optional attribute of every plugin, a `frozenset` of entries. A default may be on the class. An instance whose settings decide the host sets `self.hosts` in its constructor. The core reads it once, after construction.
2. **It names everything the plugin contacts,** through the core's client or any other way, including a tool it runs. The documentation says which part is checked and which is the author's word.
3. **"Configured for" in SEC-5 is read as:** the hosts that the plugin's own code names, together with those that come from the instance's settings. This is why `www.youtube.com` counts, although no operator types it.
4. **`thumbnail_hosts` stays as it is,** with its name. It is not what the plugin contacts, but what the *core* fetches on the plugin's word, at an address that came from the source's data. Folding it into `hosts` would let a recording's metadata point the core at any host the plugin may use, a private one included.
5. **A new helper, `url_host(url)`,** gives the entry for a URL's host: lowercase, in `xn--` form, without brackets, port or trailing dot. It raises `ValueError` for a URL without a usable host. The webhook and Music Assistant players each have code of their own for this today.

### 2. The matching rules

6. **`check_hosts` and `host_declared` stay as they are:** exact names, `*.` wildcards that do not match the bare name, and IP addresses compared as addresses.
7. **No ports and no schemes.** SEC-5 speaks of hosts. A port would make an author list each service of a machine separately, and a scheme would break an ordinary redirect from `http` to `https`. The cost is that a plugin configured for one service on a home server may reach another service on the same machine. A plugin may be stricter, as the webhook player is.

### 3. What the core enforces

8. **`PluginContext.http` is one client per plugin instance,** and refuses a request to a host that is not in `hosts`, on the first address and on every redirect, before it is sent. The refusal is a new SDK error, `HostNotDeclaredError` (`plugin.host_not_declared`), not retryable, which names the host and the attribute. It is not an httpx error, so a plugin that handles network failures does not mistake it for one.
9. **The check keeps the server's proxy settings.** 7.17 tests this, because the obvious way to build it, a custom transport, loses them.
10. **`JobContext.http` leaves the SDK.** The core keeps its own client for its own requests, such as the preview's thumbnail.
11. **Requests made any other way are not checked:** yt-dlp and what it starts, the Music Assistant player's WebSocket, or a storage library. They must be declared. For yt-dlp the control is the one that ADR-0005 built: a page address made from an id, and arguments that cannot add a host, a proxy or a different extractor.
12. **An address is not checked against what its name resolves to,** and a declared private address is allowed. The product owner accepted both limits for v0.1 [on #181](https://github.com/Boardtape/boardtape/pull/181#issuecomment-7867772920).

### 4. Its place in the SDK

13. **`hosts` belongs to `PluginBase`'s documentation, not to its required members,** as `thumbnail_hosts` does for a source. A plugin without it has no hosts.
14. **A bad declaration** on the class quarantines the plugin when it loads, as a bad `thumbnail_hosts` does. A bad one on an instance makes that instance unavailable, with a message that names the entry.
15. **The fakes and the contract suites** apply the same check:
    - `FakePluginContext.http` refuses an undeclared host, once it is told the plugin's hosts, and records the hosts that were asked for.
    - Each suite gives its `make_...` hook the context to build the plugin with, and checks that `hosts` is a valid declaration.
    - Each suite then fails if a request went to a host that is not declared. It cannot see a connection that the plugin opens itself.
    - `FakeSource` declares its synthetic host.
16. **The built-in plugins declare theirs:**
    - the webhook and Music Assistant players, the host of their URL;
    - YouTube, YouTube's own hosts and the sidecar's from `pot_base_url`. 7.17 settles the exact list, from yt-dlp's log of a real run that a person makes, since tests never contact YouTube;
    - local storage and the setlist plugins, nothing.

## Consequences

- **A plugin author** writes one line for each fixed or configured service, and uses one HTTP client in place of two. A plugin written against `0.1.0a3` that uses `ctx.http`, or that declares no hosts, stops working, with an error that says what to add.
- **A source that cannot know its hosts in advance is the hard case.** A podcast feed names files on hosts that change, often through several redirects. Such a plugin has to ask the operator for the hosts in its settings and copy them into `self.hosts`. That is what SEC-5 asks for, and it is a nuisance. There is no entry that means "any host", because a plugin that used it would not meet SEC-5.
- **An operator** sees nothing new. The hosts a plugin declares are not shown in Settings; showing them would be a change request against CFG-4.
- **Cookies are kept apart.** Two instances of one plugin share a client today, and with it any cookies a service sets. They no longer will.
- **`SECURITY.md`** (SEC-10) says three things when it is next updated: what is checked, that a tool's or a library's connections are declared but not checked, and that the resolved address is not checked.
- **SEC-5's wording changed in two ways** while this ADR was open, through the change request [#327](https://github.com/Boardtape/boardtape/issues/327), accepted on 2026-12-21 as PRD-0001 [revision 17](https://github.com/Boardtape/boardtape/pull/331). It now names setlist plugins, so a setlist plugin's declaration counts as any other plugin's does. It also allows the search for Music Assistant that PLY-6 asks for, only when the operator starts it.
- **The plan.** 7.17 builds this after 7.16, as planned. No schema revision is needed. Besides the files the plan names, it touches `jobs/**`, `pipeline/**` and `api/**`, where the job context is made and the core's own client is used. The change to the suites' hooks fits the one that [ADR-0027](0027-library-marker-and-crash-safe-trash.md) makes for storage, and works without it.
- **Worth revisiting** if plugins that run a tool become common, which would bring back E3; if authors of feed plugins find the declaration unworkable; or if Boardtape starts running plugins in a process of their own, where the network could be closed properly.
