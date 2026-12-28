<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Troubleshooting

This page lists the error codes a job can end with, each with its cause and what to do about it, then the problems met before Boardtape is running. For anything it does not cover, start with Settings, *Diagnostics*, or `boardtape doctor` ([Diagnostics](https://docs.boardtape.org/users/reference/command-line/#boardtape-doctor)), which say what is not working and what sets it up.

## Where a job's error shows

Every download, publish, subscription check and other piece of work is a job. A job that fails keeps its error, which has a stable code, a message, and often a hint:

- **Activity** shows a failed job's message in its list, with whether a retry may help. A button above the list counts the failed jobs, such as *2 failed*, and shows them alone. The job's page has the rest, under *Why it failed*: the message again, the hint, and `Code:` with the code. The job's log, on the same page, has the whole story, a plugin's own output included. **Retry** runs the job again; **Cancel** stops one that is running.
- **The performance's page** says *Needs attention* when one of its steps failed for good or was cancelled, names the step, and links to its job.
- **The server log** has one line per failed attempt, from the logger `boardtape.jobs.failure`: `ERROR` once the job has failed for good, `WARNING` for an attempt that will be retried ([Logs](https://docs.boardtape.org/users/reference/logs/)). In Home Assistant, that is the app's **Log** tab.

A job whose error is marked *retryable* is retried by itself, after a pause that grows with each attempt, until its attempts run out. The others wait for you: deal with the cause, then choose **Retry**.

The codes below are grouped by what fails. A third-party plugin can end a job with codes of its own, which start with its name: its documentation says what they mean.

## Any job

| Code | Cause | What to do |
|---|---|---|
| `job.unexpected_error` | The job stopped on an error Boardtape has no code for. It is retried by itself when the error was a lost connection, a timeout or a locked SQLite database. | Retry the job. If it fails again, the server log has the traceback, on the same line as the failure; report it in an issue. |
| `job.lease_expired` | The worker running the job stopped answering during its last allowed attempt, as when the server was killed or the machine went down. | Retry the job. If it stops again, look in the server log for a crash, and check the machine's memory. |
| `job.interrupted` | The job was stopped by something other than its worker, as when the server shut down while it ran. | It is retried by itself. If the job has failed for good, its attempts used up, choose **Retry**. |
| `job.workdir_unavailable` | The job's own folder in the work directory could not be made. | Check that the work directory (`work_dir`) is writable by Boardtape's user and that its disk is not full. It is retried by itself. |
| `job.invalid_result` | The plugin that ran the job returned something Boardtape cannot use. | A bug in the plugin: report it to its authors. |
| `plugin_instance.unavailable` | The plugin instance the job needs cannot run: its plugin is not installed or failed to load, it has no instance, or its settings are not valid. | Settings, *Plugins*, shows the plugin's state and the instance's last health check. Install the plugin again and restart, add an instance, or correct its settings, as the hint says. |

## Adding and downloading

These come from the ingest, preview, download and subscription check jobs.

| Code | Cause | What to do |
|---|---|---|
| `pipeline.source_instance_missing` | The source instance that recognised the address, that a subscription lists with, or that an existing recording came from, was deleted. | If no instance of the source is left, add one in Settings, *Sources*. Then paste the address again on the Ingest screen. For a subscription, delete it and subscribe again. |
| `pipeline.performance_gone` | The performance the job was about no longer exists. | Nothing: the job has nothing left to do. |
| `ingest.live_or_upcoming`, `youtube.live_or_upcoming` | The address is a live stream, or a premiere or stream that has not started: there is nothing whole to download yet. | Add it again once the stream has ended, or the premiere has been published. |
| `pipeline.not_enough_space` | The library's disk has too little free space for what the recording will need once published. Checked before the download starts. | Free some space on the library's disk, or [move the library](https://docs.boardtape.org/users/how-to/organise-a-library/#move-a-library-to-another-disk) to a larger one, then retry. |
| `youtube.not_enough_space` | The work directory's disk has too little free space for the download. | Free some space there, or put `work_dir` on a larger disk, then retry. |
| `source.unavailable` | YouTube says the video is not available: removed, private, blocked in your country, for members only, or not yet released. | Nothing Boardtape can do. A premiere can be added once it has been published. |
| `youtube.sign_in_required` | YouTube asked yt-dlp to sign in, to confirm it is not a bot, or because the video is age-restricted. | Check, in Settings, *Sources*, that the PO-token sidecar answers, then retry. For an age-restricted video, add cookies to the YouTube source, for recordings you are allowed to archive ([Responsible use](../README.md#responsible-use)). |
| `plugin.rate_limited` | The service is limiting requests: for YouTube, HTTP 429. Any plugin can end a job with it. | It is retried by itself. If the job has failed for good, its attempts used up, choose **Retry**. |
| `youtube.ytdlp_failed` | yt-dlp failed for another reason. The message ends with its last error line. | It is retried by itself. If every download fails, YouTube may have changed: choose *Update yt-dlp now* in Settings, *Sources*, or upgrade Boardtape. |
| `youtube.ytdlp_missing` | yt-dlp is not installed, or could not be started. | Boardtape's image has it. On a native install, install Boardtape again, so that its yt-dlp is there. |
| `youtube.process_stuck` | A yt-dlp process did not exit, even when killed. | Look on the host for stuck `yt-dlp` or `ffmpeg` processes and stop them, then retry. |
| `youtube.no_metadata`, `youtube.no_file` | yt-dlp ended without writing the recording's details, or without a finished file. | It is retried by itself. If it keeps failing, the job's log has yt-dlp's output. |
| `youtube.wrong_item`, `youtube.unexpected_file` | yt-dlp described or downloaded something other than what was asked for. | Report it in an issue, with the job's log. |
| `youtube.invalid_ref` | The address names no YouTube video, playlist or channel that the source recognises. | Check the address. |
| `youtube.cookies_invalid` | The YouTube source's saved cookies cannot be used. | Save a fresh `cookies.txt` in Settings, *Sources*, or clear the cookies to download without them. |
| `youtube.cookies_install_failed`, `youtube.info_json_scrub_failed` | Boardtape could not write the cookies into the job's folder, or could not remove them from the file yt-dlp wrote there. | Check that the work directory is writable and has free space, then retry. If the message says a file could not be deleted, remove it by hand. |
| `pipeline.unsafe_media_path` | The source returned a file outside the job's folder, or a stored path is not a plain relative path. | For a third-party source, report it to its authors. Otherwise the database holds a damaged path: report it in an issue, with the job's log. |

## Making and publishing the files

These come from the probe, plan, render and publish jobs, and from republishing a performance.

| Code | Cause | What to do |
|---|---|---|
| `pipeline.working_copy_missing` | The downloaded audio that Boardtape makes the files from is gone, or has changed, and Boardtape could not download it again by itself. After a restore from a backup that left out the work directory, as Home Assistant's do, a change to a set downloads it again first ([Backups](https://docs.boardtape.org/users/how-to/back-up-and-restore/)); this error remains when the file is there but changed, or when the recording cannot be downloaded again because it was imported from a folder or its source instance was deleted. | Choose **Download again** on the performance's page: it downloads the recording from its source again, then publishes it. If its source is not known, add the recording again, or import the file. |
| `pipeline.unreadable_audio` | `ffprobe` could not read the downloaded file as audio, could not run, or ran out of memory. | If the message says `ffprobe` was not found or timed out, install ffmpeg, which includes `ffprobe` (a native install: Boardtape's image and the Home Assistant app have it), then choose **Retry** on the failed job. If it says the system stopped `ffprobe` because it ran out of memory, give Boardtape more memory ([Memory](https://docs.boardtape.org/users/how-to/find-out-why-a-job-failed/#if-a-job-runs-out-of-memory)), then retry the job. Otherwise the source gave a file that is not audio: report it in an issue, with the job's log. |
| `pipeline.plan_invalid` | The active tracklist cannot be made into chapters. The message says why. | Correct the tracklist in the chapter editor on the performance's page, or attach another one. |
| `pipeline.render_failed` | The file to publish could not be made: writing its chapters or tags failed, or `ffmpeg` could not run or ran out of memory. | If the message says `ffmpeg` was not found or timed out (a native install), install ffmpeg, then retry the render job. If it says the system stopped `ffmpeg` or `ffprobe` because it ran out of memory, it also says about how much a recording that long needs: give Boardtape that much more room ([Memory](https://docs.boardtape.org/users/how-to/find-out-why-a-job-failed/#if-a-job-runs-out-of-memory)), then retry the render job. Otherwise retry it; if it fails again, look in the server log, and report it. |
| `library.layout_invalid` | The library's layout is not valid, as when a newer version's rules for layouts are stricter. | Correct the layout in Settings, *Libraries*, then retry. |
| `pipeline.input_missing` | What an earlier step made for this one is gone, or has changed. | Retry the step the hint names, or republish the performance. |
| `publish.path_taken` | The performance would be published to a path another performance already uses. | Change the title, performer or date of one of them in *Edit the details*, or change the library's layout, then publish again. |
| `publish.changed_outside` | A file at the performance's paths was changed in the library outside Boardtape, or was not published by Boardtape. Boardtape does not overwrite it. | Do what the hint says: move or rename the file and retry, or, to replace it with Boardtape's version, confirm on the performance's page and republish. |

## The library

These come from any job that writes to a library, from the trash and from *Check files*.

| Code | Cause | What to do |
|---|---|---|
| `storage.not_a_library` | The library's folder is missing, or has no `.boardtape-library` marker: a disk or share that is not mounted, or a mount that changed. | Mount the library's disk or share where it was, then retry: it is retried by itself. Inside a container, check the `/library` mount. |
| `storage.other_library` | The folder's marker names another Boardtape installation. | Check that it is the right folder. If the other installation no longer uses it, remove its `.boardtape-library` file first ([Starting again with a library folder you already have](database.md#starting-again-with-a-library-folder-you-already-have)). |
| `local.io_error` | Reading or writing a file in the library failed. Retried by itself for a temporary error, such as a busy or stale network share. | The hint names the cause: a read-only mount, a full disk, a quota, or a folder Boardtape's user cannot write. |
| `local.unsafe_path` | A folder on the way to the file is a link. Boardtape follows no link in a library. | Replace the linked folder with a real one. |
| `storage.invalid_key` | A path Boardtape made is not a valid path in the library. | Report it in an issue, with the job's log. |
| `storage.not_found`, `storage.exists`, `storage.conflict`, `storage.hash_mismatch` | A file was not where Boardtape expected it, was already there, or was not what it should be, as when the library was changed while Boardtape was writing to it. | Choose **Check files** on the library in Settings, *Libraries*, then retry the job. |
| `check.storage_unreachable` | *Check files* could not read the library at all, so nothing was checked. | Check that the library's folder or share is mounted and readable, then check again. |
| `trash.busy` | The performance is still being stopped, or the library's files are being moved to a new layout. | It is retried by itself. If the job has failed for good, its attempts used up, choose **Retry**. |
| `restore.path_taken` | The performance cannot be restored from the trash: another performance now uses its path. | Change the title, performer or date of the other one, or delete it, then restore this one again. |
| `restore.destination_taken` | A file Boardtape did not publish is now where the trashed file was. | Move or rename that file, then retry. |

## Players, imports and tracklists

| Code | Cause | What to do |
|---|---|---|
| `player.notify_failed` | One or more players could not be told what changed. The published files are in place all the same. Retried by itself when every failure may be temporary. | The *Publication* section of the performance's page shows each player's answer. *Send test notification* in Settings, *Players*, says what is wrong. Retry once the player is reachable. |
| `import.root_invalid` | The folder to import from is not an import root. | Choose one of the import roots Boardtape lists, or set `imports.roots`. In a container, check that the import folder is mounted. |
| `import.file_changed` | A file changed after it was scanned, so it was not imported. | Import the folder again. |
| `import.file_missing` | A file is no longer in the import root. | Put it back and retry, or import the folder again. |
| `tracklist.no_importer` | No setlist provider reads what was handed in, or the one named is not set up. | Export the tracklist again with the bookmarklet, or use another file. Settings, *Plugins*, shows the setlist providers. |
| `tracklist.no_performance` | The performance the tracklist is for no longer exists, or none matches. | Attach it again, choosing the performance or entering its recording's address. |
| `setlist.empty_payload` | The provider found no tracklist in what was handed in, or the recording has no chapters and no timestamps in its description. | Check the file, then attach it again, or take the tracklist from another provider. |
| `setlist.invalid` | The tracklist could not be read, or has more rows than a tracklist may have. The message says which. | Export it again with the bookmarklet, or correct the CUE file. |

## Codes from plugins

The plugin SDK gives every plugin these codes. The built-in plugins handle most of them themselves, but a third-party plugin's job can end with them.

| Code | Cause | What to do |
|---|---|---|
| `plugin.service_unavailable` | The service the plugin talks to did not answer. | It is retried by itself. If the job has failed for good, its attempts used up, choose **Retry**. |
| `plugin.auth_failed` | The service refused the plugin's credentials. | Correct the token or password in the instance's settings. |
| `plugin.config_invalid` | The instance's settings are not valid. | Correct them in Settings, *Plugins*. |
| `plugin.host_not_declared` | The plugin tried to reach a host it does not declare, which Boardtape refuses ([SECURITY.md](../SECURITY.md)). | Check the address in the instance's settings. If it is right, the plugin must declare the host: report it to its authors. |

## Warnings that do not fail a job

Some steps finish with a warning in the job's log, shown with a code in Activity: for example `pipeline.cover_skipped`, when the cover could not be made and the files were published without it, or `relayout.changed_outside`, when *Move files to new layout* left a file that was changed outside Boardtape where it was. These are two of several. The job still succeeds, and each warning says what was left as it was, with a hint that says what to do.

## Inside Home Assistant

The Home Assistant app gives you no shell, and the folders are not where a container's are. Where a fix above says otherwise:

- **To stop stuck processes** (`youtube.process_stuck`), restart the app from its **Info** tab.
- **For disk space** (`job.workdir_unavailable`, `youtube.not_enough_space`, `pipeline.not_enough_space`), the work directory is in the app's data on Home Assistant's own disk, and the library in its media folder. Home Assistant's **Settings**, **System**, **Storage** shows what is free. `work_dir` cannot be moved.
- **The library** is in `/media/boardtape`; there is no `/library` mount.
- **To change or remove a file by hand,** such as a library's `.boardtape-library` marker or a linked folder, reach `/media` and `/share` with the Samba share app.
- **For a host name Boardtape refuses** (`request.host_not_allowed`), there is no `server.base_url` or `server.allowed_hosts` to set. This happens on Boardtape's own port only: list the name under **Host names for the own port** on the app's **Configuration** tab, alone, with no port and no `http://`. An IP address needs no entry.
- **Changes you had not saved are gone** after you left Boardtape through Home Assistant's sidebar, or its back button to another page. Home Assistant removes Boardtape's page without asking, and Boardtape cannot stop it or bring the changes back. Save before you leave that way: while a page has unsaved changes, it says so at the foot of the window. Boardtape's own links ask first.
- **If you have lost the password for Boardtape's own port,** open Boardtape from Home Assistant, then Settings, *Security*, and choose **Reset a lost password**. It needs no current password and no shell. It signs out every browser signed in as you on that port, and your API keys keep working.
- **The import root** is the `share` folder, set by the app: there is no `imports.roots` to set, and `import.root_invalid` means the folder chosen is not in `share`.

## Before Boardtape is running

| What you see | Cause | What to do |
|---|---|---|
| The server stops at startup and names a `uid:gid` to `chown` a folder to | The data, database or work directory cannot be created or written by Boardtape's user. With Docker, the bind mount was created by Docker, owned by root. | `chown` the folder to the user Boardtape runs as (`PUID:PGID` with Compose), as the message says. |
| The database is from an alpha and cannot be upgraded | A database from `0.1.0a2`, `0.1.0a3` or an early development build. Nothing was changed. | Keep it as a backup and start again: [Upgrading from an alpha](https://docs.boardtape.org/users/how-to/upgrade/#upgrade-from-an-alpha). |
| The database is newer than this version knows | A newer Boardtape wrote the database. | Upgrade Boardtape again, or restore the backup taken before the upgrade ([Going back to an older version](database.md#going-back-to-an-older-version)). |
| `serve` refuses to start and says to run `boardtape migrate` | On PostgreSQL, the database is behind this version. | Run `boardtape migrate` with this version. |
| A configuration error at startup | A key in `config.yaml` that Boardtape does not know, a mistyped `BOARDTAPE_*` variable, or a setting that is not valid. The message names it, and for a name an older version read, its new name. | Correct it ([Configuration](https://docs.boardtape.org/users/reference/configuration/)). |
| A warning that others can write the plugin install directory | The data directory, `plugins` in it, or an entry in it is writable by others or owned by another user. Plugins still load. | `chmod o-w` and `chown` the paths it names ([SECURITY.md](../SECURITY.md#plugins), which also covers Unraid and Docker Desktop for Windows). |
| A page answers `400` with `request.host_not_allowed` | Boardtape was reached by a host name it does not know. | Set `server.base_url`, or add the name to `server.allowed_hosts` ([Host names](https://docs.boardtape.org/users/how-to/reach-from-another-machine/#use-a-name)). |
| The setup page refuses the setup token, or does not accept setup at all | The token is from an earlier start, it stopped working after too many wrong tries, or setup was opened at a name other than a loopback address or `server.base_url`'s host. | Restart Boardtape for a new token, and open setup on the computer it runs on, or at `server.base_url` ([First run](https://docs.boardtape.org/users/how-to/fix-a-startup-problem/#the-setup-page-refuses-you)). |
| `docker ps` shows the container `unhealthy` | The health check found the database not answering, or the worker or scheduler not running. | The server log says why; `docker compose exec boardtape boardtape doctor` reports the rest. |
