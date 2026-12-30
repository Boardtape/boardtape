# The webhook player

The exact settings and signature of the `webhook` player, for people who write a receiver or call the API. To set one up on the Settings screen, follow [Notify Jellyfin, Plex or Navidrome](https://docs.boardtape.org/users/how-to/notify-a-media-server/) on the documentation site. The server tests run the examples on this page, so what it shows works.

The `webhook` player sends one HTTP request per batch of changes, as signed JSON or as a request you design.

In Settings, *Players*, the *Webhook* link under *Add a player* opens a form with a field for each setting below: *Mode*, *Address* (`url`), *Method*, *Headers*, *Body*, *Secret* and *Time limit in seconds* (`timeout_seconds`). The examples are written as the body of `POST /api/v1/plugins/instances`. In the form, give each header a line of its own, as `name: value`; for Jellyfin, for example, `Authorization: MediaBrowser Token="${secret}"`. Put the token, key or password in *Secret*, never in another field.

**Signed JSON** is the default. It needs a `secret` of at least 16 characters, which your receiver also holds (`openssl rand -hex 32` makes a good one):

```json
{"kind": "player", "plugin": "webhook", "name": "My receiver",
 "config": {"url": "http://192.168.1.20:8080/boardtape"},
 "secrets": {"secret": "<your secret>"}}
```

Boardtape sends a `POST` with a JSON body like this, where `type` is `test` and `changes` is empty for a test notification:

```json
{"id": "4f1c...", "type": "publications.changed", "timestamp": 1797700000,
 "changes": [{"event": "publication.created", "publication_id": "12", "storage_id": "1",
              "paths": {"audio": "Artist/2026-03-01 Set/Set.m4a", "cue": "Artist/2026-03-01 Set/Set.cue"},
              "previous_paths": {}}]}
```

`event` is `publication.created`, `publication.updated`, `publication.moved` or `publication.deleted`. A performance moved to the library's trash sends `publication.deleted`, with its old paths in `previous_paths` and an empty `paths`. `paths` and `previous_paths` are paths inside the library. Three headers come with it: `Boardtape-Delivery` (the `id`), `Boardtape-Timestamp` (the `timestamp`, in Unix seconds) and `Boardtape-Signature`, which is `v1=` followed by the hex HMAC-SHA256 of the timestamp, a `.`, and the raw body, keyed with the secret. To accept a delivery, a receiver:

1. computes the HMAC over the body exactly as it received it, before parsing it, and compares it with the signature in constant time;
2. rejects a timestamp more than five minutes from its own clock;
3. rejects a delivery id it has already accepted in the last five minutes.

The first shows that the delivery came from your Boardtape and was not altered; the other two refuse one that someone captured and sent again. Every delivery has a new id, retries included. In Python:

```python
import hashlib, hmac, json, time

seen: dict[str, int] = {}


def accept(headers, body: bytes, secret: str) -> dict:
    timestamp = int(headers["Boardtape-Timestamp"])
    expected = (
        "v1="
        + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(expected, headers["Boardtape-Signature"]):
        raise ValueError("bad signature")
    if abs(time.time() - timestamp) > 300:
        raise ValueError("stale")
    delivery = headers["Boardtape-Delivery"]
    if delivery in seen:
        raise ValueError("replayed")
    seen[delivery] = timestamp  # forget entries older than five minutes
    return json.loads(body)
```

Answer with any `2xx` status. A timeout, a failed connection, `408`, `425`, `429` and any `5xx` may be retried, after `Retry-After` if you send one. A redirect or any other status is a failure that a retry would not fix.

**A templated request** (`"mode": "template"`) is for a media server with its own refresh endpoint. Set `method` (`GET`, `POST`, `PUT` or `PATCH`; `POST` by default), `url`, and optionally `headers` and `body`. In each, `${name}` is replaced by a variable: `${secret}`, `${count}` (the number of changes, 0 for a test), `${delivery_id}`, `${timestamp}` and `${payload}` (the signed mode's JSON body). Write `$$` for a literal `$`. Variables may appear in the URL's path and query, where their values are percent-encoded, but not in its host or port. Put a token or password in `secret`, which is stored encrypted, never in the URL or a header directly. A body is sent as `application/json` unless a `Content-Type` header says otherwise. Only the status of the answer is read.

- **Jellyfin**, with an API key from *Dashboard*, *API Keys* (under *Advanced* in the dashboard's menu, which a narrow window hides behind its menu button):

  ```json
  {"mode": "template", "method": "POST", "url": "http://192.168.1.20:8096/Library/Refresh",
   "headers": {"Authorization": "MediaBrowser Token=\"${secret}\""}}
  ```

  Do not use `?api_key=` in the address, as older guides show. Jellyfin 12 refuses it unless its legacy authorization is turned on, and a key in the address is not stored encrypted.

- **Plex**, with your Plex token and the number of the library section that Boardtape publishes to (from `/library/sections`):

  ```json
  {"mode": "template", "method": "GET", "url": "http://192.168.1.20:32400/library/sections/3/refresh",
   "headers": {"X-Plex-Token": "${secret}"}}
  ```

- **Navidrome**, with an administrator's user name, and their password as the secret:

  ```json
  {"mode": "template", "method": "GET",
   "url": "http://192.168.1.20:4533/rest/startScan?u=admin&p=${secret}&v=1.16.1&c=boardtape&f=json"}
  ```

  Navidrome answers `200` even when the password is wrong, so a test notification reports it as delivered: check that a scan started.

`timeout_seconds` (10 by default, at most 60) is how long to wait for an answer in either mode.
