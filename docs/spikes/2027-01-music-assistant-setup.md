<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: adding the folder in Music Assistant, and asking whether a recording is listed

- **Date:** 2027-01-01
- **Issue:** [#649](https://github.com/Boardtape/boardtape/issues/649), in [M8](../plans/phase1-implementation-plan.md#m8-hardening-and-release)
- **Informs:** [PRD-0001](../prd/0001-phase1-v0.1.md) SETUP-6, PLY-5 and PLY-6, and work package 8.9 ([#645](https://github.com/Boardtape/boardtape/issues/645))
- **Tested against:** Music Assistant **2.11.2** (API schema 133) on the [development VM](../development/home-assistant-dev-vm.md), with an administrator's token
- **Read, not run:** Music Assistant's source at 2.10.0, 2.10.16, 2.11.0 and 2.11.2, and its public documentation
- **Earlier spike:** [Music Assistant scoped rescan and chapters](2026-12-music-assistant-sync.md)

This report changes no product, no PRD and no ADR. Its two draft change requests were opened at the product owner's request once the report was written: [#656](https://github.com/Boardtape/boardtape/issues/656) and [#657](https://github.com/Boardtape/boardtape/issues/657). Neither is decided.

## Answer

| | Can Boardtape do it? | From | Propose it? |
|---|---|---|---|
| **Add the folder** | Yes, with two commands, in about 0.1 s. | 2.10 has the commands. Doing it safely needs 2.11. | **Yes**, as a Should, inside Home Assistant with Music Assistant 2.11 or later. The instructions stay for every other case. [Draft](#draft-1-choose-the-folder-and-offer-to-add-it) |
| **Say whether a recording is listed** | Yes, exactly, by the file's path. A new file was listed 0.1 to 0.2 s after the rescan on a small library. | 2.10 | **Yes**, for `0.1.0`, as part of 8.9. [Draft](#draft-2-say-listed-only-when-it-is) |

Two more findings matter:

- **From 2.11, Music Assistant says which folder a source reads.** Boardtape can then choose the source by itself. This needs the first half of draft 1, and is worth having even if Boardtape never adds a folder.
- **A rescan can be lost today.** If Boardtape asks for one while Music Assistant is already scanning that source, Music Assistant answers as usual and does not scan again. See [A rescan sent during a scan](#a-rescan-sent-during-a-scan).

## Method

1. **Reading.** The commands, their scopes and their checks, in the source of the four versions. What is a public interface, in the documentation and in the command reference that every server publishes at `/api-docs`.
2. **Trying.** A small WebSocket client, kept out of the repository, ran each command on the VM. Recordings were synthetic, in `/media/boardtape-spike-649`: one set with a CUE sheet and one without, rendered with Boardtape's own code, and 601 one-second files to make a scan last long enough to interrupt.
3. **Cleaning up.** Every source the spike added was removed with the command described below, and the folder was deleted. The VM's two existing Local files sources were not changed. A search of the library for the spike's names then found nothing.

In the examples, `<id>` is a source's instance ID, such as `filesystem_local--oyFC2Uu2`. Messages have the form that [the earlier spike](2026-12-music-assistant-sync.md#connecting-and-authenticating) describes.

## 1. Adding a folder

**Yes.** Adding a source is a short conversation, called a setup flow. Start it:

```json
{"command": "config/providers/setup", "args": {"provider_domain": "filesystem_local"}}
```

The answer is a form with a `flow_id` and two fields, `content_type` and `path`. Send the values:

```json
{"command": "config/flows/submit", "args": {"flow_id": "<flow>",
 "values": {"content_type": "music", "path": "/media/boardtape"}}}
```

The source exists when the answer has `"type": "finish"`. Its `result` holds the new `instance_id`, which `music/sync` can use at once. Both commands together took 0.09 s on 2.11.2.

`config/providers/save` is not a way to do this. It answers "Adding a provider is only possible through the setup flow".

**Scope.** Read from the source. Only an administrator's token was tried.

| | `config/providers/setup` needs | Who has it |
|---|---|---|
| 2.10.0, 2.10.16 | `config.providers.write` | administrators |
| 2.11.0, 2.11.2 | `config.providers.own` | administrators and ordinary users. A source that an ordinary user adds is private to them. |

Boardtape already needs an administrator's token for `music/sync` (`library.manage`), so it needs no new permission. In 2.11 a source that an administrator adds is for the whole home.

**Is it a supported interface?** It is public, but not promised to stay the same.

- Music Assistant's [API page for developers](https://contributors.music-assistant.io/api/) says that its own interface, its apps and the Home Assistant integration use this same API, and invites others to build on it. It asks clients to check `schema_version`.
- Every command in this report is in the VM's own command reference at `/api-docs`. Nothing there sets these commands apart from the others.
- The setup flow commands are documented on a page for [people who write providers](https://contributors.music-assistant.io/providers/setup-flows/), not for clients. [The user documentation of the API](https://www.music-assistant.io/api/) covers `music/sync` but not adding a source.
- No page found promises stability, or marks any command as internal.
- A comment in the source says that `MIN_SCHEMA_VERSION` rises only when an existing command or model breaks. It is 28 in all four versions. The form inside a flow is not covered by that: between 2.10 and 2.11 it gained a second step, and the type of `path` changed.

A client must therefore read each step and stop at one it does not know, not assume the order above.

## 2. Doing it safely

What 2.11.2 did, and what the source of 2.10.16 says:

| Case | 2.11.2, tried | 2.10.16, read |
|---|---|---|
| The folder does not exist in Music Assistant's container | The form comes back with the error "The folder ... does not exist." Nothing is created. | The same form with an error. The source is created, fails to load and is removed again. |
| The folder is outside Music Assistant's storage (`/etc`), or the path is relative | Refused: "... is not in a storage location you can use." | No such check. |
| A source reads that folder already | A second form, `overlap`, with a warning and two choices, `use_folder` and `choose_another`. Nothing is created until it is answered. | **No check. A second source is added.** |
| Done twice, and `use_folder` chosen | Two sources with the same name and folder. The library showed one album, linked to both. | The same, without being asked. |
| A content type that does not exist | **Accepted.** The source was created with the content type `nonsense`. | Not checked. |
| The flow is left unfinished | `config/flows/abort` ends it, and nothing is created. Otherwise it ends after 15 minutes without use (read). | The same (read). |
| A second flow is started by the same user | The first one ends. Its next command fails with "Unknown (or finished) setup flow". | One flow per kind of source, whoever starts it (read). |

`overlap` also appears for a folder inside a source's folder, or around it (read). The two paths `.../music` and `.../music/` counted as the same folder (tried).

The last row has a side effect. If the person has Music Assistant's own *Add* dialog open for Local files, Boardtape's flow ends it when the token is that person's.

**Undoing it.**

```json
{"command": "config/providers/remove", "args": {"instance_id": "<id>"}}
```

This took 0.05 to 0.07 s. The source and its library entries were gone at once, and the files were not touched. A second removal fails with "Provider ... does not exist". There is no confirmation and no undo, so Boardtape should only ever remove an ID that it added itself.

Adding a second source also changes what a person sees: with one Local files source its name is "Local files", and with two each name gains its folder in brackets (read).

## 3. Is a recording listed?

**Yes, by path.** Music Assistant identifies a file by its path inside the source's folder, and one command looks it up in the library:

```json
{"command": "music/get_library_item", "args": {"media_type": "track",
 "item_id": "<path inside the folder>", "provider_instance_id_or_domain": "<id>"}}
```

The result is the library item, or `null` when it is not listed. It needs `library.read`. What to ask for depends on the content type and the CUE sheet:

| Source | Published files | `media_type` | `item_id` |
|---|---|---|---|
| *Music* | with a CUE sheet | `track` | `<folder>/<name>.cue::track01` |
| *Music* | no CUE sheet | `track` | `<folder>/<name>.m4a` |
| *Audiobooks* | either | `audiobook` | `<folder>/<name>.m4a` |

- With a CUE sheet in a *Music* source, the audio file itself is never listed: its path gave `null`. So did a track number past the end of the sheet.
- The `::track01` ending is made by Music Assistant. It is the same in all four versions, but no documentation mentions it.
- A path with spaces, accents, brackets, an apostrophe and an ampersand was found.
- When the source reads a folder above the library, the path starts with the folders between them: `music/<folder>/...` was found in a source that read the parent.
- The item's `uri`, such as `library://track/71`, names the item in Music Assistant. Whether it can open the item in the interface was not checked.

**By tags** is weaker. `music/albums/library_items` with `search` and `provider` finds a title in one source, but two recordings can share a title. Use `music/audiobooks/library_items` for *Audiobooks*.

**How long after the rescan.** On 2.11.2, through an SSH tunnel:

| Case | Listed after | Scanning task finished after |
|---|---|---|
| New recording with a CUE sheet | 0.17 s | 0.30 s |
| New recording without one | 0.11 s | 0.18 s |
| Source just added, `music/sync` sent at once | 0.18 s | 0.27 s |
| Source just added, no `music/sync` sent | 10.2 s | not measured |
| *Audiobooks* source just added | 2.05 s | 2.06 s |
| File removed (no longer listed) | 0.10 s | 0.11 s |
| Title changed in the CUE sheet | 0.24 s | not measured |
| 600 new one-second files | not measured | about 24 s |

The library was small. A large real one was not timed. Only new and changed files are read, but every scan walks the whole folder.

**How Boardtape knows that the scan has finished.** `music/sync` answers with one task for each media type, and `tasks/get` with a task's ID gives its `status`:

```json
{"command": "tasks/get", "args": {"task_id": "music_sync_<id>_track"}}
```

- The tasks that scan are `track` and `playlist` for a *Music* source, and `audiobook` for an *Audiobooks* source. The `artist` and `album` tasks do nothing for a folder, and can say `success` before the scan starts.
- In a *Music* source `track` and `playlist` each scan the whole folder, one after the other. The scan has finished when both have.
- `tasks/get` needs `system.read`, which an administrator has.
- The event `music_sync_completed` is less use: it names no source, and comes only when no source at all is being scanned.

Boardtape does not need the end of the scan to say "listed": it can ask for the recording once a second until it appears. It needs the end to say "not listed".

### A rescan sent during a scan

Music Assistant does not queue a rescan for a task that is already running. It answers `music/sync` normally, with the status `running`, which is also the usual answer. 2.10.16 has the same code.

| Source | A file was published, and a rescan sent, during the scan | Result on 2.11.2 |
|---|---|---|
| *Audiobooks* | 18 s into a scan of 26 s | **Not listed** when the scan ended, nor 14 s later. The next scan was 12 hours away. One more `music/sync` listed it in 0.3 s. |
| *Music* | 18 s into a scan of 26 s | Not listed when the `track` task ended. Listed when looked up 8 s later. |

The *Music* source is saved by its second scan, the `playlist` task. By the same reading it is not saved when the file arrives during that second scan, or when importing playlists is turned off for the source. Neither was tried.

Today's player treats the answer as delivered, so in this case it reports success and the recording can stay unlisted for up to 12 hours, or until the next publication. That falls short of PLY-5 as written and is a bug to fix, not a requirement to change. Either of these would close it:

- check the scanning task before sending, and if it is running, wait for it to end and then send;
- look the recording up after the scan, and send one more rescan if it is missing.

It was found here with direct commands. It was not reproduced through Boardtape.

## 4. Which source reads the library?

**From 2.11, Music Assistant says so:**

```json
{"command": "storage/source_folder", "args": {"instance_id": "<id>"}}
```

```json
{"path": "/media/boardtape", "location": {"...": "..."}}
```

It gave the right path for every source the spike added. It needs `config.providers.read` or `config.providers.own`. It works for `filesystem_local` only, which from 2.11 includes network shares.

Inside Home Assistant both apps see the shared media folder as `/media`, so the paths can be compared directly. A source reads the library when its path is the library's folder or a folder above it. Elsewhere the two containers may name one folder differently, and a path that does not match proves nothing.

**On 2.10 there is no such command.** `config/providers/get_value` with the key `path` fails, as the earlier spike found. A surer way than comparing names exists: make a folder with a unique name in the library and look for it with `music/browse`, which reads the disk and needs no scan. It was seen at once in a *Music* source on 2.11.2. It has two drawbacks:

- It writes to the library, where other media servers can see it.
- It does not work for *Audiobooks*. There `music/browse` lists the books in the library, not the folders.

For 2.10 the list to choose from that PLY-6 has today is the better answer.

The second drawback also affects today's list: for an *Audiobooks* source, what Boardtape shows as "top-level folders" are recordings.

## 5. Versions

| | 2.10.0 and 2.10.16 (read) | 2.11.0 (read) and 2.11.2 (tried) |
|---|---|---|
| API schema | 63 and 65 | 133 |
| Add a source with a setup flow | yes | yes |
| Warn about a folder that is already read | no | yes |
| Remove a source | yes | yes |
| `storage/source_folder` | **no** | yes |
| `music/get_library_item` by path | yes | yes |
| `tasks/get` | yes | yes |
| Rescan dropped while one runs | yes | yes |

Boardtape accepts schema 65 and later. Versions between those four were not read, and the documentation already names 2.11.3. To tell 2.11 from 2.10, check for a schema of 133 or later; the schema at which each command appeared was not traced.

## Recommendation

### Adding the folder: propose it, with limits

It removes one of the two tasks a person does by hand in Music Assistant, and the one where the earlier audit saw a wrong choice offered ([finding O-16](2026-12-ux-redesign.md#seen-on-the-development-vm): the dialog opens with all of `/media` ticked).

- **Only inside Home Assistant, with 2.11 or later.** Elsewhere Boardtape cannot know the path that Music Assistant uses. On 2.10 it cannot see that a source reads the folder already, and Music Assistant adds a duplicate without asking.
- **Only when asked.** It changes another product's settings, so a person presses a button that says what will be added.
- **Only when no source reads the folder.** If one does, choose it. If `overlap` appears all the same, abort the flow.
- **Fall back to the instructions** at any step that is not recognized. The commands carry no promise of stability, so 8.9 needs the instructions in any case.

That last point settles the order: build 8.9 with the instructions, then add this. If time is short it can be left out of `0.1.0` and nothing else changes, which is why the draft says Should.

### Whether a recording is listed: propose it for `0.1.0`

It works on every supported version, needs no new permission and reads only. It lets SETUP-6's last step say "Your recording is in Music Assistant" when that is true. The steps:

1. Send `music/sync`.
2. Look the recording up once a second.
3. If it is listed, say so.
4. If the scan ends and it is not listed, send one more rescan and look again.
5. If it is still not listed, or nothing answers in time, say that Music Assistant was asked to rescan, and where the recording will appear.

SETUP-6 may already cover this ("Each step checks what it set and says the result"). The draft makes it something a test can check. If the product owner reads SETUP-6 that way already, no change request is needed.

## Draft change requests

As drafted for the *Requirement change request* form. The issues are what the product owner decides on.

### Draft 1: choose the folder, and offer to add it

Opened as [#656](https://github.com/Boardtape/boardtape/issues/656).

**Requirement:** PRD-0001 PLY-6, and a new PLY-9

**What was found:** Music Assistant 2.11 says which folder each Local files source reads, and lets an administrator's token add one ([this report](#1-adding-a-folder)). Today a person adds the folder by hand, then chooses it from a list in Boardtape.

**Proposed change:** the two parts can be decided separately.

> **PLY-6 (Must).** Inside Home Assistant, when Music Assistant says which folder each of its library sources reads and exactly one reads the library, Boardtape chooses that source and says which it is. In every other case it lists the sources to choose from, so no one types an identifier. On Home Assistant OS, a Music Assistant installed as a Home Assistant app is found and offered without the user entering its address.

> **PLY-9 (Should).** Inside Home Assistant, when no Music Assistant library source reads the library, Boardtape offers to add one, and says what it will add before it does. It never adds a folder that a source already reads, and never changes or removes a source that it did not add. Where Music Assistant does not support this, or refuses, Boardtape says how to add the folder by hand.

A user would notice: after they paste the token, one button adds the folder, and there is no second choice to make.

**Effect on work already done or planned:** the Music Assistant player and its tests against a recorded exchange; the players' section of Settings; the Music Assistant step of 8.9 (#645). The documentation keeps the steps by hand. No new permission, host or stored secret. Adding the folder is outside the [decided cut for `0.1.0`](https://github.com/Boardtape/boardtape/issues/393#issuecomment-8293960054), so accepting PLY-9 for `0.1.0` changes that cut. Size: S for PLY-6, S to M for PLY-9.

### Draft 2: say "listed" only when it is

Opened as [#657](https://github.com/Boardtape/boardtape/issues/657).

**Requirement:** PRD-0001 SETUP-6

**What was found:** Music Assistant 2.10 and later can be asked whether one published file is in its library ([this report](#3-is-a-recording-listed)). Today Boardtape knows only that Music Assistant answered the request to rescan.

**Proposed change:** after "Its last step says where the recording is and offers to give it chapters.", add:

> With Music Assistant, it says that the recording is listed there only when Music Assistant lists it. Otherwise it says that Music Assistant was asked to rescan, and where the recording will appear.

A user would notice: the last step states a fact they can check, not a hope.

**Effect on work already done or planned:** the last step of 8.9 (#645), and a lookup in the Music Assistant player. No ADR changes. Size: S.

## Not checked

- **Any Music Assistant but 2.11.2.** Everything about 2.10 and 2.11.0 is from the source.
- **The needed role.** No token of an ordinary user was available, so the scopes are from the source.
- **A large library,** and how long a scan of one takes.
- **Network shares, cloud folders, and Music Assistant outside Home Assistant.**
- **The screens.** Nobody looked at Music Assistant's interface during the trials, or played anything.
- **What a person loses** when a source is removed: favorites, playlists and play history that point to its items.
- **The lost rescan through Boardtape itself,** and in a *Music* source with playlist import turned off.

## Follow-ups

Neither is opened as an issue.

1. **Bug, PLY-5:** a rescan sent while Music Assistant is scanning is lost, and Boardtape reports it as delivered. Best fixed with the lookup of draft 2.
2. **`scripts/spikes/music_assistant_media.py` no longer runs** on `main`: it imports `set_tags_from_setlist`, which has been removed. This spike used a corrected copy.
