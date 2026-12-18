# Database: upgrades, backups and migrations

Boardtape keeps its state in one database: SQLite at `<data_dir>/boardtape.db` (`/data/boardtape.db` in the container) by default, or PostgreSQL. Alembic migrations create and change its schema.

`0.1.0a1` has only the empty baseline revision, `0000`. The first real schema, `0001` (users, libraries, jobs, publications), arrives in Phase 1. The rules below apply from now on, so that schema `0001` is the one users keep.

## Upgrading

0.x releases may change the database in any release. So for every upgrade:

1. Read [CHANGELOG.md](../CHANGELOG.md) for every version between yours and the new one.
2. Stop Boardtape and take a backup (below).
3. Change `BOARDTAPE_VERSION` in `.env`, then pull and start the new image:

   ```bash
   docker compose pull
   docker compose up -d
   ```

4. Migrate the database:

   ```bash
   docker compose exec boardtape boardtape migrate
   ```

`migrate` prints which database it's working on, with any password hidden. `serve` doesn't migrate on its own (the image runs `serve` alone); it starts with a warning when the database is behind, so run `migrate` after every upgrade. Whether `serve` should migrate is an open item in [ADR-0006](adr/0006-open-interface-decisions.md#deployment-contract).

If two `migrate` runs start at once, for example from two containers, the second waits for the first. On PostgreSQL it prints that it's waiting and waits as long as it takes. On SQLite it waits up to 5 seconds, then fails with `database is locked`; run it again.

## Backups

### SQLite

SQLite runs in WAL mode, so the database is up to three files: `boardtape.db`, `boardtape.db-wal` and `boardtape.db-shm`. Recent changes can sit in the `-wal` file, so copying `boardtape.db` alone from a running instance can miss them or catch a half-written page.

Do one of these:

- **Stop, then copy.** Stop the container, then copy the whole data directory, keeping any `-wal` and `-shm` files with the database:

  ```bash
  docker compose stop boardtape
  cp -a data "data-backup-$(date +%F)"
  docker compose start boardtape
  ```

- **Online backup.** With the `sqlite3` command-line tool on the host, `.backup` writes a consistent single-file copy while Boardtape keeps running:

  ```bash
  sqlite3 data/boardtape.db ".backup 'boardtape-$(date +%F).db'"
  ```

To restore, stop Boardtape, put the backup in place as `boardtape.db`, delete any `boardtape.db-wal` and `boardtape.db-shm` files left beside it, and start the version that wrote the backup.

### PostgreSQL

Use `pg_dump`. The custom format can be restored selectively with `pg_restore`:

```bash
pg_dump --format=custom --file="boardtape-$(date +%F).dump" "postgresql://user@host/dbname"
```

To restore, stop Boardtape, then restore into an empty database with `pg_restore --dbname=… boardtape-<date>.dump`.

Back up `config.yaml` and your Docker secrets too. They aren't in the database.

## Going back to an older version

The supported way back is to **restore the backup** you took before the upgrade, and run the version that wrote it.

`boardtape migrate --down <revision>` runs the migrations' `downgrade()` steps instead. Run it with the *newer* version, before you switch the image back: an older version doesn't know the newer revisions, so it can't undo them. A downgrade can only remove what a migration added. Data that only the newer schema can hold is lost, and some changes can't be undone at all: a release that adds a value to a stored enum (see [ADR-0001](adr/0001-architecture.md)) says in the changelog that going back past it needs a restore.

**An older version refuses a newer database.** If the database is at a revision this version doesn't know, `serve`, `migrate`, `migrate --check` and `migrate --down` all stop with a one-line message saying the database is newer than this version knows, and change nothing. Upgrade Boardtape again, or restore the backup.

## Rules for migration revisions

These are for contributors. [CONTRIBUTING.md](../CONTRIBUTING.md#database-migrations) shows how to generate a revision.

- **Released revisions are frozen.** Once a revision is in a tagged release, pre-releases included, never edit, renumber or delete it. People's databases are already at that revision, and Alembic only compares IDs, not content. Fix a mistake with a new revision. A revision that is on `main` but not yet released may still change, but say so in the pull request: development databases may already be at it.
- **One line of history.** Revision IDs are sequential four-digit numbers (`0000`, `0001` …), each revising the one before, so there is always a single head and no merge revisions.
- **Rebase and renumber before merging.** Two branches can both add `0001`. Before your pull request merges, rebase it on `main`. If `main` gained a revision meanwhile, renumber yours to follow it: the file name, `revision` and `down_revision`. Then apply it to a scratch database again and rerun `boardtape migrate --check`. `test_migrations.py` fails on a duplicate ID, a gap, more than one head, or a file name that doesn't start with its ID.
- **Every revision can go down.** Write a working `downgrade()`. CI runs every migration up, down to the base and up again, on SQLite and on PostgreSQL. If a step can't be undone without losing data, say so in the revision's docstring and in the changelog.
- **Both databases.** A revision must work on SQLite, where Alembic runs in batch mode (`render_as_batch`), and on PostgreSQL. Migrations on SQLite run with foreign keys off and check them before committing ([ADR-0002](adr/0002-job-backend-and-sqlite.md)).
- **No application imports.** A data migration must not import Boardtape's models, which will change after it's written. Declare the columns it needs inside the revision (`sa.table()`, `sa.column()`).
- **Timestamps are UTC.** Every timestamp column in the models is `UTCDateTime` (`boardtape.db.types`), which stores UTC and always reads back an aware datetime in UTC, on SQLite too ([ADR-0017](adr/0017-database-lifecycle.md)). Writing a naive datetime fails. In a revision the same column is `sa.DateTime(timezone=True)`, and autogenerate writes it that way.
