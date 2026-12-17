# Spike: Music Assistant scoped rescan and chapters

- **Date:** 2026-12-16
- **Issue:** [#14](https://github.com/Boardtape/boardtape/issues/14), work package 0.3 of the [Phase 1 implementation plan](../plans/phase1-implementation-plan.md#m0-decisions-and-hygiene)
- **Informs:** [ADR-0001, Music Assistant spike](../adr/0001-architecture.md#phase-0-spike-music-assistant-musicsync); PRD-0001 [PLY-5, PLY-6 and PLY-8](../prd/0001-phase1-v0.1.md)
- **Tested against:** Music Assistant **2.10.16** (API schema 65, oldest supported client schema 28), the stable Music Assistant app on Home Assistant OS 18.4 with Core 2026.12.2, in the disposable dev VM. Music Assistant's source at tag `2.10.16` was read alongside.

## Question

ADR-0001 asks whether a `music/sync` over Music Assistant's WebSocket API, authenticated with a long-lived token and scoped to one provider instance:

1. refreshes only the library provider that holds the Boardtape library;
2. returns promptly, rather than blocking until the scan finishes;
3. works with provider instance IDs that a Settings picker can discover.

Issue #14 adds a second question: for a set Boardtape publishes, what does Music Assistant show of its tags and artwork, are its chapters visible or seekable anywhere, and does that depend on the content type of the library folder?

## Pass criteria

From ADR-0001:

- a scoped sync picks up a new file;
- provider IDs can be listed;
- the protocol is documented, including the version-compatibility notes.

The second question has no pass criterion: it records what Music Assistant does, for the product owner to judge.

## Method

1. **The instance.** The dev VM described in the Home Assistant development VM guide, with the stable Music Assistant app. Music Assistant listens on port 8095 of the VM; an SSH tunnel made it `127.0.0.1:18095` on the test machine. It had one Filesystem (local disk) provider on `/media/boardtape-test`, holding generated tones by made-up artists. During the spike two more were added through Music Assistant's interface: `/media/boardtape-other` (content type *Music*) and `/media/boardtape-books` (content type *Audiobooks*).
2. **The client.** [`scripts/spikes/music_assistant_ws.py`](../../scripts/spikes/music_assistant_ws.py) connects, authenticates and sends commands. Its `sync` command sends a scoped `music/sync`, times the reply, then reads the library every 0.25 s until the expected album appears, and checks that albums put in other folders did not. It records every message in a transcript with the token redacted. The token lived in a file outside the repository.
3. **The media.** [`scripts/spikes/music_assistant_media.py`](../../scripts/spikes/music_assistant_media.py) renders two sets with Boardtape's own rendition code from a synthetic setlist: 6 minutes, 4 chapters at 90-second intervals (one chapter title with a non-ASCII letter), tags from `apply_tags` and `set_tags_from_setlist`, a cover from `normalize_artwork`, and a CUE sheet from `render_cue`. **Set 005** has a `cover.jpg` and a CUE sheet beside the audio, as PUB-1 publishes a set with a tracklist. **Set 006** has the same cover embedded in the file and nothing beside it. The script also writes five 30-second single-track albums for the timing and scope runs. Files were copied into a staging folder on the VM outside every library folder, then moved into a library folder with `mv` (a rename, as Boardtape publishes) just before each sync.
4. **The interface.** A person checked what Music Assistant's web interface shows for each set and played them with its built-in web player.

## Outcome

**All three pass criteria are met.** A sync scoped to one provider instance picks up a new file, and a removed one, in under half a second on this small library. It replies in about 50 ms, without waiting for the scan. It leaves other library folders unscanned. Provider instances can be listed with the fields a picker needs, although the folder path is not among them.

**Chapters depend on the folder's content type and on the CUE sheet:**

| Library folder content type | Set with CUE sheet beside it (005) | Set with chapters only in the file (006) |
|---|---|---|
| Music | An album with one track per CUE track. The audio file itself is hidden. Each track plays from its own start. | One track of the whole set. **Chapters are invisible**, and playback offers no chapter seek. |
| Audiobooks | One audiobook with a chapter list read from the file; the CUE sheet is ignored. Choosing a chapter, and the player's skip buttons, move between chapters. | The same as with a CUE sheet. |

Whether invisible chapters in a music folder matter for launch is a [decision for the product owner](#for-the-product-owner).

## The protocol

### Connecting and authenticating

The WebSocket endpoint is `ws://<host>:8095/ws`. The Music Assistant app uses the host's network, so on Home Assistant OS the port is on the machine's own address; ADR-0001's `ws://host/ws` omits the port. `GET http://<host>:8095/info` returns the same server information without authentication.

On connect, the server sends its information unprompted:

```json
{"server_id": "be79df68…", "server_version": "2.10.16", "schema_version": 65, "min_supported_schema_version": 28,
 "base_url": "http://192.168.150.10:8095", "homeassistant_addon": true, "onboard_done": true,
 "name": "Music Assistant (d5369777-music-assistant)", "status": "running", "internal_url": "http://192.168.150.10:8095",
 "external_url": null, "has_remote_access": false}
```

The client's first message must be `auth`:

```json
{"message_id": "1", "command": "auth", "args": {"token": "<token>"}}
```

Success returns `{"message_id": "1", "result": {"authenticated": true, "user": {"user_id": "…", "username": "dev", "role": "admin", …}}}`. A bad token returns:

```json
{"message_id": "1", "error_code": 23, "details": "The access token is invalid or has expired."}
```

Every later command has the form `{"message_id": "<id>", "command": "<name>", "args": {…}}` and gets `{"message_id": "<id>", "result": …}` or `{"message_id": "<id>", "error_code": <n>, "details": "…"}`. Events arrive on the same connection as `{"event": "<name>", "object_id": …, "data": …}`.

**The token.** A long-lived token is created in Music Assistant's own interface: *Profile → Security → Long-lived access tokens → Create new token*. Three things found here belong in Boardtape's documentation and error messages:

- **A Home Assistant token is not a Music Assistant token.** Home Assistant's profile has a page with the same name and wording. Its tokens are JWTs too, and Music Assistant rejects them with error 23. The first attempt in this spike used one by mistake.
- **The token must belong to an administrator.** `music/sync` requires the `library.manage` scope. In 2.10.16 only the built-in `admin` role holds it; `user`, `guest` and `service` do not. *This was read from the 2.10.16 source (`ROLE_SCOPES` in `auth_middleware.py`, and the `music/sync` declaration), not tested with a non-admin token.*
- **It expires after one year.** The token's `exp` claim is 365 days after creation, although the interface says long-lived tokens last 10 years. A Boardtape install keeps working for a year, then gets error 23 on every sync.

### Listing provider instances

`providers` lists every loaded provider instance. With `{"provider_type": "music"}` it lists only music sources:

```json
{"message_id": "4", "command": "providers", "args": {"provider_type": "music"}}
```

Each instance has `instance_id`, `domain`, `name`, `type`, `available`, `is_streaming_provider`, `lookup_key` and `supported_features`. On the test instance:

| `instance_id` | `domain` | `name` |
|---|---|---|
| `builtin` | `builtin` | Music Assistant |
| `ambient_sounds` | `ambient_sounds` | Ambient Sounds |
| `filesystem_local--oyFC2Uu2` | `filesystem_local` | Filesystem (local disk) [boardtape-test] |
| `filesystem_local--X393Jykg` | `filesystem_local` | Filesystem (local disk) [boardtape-other] |
| `filesystem_local--tP9zHKbn` | `filesystem_local` | Filesystem (local disk) [boardtape-books] |

- **The folder path is not available.** Neither `providers` nor `config/providers/get` returns it; the path is kept with the provider's setup data, and `config/providers/get_value` with `key: "path"` fails with error 999. Music Assistant's interface offered no name for a new folder.
- **The name carries the folder's last component, but only when there are several instances.** With one Filesystem provider its `name` was plain "Filesystem (local disk)"; once there were three, each was suffixed with its folder name in brackets. `config/providers` reports the same in `default_name`, and `name` there is `null` unless the user renamed the instance.
- **The content type** is a value of the instance's configuration: `config/providers/get_value` with `{"instance_id": …, "key": "content_type"}` returns `"music"`, `"audiobooks"`, `"podcasts"` or `"sound_effects"`.
- **The top-level folders** of an instance can be listed with `music/browse` and `{"path": "<instance_id>://"}`. A picker could show them to help tell instances apart.
- Other file-based domains in 2.10.16 are `filesystem_smb`, `filesystem_nfs`, `filesystem_cloud`, `filesystem_google_drive` and `filesystem_onedrive`. Only `filesystem_local` was tested.

### The scoped sync

```json
{"message_id": "3", "command": "music/sync", "args": {"providers": ["filesystem_local--oyFC2Uu2"]}}
```

Both arguments are optional lists: `providers` (instance IDs) and `media_types` (`artist`, `album`, `track`, `playlist`, `audiobook`, `podcast`, `radio`). Omitted, each means all. The reply is a list of the background tasks started, one per media type the instance supports and has enabled for sync (its `library_sync_<type>s` settings); each has an `id` such as `music_sync_filesystem_local--oyFC2Uu2_track`, a `status` of `running` or `success`, and a `schedule`. When the scan ends, the server sends `{"event": "music_sync_completed", "object_id": null, "data": null}`, and `tasks_updated` events carry each task's log, which states how many files changed (`Found 1 changed/new items to process for …`).

Measured on the test machine through an SSH tunnel:

| Run | Change | Reply | `music_sync_completed` | In the library |
|---|---|---|---|---|
| 1 | one new album | 0.048 s | 0.93 s | (missed by the client, see below) |
| 2 | one new album | 0.054 s | 0.36 s | 0.41 s |
| 3 | one new album in the synced folder, another in a second folder | 0.052 s | 0.35 s | 0.40 s |
| 4 | the second folder, synced next | 0.051 s | 0.35 s | 0.40 s |
| 5 | both rendered sets (music folder) | 0.049 s | 0.37 s | 0.42 s |
| 6 | both rendered sets (audiobooks folder) | 0.021 s | 0.34 s | (see below) |
| 7 | one album removed, one added; `media_types: ["track"]` | 0.025 s | 0.34 s | 0.38 s; the removed album was gone |

- **Scoping.** In run 3 the album in the other folder stayed out of the library for the 20 seconds the client watched after the sync, and that folder's task logs kept the time of its previous scan. Run 4 then found it. The scoped sync scans one instance only.
- **Media types.** For a music folder, `media_types: ["track"]` was enough: the filesystem provider imports albums and artists while it syncs tracks, and processes removals in the same pass. For an audiobooks folder the task is `audiobook`, and a sync limited to `track` would start nothing there. Sending `providers` alone, without `media_types`, works for both.
- **Scale.** The library held under 20 files. The scan walks the whole folder and skips unchanged files by checksum, so its duration grows with the library, but the reply does not wait for it. A large library was not timed.
- **A sync sent while another runs** was not tested.
- **Periodic sync.** Each task's `schedule` is every 12 hours. Without a scoped sync, a new set would appear within 12 hours.
- **`music/search` is cached.** Run 1 was missed because the client polled `music/search`, which returned its cached empty result for the same query throughout. A client that checks for a published item must use `music/<type>s/library_items` with `search`, as the client now does. In run 6 the client waited out its timeout for another reason, fixed since: the same names were already in the library from the music folder. The audiobooks were there at once.

### Version compatibility

- The server announces `schema_version` and `min_supported_schema_version` on connect, and in `/info`. A client can refuse a server older than the schema it was written for.
- 2.10.16 accepts `token` or the older `access_token` in the `auth` arguments.
- In Music Assistant's current development branch (2.11 release candidates, December 2026), `music/sync` has the same arguments and reply, and still requires `library.manage`. Its source also retires the separate remote-share provider in favour of folders of the local one, so instance domains may change after 2.10.
- Only 2.10.16 was run.

## A published set in Music Assistant

What Music Assistant read from the two rendered sets, from the API and the interface.

**Music folder, set 005 (CUE sheet and `cover.jpg`).** An album *Synthetic Set 005* by *Synthetic Performer Delta* (the album artist tag), year 2026, with four 90-second tracks titled and credited from the CUE sheet (*Opening Tone* by *Synthetic Artist One*, and so on; the non-ASCII credit is intact). The 6-minute file is not shown on its own: the filesystem provider skips an audio file that has a CUE sheet of the same name. Each track carries the genre *DJ Set* and the cover from `cover.jpg`. Playing track 3 started at the third tone.

**Music folder, set 006 (embedded cover, no sidecars).** An album *Synthetic Set 006* holding one 6-minute track, titled from the title tag (*Synthetic Performer Delta at Synthetic Venue (Synthetic Set 006)*), genre *DJ Set*, with the embedded cover. The track's metadata has no chapters, and the interface showed none: no list, and no markers on the seek bar or in the now-playing view.

**Both, in a music folder.** The album's genre is empty unless the instance's *propagate track genres* setting is on (off by default), and only the year of the date tag survives. The album type was *unknown*. The sets generated for the dev VM guide, whose titles contain the word "Live", showed as type *Live*; why was not investigated. Boardtape's `YOUTUBE_ID` and `TRACKLIST_URL` tags are not shown.

**Audiobooks folder, both sets.** One audiobook each, named from the album tag, with the performer as author, the genre *DJ Set*, the cover (from `cover.jpg` for set 005, embedded for set 006), and a chapter list read from the file: four chapters, 0–90 s, 90–180 s, 180–270 s and 270–360 s, titled *Synthetic Artist One - Opening Tone* and so on. The CUE sheet is ignored here. In the interface, choosing chapter 3 jumped to the third tone, and the player's skip buttons moved between chapters. The jump landed about a second early, in the end of the previous chapter, and the progress display reset to the chapter's start; the cause was not investigated.

**The same files in two folders** appear twice: as an album in one and an audiobook in the other.

## Not covered

- A non-admin token, a token past its expiry, and a revoked token (the admin requirement is from the source).
- Libraries of realistic size, and a sync sent while another runs.
- SMB, NFS and cloud folders; only `filesystem_local` was used.
- Continuous playback across CUE tracks, which Music Assistant streams as segments of one file: whether it is gapless was not checked.
- Republishing a set in place (a changed file under the same name). Music Assistant's development source re-reads a file whose checksum changed and overwrites the library entry, including edits made in Music Assistant, as PLY-8 already assumes; 2.10.16 was not checked.
- Reaching Music Assistant from another Home Assistant app, and finding it without its address (PLY-6). The `/info` reply's `homeassistant_addon` and `base_url` may help; work package 6.3 covers it.
- Arm64, and any Music Assistant version but 2.10.16.

## Consequences

For work package 6.3, the Music Assistant player:

- Send `music/sync` with `providers: [<instance id>]` and no `media_types`, so it works for a music or an audiobooks folder. Treat a reply of a task list as success; do not wait for `music_sync_completed`.
- Ask for an **administrator's** Music Assistant token, and say in Settings and in the documentation that it is Music Assistant's, not Home Assistant's. Report error 23 as "the Music Assistant token is invalid or has expired", since it will expire after a year.
- Build the picker from `providers` with `provider_type: "music"`, offering the `filesystem_*` domains, showing `name` and, where it helps, the top-level folders from `music/browse`. The path itself cannot be shown.
- Check `schema_version` on connect.

## For the product owner

PLY-5 can be met as written: a rescan scoped to Boardtape's library works and is fast, so no choice between a full rescan and a delay is needed.

Chapters are another matter. In a Music Assistant folder of content type *Music*, which is the default, an embedded chapter is invisible. What a listener sees depends on two things Boardtape does not decide alone:

1. **With the CUE sheet PUB-1 already publishes,** a set appears as an album with one track per tracklist entry. Each can be played and skipped to, but there is no single track for the whole set.
2. **Without a CUE sheet** (a set with no tracklist, or if the CUE sheet were left out), a set is one track with no chapters.
3. **If the user sets the folder's content type to *Audiobooks*,** a set is one item with a chapter list, seek and skip, whether or not there is a CUE sheet. It is then listed under *Audiobooks*, not *Music*, and Music Assistant treats it as a book. That is a Music Assistant setting the user chooses when adding the folder.

Whether this matters for launch, and which of these the documentation should recommend, is yours to decide; this report does not.

**Decided (2026-12-16):** chapters missing from a *Music* folder do not block the launch, and the documentation recommends the *Music* content type, where a listener gets case 1. The product owner's decision is on [#57](https://github.com/Boardtape/boardtape/issues/57) and recorded as [PD-15](../prd/0001-phase1-v0.1.md#62-decisions-made-here) in PRD-0001.
