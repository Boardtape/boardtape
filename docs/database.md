# Database: upgrades, backups and migrations

Boardtape keeps its state in one database: SQLite at `<data_dir>/boardtape.db` (`/data/boardtape.db` in the container) by default, or PostgreSQL. Alembic migrations create and change its schema.

There are three revisions: the empty baseline, `0000`; `0001`, which adds every table of Phase 1; and `0013`, which adds the table of the items each subscription has seen ([ADR-0031](adr/0031-subscription-seen-items.md)) and came with `0.1.0rc3`. [The schema](#the-schema) below describes the tables. `0001` is the schema users keep: the alphas' revisions were squashed into it before `0.1.0b1` ([implementation plan](plans/phase1-implementation-plan.md#m1-foundations), schema policy), and a later release changes it with revisions numbered from `0013`.

### A database from an alpha

`0.1.0a1` has only the baseline, `0000`, so its database upgrades like any other. The other alphas' databases cannot be upgraded. `0.1.0a2` left its database at revision `0004`, and `0.1.0a3` at `0010`; development builds before `0.1.0b1` may have left it at any revision from `0001` to `0012`. Those revisions are gone, and the alphas' `0001` is not the `0001` of today. So `serve`, `migrate`, `migrate --check`, `migrate --down`, `doctor` and the commands that read the database all stop with a one-line message that the database is from an alpha and cannot be upgraded, and change nothing. On SQLite, `serve` takes no backup first.

To go on with a newer version:

1. Stop Boardtape, and keep the old data directory, or on PostgreSQL a `pg_dump` of the database, as a backup. Only the alpha that wrote it can open it.
2. Start the newer version with a fresh data directory, or on PostgreSQL with an empty database and `boardtape migrate`. Set up the administrator, the plugins and the library again.
3. To keep the library folder, remove its marker once before you create the library, as the next section says.

### Starting again with a library folder you already have

Your published files are not in the database, so you can start with a fresh data directory and keep the library folder. Do this once, before you create the library again:

1. Stop Boardtape.
2. Remove the file `.boardtape-library` at the root of the library folder. With the Compose file, that is:

   ```bash
   sudo rm library/.boardtape-library
   ```

   `sudo` because the library folder belongs to `PUID:PGID`.

3. Start Boardtape with the fresh data directory, and create the library on that folder.

That file is the library's marker. It names the installation the folder belongs to, and Boardtape refuses to create a library in a folder whose marker names another one ("already holds another Boardtape library"), so that two installations never write to the same folder. Remove it only when no other Boardtape still uses the folder, and never on a library in use: Boardtape stops writing to a library whose marker is gone, as it does when a network share is not mounted.

The files in the folder stay as they are, but the new database does not know them, so the Archive does not list them.

## Upgrading

0.x releases may change the database in any release. So for every upgrade:

1. Read [CHANGELOG.md](../CHANGELOG.md) for every version between yours and the new one.
2. Stop Boardtape and take a backup (below).
3. Change `BT_VERSION` in `.env`, then pull the new image:

   ```bash
   docker compose pull
   ```

4. On PostgreSQL only, migrate the database with the new image:

   ```bash
   docker compose run --rm boardtape boardtape migrate
   ```

5. Start it:

   ```bash
   docker compose up -d
   ```

`migrate` prints which database it's working on, with any password hidden.

**On SQLite, `serve` migrates at startup** ([ADR-0017](adr/0017-database-lifecycle.md)). When the database is behind, it first copies it to a backup beside it, `boardtape.db.backup-<UTC time>` (for example `boardtape.db.backup-20261218T093000.123456Z`), then applies the migrations, and prints a line for each of the two. It keeps the three newest such backups and deletes older ones; any other file is left alone. A backup is a consistent single-file copy, private to the user Boardtape runs as, like the database. A new, empty database is migrated without one. If the backup fails, for example on a full disk, `serve` stops and changes nothing. The automatic backup is a safety net for the migration, not a replacement for your own backups (step 2): it sits on the same disk as the database.

**On PostgreSQL, `serve` refuses to start while the database is behind,** and says to run `boardtape migrate`. Other replicas may still be running the old version against the same database, so the migration is a step you take, not one `serve` takes when it happens to start.

If two migrations start at once, for example `migrate` from two containers or two `serve`s on one SQLite file, the second waits for the first. On PostgreSQL it prints that it's waiting and waits as long as it takes. On SQLite it waits up to 5 seconds, then fails with `database is locked`; run it again.

## Backups

### SQLite

SQLite runs in WAL mode, so the database is up to three files: `boardtape.db`, `boardtape.db-wal` and `boardtape.db-shm`. Recent changes can sit in the `-wal` file, so copying `boardtape.db` alone from a running instance can miss them or catch a half-written page.

Do one of these:

- **Stop, then copy.** Stop the container, then copy the whole data directory, keeping any `-wal` and `-shm` files with the database:

  ```bash
  docker compose stop boardtape
  sudo cp -a data "data-backup-$(date +%F)"
  docker compose start boardtape
  ```

  `sudo` because the data directory belongs to `PUID:PGID` and only that user can read it. `cp -a` keeps the owner and the modes.

- **Online backup.** With the `sqlite3` command-line tool on the host, `.backup` writes a consistent single-file copy while Boardtape keeps running:

  ```bash
  sudo sh -c "umask 077 && sqlite3 data/boardtape.db \".backup 'boardtape-$(date +%F).db'\""
  ```

  It needs `sudo` for the same reason. Without the `umask`, `sqlite3` would make a copy that everyone on the host can read. The copy belongs to root.

To restore, stop Boardtape, put the backup in place as `boardtape.db`, delete any `boardtape.db-wal` and `boardtape.db-shm` files left beside it, and start the version that wrote the backup. The file must belong to `PUID:PGID`, or Boardtape cannot open it. `install` copies an online backup into place with the right owner and mode; with your own `PUID` and `PGID`, and the backup's date:

```bash
sudo install -o 1000 -g 1000 -m 600 boardtape-<date>.db data/boardtape.db
```

Outside a container, where the data directory is your own, leave `sudo` out of all of these, and `-o` and `-g` out of `install`.

### PostgreSQL

Use `pg_dump`. The custom format can be restored selectively with `pg_restore`:

```bash
pg_dump --format=custom --file="boardtape-$(date +%F).dump" "postgresql://user@host/dbname"
```

To restore, stop Boardtape, then restore into an empty database with `pg_restore --dbname=… boardtape-<date>.dump`.

Back up `config.yaml` and your Docker secrets too. They aren't in the database.

### The secrets key

Plugin secrets are encrypted in the database with the secrets key, `secrets.key` in the data directory. Without it the stored secrets cannot be read, and each has to be set again.

- **A copy of the whole data directory,** as in *Stop, then copy* above, already includes the key. Anyone who has that copy can read every stored secret, so keep it as private as the secrets themselves.
- **A backup of the database alone,** from `pg_dump` or SQLite's `.backup`, does not include the key, and on its own reveals no stored secret. Back up `secrets.key` separately, and don't store it next to the database backup: together they reveal every stored secret.

## Going back to an older version

The supported way back is to **restore the backup** you took before the upgrade, or on SQLite the newest `boardtape.db.backup-*` that `serve` took, and run the version that wrote it. Restore a startup backup as the other SQLite backups above: stop Boardtape, put it in place as `boardtape.db`, and delete any `boardtape.db-wal` and `boardtape.db-shm` files left beside it.

`boardtape migrate --down <revision>` runs the migrations' `downgrade()` steps instead. It refuses, with exit code 2 and changing nothing, any target that would drop every table: `base`, the empty baseline `0000`, or a relative step such as `-1` that reaches either ([PRD-0001](prd/0001-phase1-v0.1.md) CLI-3). To start again with an empty database, delete the SQLite file, or drop and create the PostgreSQL database, then run `boardtape migrate`. Run it with the *newer* version, before you switch the image back: an older version doesn't know the newer revisions, so it can't undo them. A downgrade can only remove what a migration added. Data that only the newer schema can hold is lost, and some changes can't be undone at all: a release that adds a value to a stored enum (see [ADR-0001](adr/0001-architecture.md)) says in the changelog that going back past it needs a restore.

**An older version refuses a newer database.** If the database is at a revision this version doesn't know, `serve`, `migrate`, `migrate --check` and `migrate --down` all stop with a one-line message saying the database is newer than this version knows, and change nothing. Upgrade Boardtape again, or restore the backup. A database from an alpha is refused with a message of its own instead ([above](#a-database-from-an-alpha)).

## Rules for migration revisions

These are for contributors. [CONTRIBUTING.md](../CONTRIBUTING.md#database-migrations) shows how to generate a revision.

- **Released revisions are frozen.** Once a revision is in a tagged release, pre-releases included, never edit, renumber or delete it. People's databases are already at that revision, and Alembic only compares IDs, not content. Fix a mistake with a new revision. The one exception was the squash before `0.1.0b1`, which the schema policy planned: it rewrote `0001` and deleted `0002` to `0012`, and `boardtape.db.migrate` refuses the databases those alphas left ([above](#a-database-from-an-alpha)). A revision that is on `main` but not yet released may still change, but say so in the pull request: development databases may already be at it.
- **One line of history.** Revision IDs are sequential four-digit numbers, each revising the one before, so there is always a single head and no merge revisions. The squashed `0002` to `0012` are never used again, so that no database an alpha left can pass for a newer one: after `0001` comes `0013`, then `0014` and so on.
- **Rebase and renumber before merging.** Two branches can both add `0013`. Before your pull request merges, rebase it on `main`. If `main` gained a revision meanwhile, renumber yours to follow it: the file name, `revision` and `down_revision`. Then apply it to a scratch database again and rerun `boardtape migrate --check`. `test_migrations.py` fails on a duplicate ID, a gap, more than one head, or a file name that doesn't start with its ID.
- **Every revision can go down.** Write a working `downgrade()`. CI runs every migration up, down to the base and up again, on SQLite and on PostgreSQL. If a step can't be undone without losing data, say so in the revision's docstring and in the changelog.
- **Both databases.** A revision must work on SQLite, where Alembic runs in batch mode (`render_as_batch`), and on PostgreSQL. Migrations on SQLite run with foreign keys off and check them before committing ([ADR-0002](adr/0002-job-backend-and-sqlite.md)).
- **A rebuilt SQLite table keeps `AUTOINCREMENT` and its counter.** Batch mode rebuilds a table to add or drop a foreign key or a constraint, and the rebuilt table loses `AUTOINCREMENT`, and with it the promise that a deleted row's id is never given out again. Pass `table_kwargs={"sqlite_autoincrement": True}` to `batch_alter_table`, and put the table's row in `sqlite_sequence` back afterwards, as the alphas' revisions `0007` to `0012` did before they were squashed (see the Git history of `alembic/versions/`). `test_ids_are_never_reused` in `test_schema.py` catches a lost `AUTOINCREMENT` on `jobs` only.
- **No application imports.** A data migration must not import Boardtape's models, which will change after it's written. Declare the columns it needs inside the revision (`sa.table()`, `sa.column()`).
- **Timestamps are UTC.** Every timestamp column in the models is `UTCDateTime` (`boardtape.db.types`), which stores UTC and always reads back an aware datetime in UTC, on SQLite too ([ADR-0017](adr/0017-database-lifecycle.md)). Writing a naive datetime fails. In a revision the same column is `sa.DateTime(timezone=True)`, and autogenerate writes it that way.

## The schema

`boardtape.db.models` defines it and revisions `0001` and `0013` create it; `boardtape migrate --check` fails when the two disagree. Nothing in the application uses these tables yet: each arrives with the work package that needs it, in the [implementation plan](plans/phase1-implementation-plan.md).

### Conventions

- **Ids** are integers: `BIGINT` on PostgreSQL, and `INTEGER PRIMARY KEY AUTOINCREMENT` on SQLite, so an id is never given to a new row after its row is deleted. A link to a purged performance or a job past retention can never name a different one.
- **Timestamps** are UTC (above). Every row has `created_at`; rows that change have `updated_at`.
- **Stored values are open strings.** A state, a status, a kind, a role or an action is text of at most 64 characters, with no database check on its value, as [ADR-0007](adr/0007-stored-values.md) decides for the SDK. A release can add a value and still be rolled back without a restore. The known values are constants in `boardtape.db.models`.
- **Durations are milliseconds** (`*_ms`), calendar dates are dates, and an absent value is `NULL`, never an empty string ([ADR-0008](adr/0008-units-and-absent-values.md)).
- **`library_id`** is on every row that belongs to a library ([ADR-0003](adr/0003-users-libraries-authz.md)), so a route can authorize a row without a join. It is `NULL` only on a job, its log lines, a schedule or an audit entry that is about no library. A library cannot be deleted while any row that belongs to it remains, except its members, invitations, player targets and schedules, which go with it. An audit entry outlives its library.
- **`created_by`** is on every row that a person's action creates (ADR-0003), and is `NULL` when no person did: the CLI, the scheduler, a subscription run. Deleting a user keeps their rows and clears it. A session or an API key belongs to its `user_id`, and an audit entry names its actor, so they have no `created_by`.
- **JSON documents** (`JSONB` on PostgreSQL) hold what the SDK defines and the core stores without querying inside it: plugin configuration, source metadata, a tracklist, a job's payload, progress, result and error, a published change.
- **Secrets are never stored in clear.** Passwords, session tokens, API keys and invitation tokens are stored as hashes; secret plugin fields as ciphertext, whose key is not in the database ([PRD-0001](prd/0001-phase1-v0.1.md) CFG-6).

### Tables

Accounts and access ([ADR-0003](adr/0003-users-libraries-authz.md)):

| Table | One row is | Notes |
|---|---|---|
| `users` | a person | `username` and `password_hash` (Argon2id) for Boardtape's own sign-in. `home_assistant_user_id` is unique and `NULL` for every user Home Assistant's sign-in did not create; such a user has no username or password, and its `display_name` comes from Home Assistant ([ADR-0023](adr/0023-serving-inside-home-assistant.md) decision 15). Every user has a username or a Home Assistant id. `role` is `admin` in v0.1. |
| `sessions` | a Boardtape sign-in | The token's hash, the absolute expiry and the last use, for AUTH-4's 30 days and 7 idle days. Never created inside Home Assistant. |
| `api_keys` | an API key | Its name, its hash, created, last used, revoked (AUTH-7). Acts as `user_id`. |
| `libraries` | a library | Its name, its storage instance (one library per instance, whose `uid` the library's marker names), its path layout and its genre (LIB-1, LIB-2, PUB-6). |
| `library_members` | a user's role in a library | Phase 2; empty in v0.1. |
| `invitations` | a one-time link to join a library | Phase 2; empty in v0.1. Stores the token's hash. |
| `audit_log` | an audited action | The actor (a user, through an API key or not, the CLI, the setup wizard, the system, or nobody signed in, for a failed sign-in), the action, the target and the time (AUTH-8). `details` never holds a secret. |

Plugins:

| Table | One row is | Notes |
|---|---|---|
| `plugin_instances` | a configured use of a plugin | Its kind (source, setlist, storage or player), its plugin, its name, its `uid` (the random id the plugin and a library's marker know it by, which no other installation has), its non-secret configuration, and its last health result with the time it ran (CFG-3 to CFG-5). Instance-wide, never library-scoped. |
| `secrets` | one secret field of a plugin instance | The encrypted value (CFG-6), and `key_id`, which names the secrets key that encrypted it. The key is `secrets.key` in the data directory, never in the database. |
| `player_targets` | a player instance a library notifies | LIB-1's "zero or more player targets"; a player instance can serve several libraries. |

Work ([ADR-0002](adr/0002-job-backend-and-sqlite.md)):

| Table | One row is | Notes |
|---|---|---|
| `jobs` | a unit of background work | Kind, status, priority, attempts, `run_after`, `dedupe_key`, `depends_on_id`, progress, heartbeat, the lease (`lease_owner`, which holds the lease's token, and `lease_expires_at`) and `error`, which holds `code`, `message`, `hint` and `retryable`. `performance_id` and `subscription_id` say what it is about (ACT-1). `finished_at` is empty exactly while the job is queued, running or cancelling, and at most one such job has a given `dedupe_key`; a finished job keeps its key. `retried_at` is when an operator last retried it, and empty if never. `cancelled_with_id` names the job whose cancel took a cancelled job along, as one queued behind it, and is empty for a job cancelled itself, so that a retry queues again only what a cancel took along (PIPE-1). |
| `job_logs` | a line of a job's log | Redacted before it is written; a warning has its code and hint (ACT-3). Deleted with its job. |
| `schedules` | a recurring run | A cron expression and its zone, whether it is paused, and its next and last run: a subscription's discovery (SUB-1), or a library's check (REC-9). |

The archive:

| Table | One row is | Notes |
|---|---|---|
| `subscriptions` | a playlist or channel | Its source reference, the backfill choice (SUB-2), and the cursor discovery keeps between runs, which is a hint for the source. Deleting one keeps its performances (SUB-4). |
| `subscription_seen_items` | an item a subscription has seen | The subscription and the item's id at its source, and nothing else about the item ([ADR-0031](adr/0031-subscription-seen-items.md)). A check records an item once it has queued it, found it in the library, or left it out by the title filter or the backfill choice, and skips it from then on, wherever the listing has it; a live or upcoming item is not recorded until it has ended. The rows go with the subscription. Added by revision `0013`. |
| `performances` | a recorded event | PIPE-1's state, the title, performer and date that tags and paths use (PUB-5), whether the operator chose the active tracklist (SET-2), and when it was deleted (REC-7). The image the operator uploaded as its artwork, in place of the source's thumbnail, as a path inside the data directory (`artwork/performance-<id>/`), and that file's SHA-256, so a render uses it only while it is whole and unchanged; both are empty while the cover comes from the thumbnail (PUB-3). Whether the operator set the performer, and the performer the source or an import gave, which it falls back to when the active tracklist names none (PUB-5). |
| `recordings` | the audio of a performance | The source item it came from and the source's metadata as fetched (SET-3). A source item is in a library at most once (PIPE-3). Its downloaded working copy, as a path inside the work directory, and that file's SHA-256, so a later render reuses it only while it is whole and unchanged (REC-6, PUB-11). |
| `tracklists` | one provider's tracklist | The validated tracklist, its provider, its origin (import, edit, source chapters, description), its row count and whether it is timed (SET-1). At most one per performance is active; an edit is a new row that names its original (SET-7). |
| `publications` | a performance's published renditions | One per performance, with when it was published and last checked (ARC-3). |
| `publication_files` | one published file | Its storage key, its content hash and size, and what the last check found (REC-1). Two files in a library never share a key, letter case ignored (PUB-7, PUB-9). A trashed file keeps its key until it is purged, so a restore cannot collide (REC-8). `trash_key` is the random id it has in the library's trash, recorded before the file moves there, so that a crash cannot lose it (ADR-0027). |
| `deliveries` | one player target's notification of one change | The change, the result, and whether a retry may help (PLY-2). It stays when its publication is purged, and when its player instance is deleted: then it has no player instance and keeps the player's name, `player_name` (CFG-12). |

Purging a performance removes its recordings, tracklists, publication and files; its jobs and deliveries stay, no longer linked to it.
