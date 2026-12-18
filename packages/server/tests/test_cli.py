# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from boardtape import __version__, cli
from boardtape.cli import app
from boardtape.config import get_settings


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An explicit SQLite URL whose directory does not exist yet."""
    path = tmp_path / "nested" / "dir" / "bt.db"
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", f"sqlite+aiosqlite:///{path}")
    return path


def run(*args: str):
    return CliRunner().invoke(app, list(args))


def test_version():
    result = run("version")
    assert result.exit_code == 0
    assert f"boardtape {__version__}" in result.output
    assert "boardtape-sdk" in result.output


def test_migrate_creates_sqlite_db_and_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    result = run("migrate")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "data" / "boardtape.db").is_file()
    lines = result.output.strip().splitlines()
    assert len(lines) == 1 and "Upgraded" in lines[0] and "revision 0001" in lines[0]
    check = run("migrate", "--check")
    assert check.exit_code == 0, check.output
    assert "match" in check.output


def test_migrate_down_needs_a_revision(db: Path):
    assert run("migrate").exit_code == 0
    result = run("migrate", "--down")
    assert result.exit_code == 2
    assert "explicit" in result.output
    down = run("migrate", "--down", "-1")  # relative revisions pass through
    assert down.exit_code == 0, down.output
    assert "Downgraded" in down.output and "revision 0000" in down.output


@pytest.mark.parametrize(
    "args", [("--check", "head"), ("--check", "--down"), ("--check", "--down", "base")]
)
def test_migrate_check_takes_no_revision_or_down(db: Path, args: tuple[str, ...]):
    result = run("migrate", *args)
    assert result.exit_code == 2
    assert "--check" in result.output
    assert not db.exists()


@pytest.mark.parametrize("args", [("--check",), ("--down", "base"), ()])
def test_migrate_creates_parent_of_explicit_sqlite_url(db: Path, args: tuple[str, ...]):
    result = run("migrate", *args)
    assert db.parent.is_dir()
    assert "Traceback" not in result.output
    if args == ("--check",):  # an empty database is behind head: one-line error
        assert result.exit_code == 1
        assert result.output.startswith("error: ") and len(result.output.splitlines()) == 1
    else:
        assert result.exit_code == 0, result.output


def test_database_errors_are_one_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "a-directory.db").mkdir()  # SQLite can't open a directory
    url = f"sqlite+aiosqlite:///{tmp_path / 'a-directory.db'}"
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", url)
    for args in (["migrate"], ["migrate", "--check"], ["migrate", "--down", "base"]):
        result = run(*args)
        assert result.exit_code == 1, result.output
        assert result.output.startswith("error: database ")
        assert "unable to open database file" in result.output
        assert len(result.output.strip().splitlines()) == 1


def test_bad_revision_is_one_line(db: Path):
    result = run("migrate", "nope")
    assert result.exit_code == 1
    assert result.output.startswith("error: ") and len(result.output.strip().splitlines()) == 1


PASSWORD = "hunter2"
PG_WITH_PASSWORD = f"postgresql+psycopg://bt:{PASSWORD}@db/bt"


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("BOARDTAPE_CONFIG", str(path))
    return path


def _secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, text: str) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir(exist_ok=True)
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", str(directory))
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def _unreadable(path: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("needs file permissions enforced")
    path.chmod(0)


BAD_CONFIGS = {
    "missing explicit file": lambda tmp, mp: mp.setenv("BOARDTAPE_CONFIG", str(tmp / "nope.yaml")),
    "malformed yaml": lambda tmp, mp: _config(tmp, mp, "server:\n  port: [9000\n"),
    "list root": lambda tmp, mp: _config(tmp, mp, "- a\n- b\n"),
    "scalar root": lambda tmp, mp: _config(tmp, mp, "hello\n"),
    "unreadable config": lambda tmp, mp: _unreadable(_config(tmp, mp, "server: {}\n")),
    "unreadable secret": lambda tmp, mp: _unreadable(
        _secret(tmp, mp, "database__url", PG_WITH_PASSWORD)
    ),
    "non-utf8 secret": lambda tmp, mp: _secret(tmp, mp, "server__port", "").write_bytes(b"\xff"),
    "unparsable url (env)": lambda tmp, mp: mp.setenv(
        "BOARDTAPE__DATABASE__URL", f"postgresql+psycopg://bt:{PASSWORD}@db:port/bt"
    ),
    "unparsable url (yaml)": lambda tmp, mp: _config(tmp, mp, f"database:\n  url: x{PASSWORD}\n"),
    "unparsable url (secret)": lambda tmp, mp: _secret(tmp, mp, "database__url", PASSWORD),
    "top-level typo": lambda tmp, mp: _config(tmp, mp, f"databse:\n  url: {PG_WITH_PASSWORD}\n"),
    "flat typo": lambda tmp, mp: _config(tmp, mp, f"database_url: {PG_WITH_PASSWORD}\n"),
    "section typo (env)": lambda tmp, mp: mp.setenv("BOARDTAPE__DATABASE__URI", PG_WITH_PASSWORD),
    "section as string": lambda tmp, mp: _config(tmp, mp, f"database: {PG_WITH_PASSWORD}\n"),
    "two errors": lambda tmp, mp: _config(
        tmp, mp, f"server:\n  port: {PASSWORD}\ndatabase:\n  echo: {PASSWORD}\n"
    ),
}


@pytest.mark.parametrize("args", [("migrate",), ("serve",)])
@pytest.mark.parametrize("case", list(BAD_CONFIGS))
def test_bad_config_is_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, args: tuple[str, ...]
):
    def no_server(*_a, **_k) -> None:  # a config that wrongly passes must not start one
        raise AssertionError("the configuration was accepted")

    monkeypatch.setattr(cli, "run_server", no_server)
    monkeypatch.chdir(tmp_path)  # nor create a database in the working directory
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    BAD_CONFIGS[case](tmp_path, monkeypatch)
    result = run(*args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert result.output.startswith("error: invalid configuration: ")
    assert len(result.output.strip().splitlines()) == 1, result.output
    assert PASSWORD not in result.output
    assert not (tmp_path / "data").exists()


def test_bad_config_messages_name_the_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    expected = {
        "malformed yaml": "is not valid YAML at line 3, column 1",
        "list root": "must be a mapping of settings",
        "top-level typo": "databse: unknown setting",
        "section typo (env)": "database.uri: unknown setting",
        "unparsable url (env)": "database.url: Value error, not a valid database URL",
        "two errors": "server.port: Input should be a valid integer",
    }
    result = None
    for case, message in expected.items():
        with monkeypatch.context() as mp:
            sub = tmp_path / case.replace(" ", "-")
            sub.mkdir()
            BAD_CONFIGS[case](sub, mp)
            result = run("migrate")
        assert message in result.output, (case, result.output)
    assert result is not None
    assert "database.echo: " in result.output and "; " in result.output  # all, on one line


@pytest.mark.parametrize("args", [("migrate",), ("serve",)])
def test_empty_data_dir_is_refused_not_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
):
    def no_server(*_a, **_k) -> None:
        raise AssertionError("the configuration was accepted")

    monkeypatch.setattr(cli, "run_server", no_server)
    monkeypatch.chdir(tmp_path)
    _config(tmp_path, monkeypatch, 'data_dir: ""\n')
    result = run(*args)
    assert result.exit_code == 1, result.output
    assert result.output == (
        "error: invalid configuration: data_dir: Value error, must not be empty "
        "(write '.' to mean the working directory)\n"
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.yaml"]  # no database here


def test_unreadable_secret_error_names_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    BAD_CONFIGS["unreadable secret"](tmp_path, monkeypatch)
    result = run("migrate")
    assert "cannot read secret " in result.output and "database__url" in result.output


@pytest.mark.parametrize(
    "args", [("--chek",), ("-h",), ("--down", "--chek"), ("-x", "-1"), ("--dry-run", "head")]
)
def test_migrate_unknown_options_are_usage_errors(db: Path, tmp_path: Path, args: tuple[str, ...]):
    result = run("migrate", *args)
    assert result.exit_code == 2, result.output
    assert "No such option" in result.output
    assert not db.parent.exists() and not (tmp_path / "data").exists()


def test_migrate_relative_revisions_in_any_position(db: Path):
    assert run("migrate", "+1").exit_code == 0
    down = run("migrate", "-1", "--down")  # before the option, too
    assert down.exit_code == 0, down.output
    assert "base" in down.output
    assert run("migrate", "head").exit_code == 0
    explicit = run("migrate", "--down", "--", "-1")  # an explicit -- still works
    assert explicit.exit_code == 0, explicit.output
    assert "revision 0000" in explicit.output


@pytest.fixture
def uvicorn_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The options serve would start uvicorn with (it never starts)."""
    calls: list[dict] = []
    monkeypatch.setattr(cli, "run_server", lambda app, options: calls.append(options))
    return calls


def test_serve_port_zero_is_honoured(uvicorn_calls: list[dict], monkeypatch, tmp_path: Path):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    assert run("serve", "--port", "0", "--host", "").exit_code == 0
    assert uvicorn_calls[-1]["port"] == 0
    assert uvicorn_calls[-1]["host"] == ""
    assert run("serve").exit_code == 0
    assert (uvicorn_calls[-1]["port"], uvicorn_calls[-1]["host"]) == (9100, "127.0.0.1")


def test_main_module_import_does_not_run_the_cli():
    sys.modules.pop("boardtape.__main__", None)
    importlib.import_module("boardtape.__main__")  # SystemExit here would fail the test


def test_python_dash_m(tmp_path: Path):
    result = subprocess.run(
        [sys.executable, "-m", "boardtape", "version"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"boardtape {__version__}")


# ---- what migrate prints, and what it leaves behind -----------------------------


@pytest.fixture
def fake_migrations(monkeypatch: pytest.MonkeyPatch) -> dict[str, BaseException]:
    """Stub the migration functions; ``raises[name]`` makes one fail."""
    from boardtape.db import migrate as m

    raises: dict[str, BaseException] = {}

    def stub(name: str, result: str):
        def run_it(*_args, **_kw) -> str:
            if name in raises:
                raise raises[name]
            return result

        return run_it

    monkeypatch.setattr(m, "upgrade", stub("upgrade", "0001"))
    monkeypatch.setattr(m, "downgrade", stub("downgrade", "base"))
    monkeypatch.setattr(m, "check", stub("check", ""))
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", PG_WITH_PASSWORD)
    return raises


MIGRATE_ARGS = [("migrate",), ("migrate", "--down", "-1"), ("migrate", "--check")]


@pytest.mark.parametrize("args", MIGRATE_ARGS)
def test_migrate_never_prints_the_database_password(fake_migrations, args: tuple[str, ...]):
    result = run(*args)
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output
    assert "postgresql+psycopg://bt:***@db/bt" in result.output


@pytest.mark.parametrize("args", MIGRATE_ARGS)
@pytest.mark.parametrize("error", ["sqlalchemy", "oserror"])
def test_migrate_failures_are_one_line_without_the_password(
    fake_migrations, args: tuple[str, ...], error: str
):
    from sqlalchemy.exc import OperationalError

    name = {"--down": "downgrade", "--check": "check"}.get(args[1] if len(args) > 1 else "", "")
    exc: BaseException = (
        OperationalError("SELECT 1", None, Exception("server closed the connection"))
        if error == "sqlalchemy"
        else OSError(28, "No space left on device")
    )
    fake_migrations[name or "upgrade"] = exc
    result = run(*args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert result.output.startswith("error: database postgresql+psycopg://bt:***@db/bt: ")
    assert len(result.output.strip().splitlines()) == 1
    assert PASSWORD not in result.output


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        ("sqlalchemy-empty", "(builtins.Exception)"),
        ("sqlalchemy-blank", "(builtins.Exception)"),
        ("oserror-empty", "OSError"),
        ("oserror-blank-first-line", "No space left"),
    ],
)
def test_migrate_driver_errors_with_empty_messages_are_one_line(
    fake_migrations, error: str, shown: str
):
    from sqlalchemy.exc import OperationalError

    exc: BaseException = {
        "sqlalchemy-empty": OperationalError("SELECT 1", None, Exception("")),
        "sqlalchemy-blank": OperationalError("SELECT 1", None, Exception(" \n ")),
        "oserror-empty": OSError(),
        "oserror-blank-first-line": OSError("\nNo space left"),
    }[error]
    fake_migrations["upgrade"] = exc
    result = run("migrate")
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert result.output == f"error: database postgresql+psycopg://bt:***@db/bt: {shown}\n"
    assert PASSWORD not in result.output


def test_migrate_removes_its_alembic_log_handler(fake_migrations):
    import logging

    alembic_log = logging.getLogger("alembic")
    before = list(alembic_log.handlers)
    for args in (*MIGRATE_ARGS, ("migrate",)):
        assert run(*args).exit_code == 0
        assert alembic_log.handlers == before
    fake_migrations["upgrade"] = OSError(5, "I/O error")
    assert run("migrate").exit_code == 1
    assert alembic_log.handlers == before


def test_serve_trusts_forwarded_headers_only_when_configured(
    uvicorn_calls: list[dict], monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    assert run("serve").exit_code == 0
    assert uvicorn_calls[-1]["proxy_headers"] is False
    assert uvicorn_calls[-1]["forwarded_allow_ips"] is None
    monkeypatch.setenv("BOARDTAPE__SERVER__FORWARDED_ALLOW_IPS", "172.16.0.0/12")
    get_settings.cache_clear()
    assert run("serve").exit_code == 0
    assert uvicorn_calls[-1]["proxy_headers"] is True
    assert uvicorn_calls[-1]["forwarded_allow_ips"] == "172.16.0.0/12"


# ---- what migrate shows of the database URL -------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://bt:hunter2@db/bt?sslpassword=hunter2&sslmode=require",
        "postgresql+psycopg://h/db?password=hunter2",
        "postgresql+psycopg://bt@h/db?sslkey=/hunter2.key&passfile=/hunter2&application_name=bt",
    ],
)
@pytest.mark.parametrize("args", MIGRATE_ARGS)
def test_migrate_hides_passwords_in_the_query_string(
    fake_migrations, monkeypatch: pytest.MonkeyPatch, url: str, args: tuple[str, ...]
):
    """render_as_string(hide_password=True) hid user:password@ only, not ?password=."""
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", url)
    result = run(*args)
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output
    assert "***" in result.output
    fake_migrations["upgrade" if args == ("migrate",) else "x"] = OSError(5, "I/O error")
    failed = run(*args)
    assert PASSWORD not in failed.output


def test_migrate_names_the_absolute_sqlite_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_migrations
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "sqlite+aiosqlite:///rel/bt.db")
    result = run("migrate")
    assert result.exit_code == 0, result.output
    assert f"sqlite+aiosqlite:///{tmp_path / 'rel' / 'bt.db'}" in result.output


# ---- port range ------------------------------------------------------------------------


@pytest.mark.parametrize("port", ["70000", "-1", "65536"])
def test_serve_port_option_must_be_in_range(uvicorn_calls: list[dict], port: str):
    """Before: --port 70000 bound port 4464 (70000 - 65536)."""
    result = run("serve", "--port", port)
    assert result.exit_code == 2, result.output
    assert "--port" in result.output
    assert uvicorn_calls == []


def test_config_port_out_of_range_is_one_line(uvicorn_calls: list[dict], monkeypatch):
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "70000")
    result = run("serve")
    assert result.exit_code == 1
    assert result.output.startswith("error: invalid configuration: server.port: ")
    assert len(result.output.splitlines()) == 1 and uvicorn_calls == []


# ---- startup checks --------------------------------------------------------------------


def test_serve_creates_a_private_data_dir(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    result = run("serve")
    assert result.exit_code == 0, result.output
    assert len(uvicorn_calls) == 1
    if os.name == "posix":
        assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "data" / "boardtape.db").stat().st_mode & 0o777 == 0o600


def test_serve_creates_a_private_work_dir(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    result = run("serve")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "data" / "work").is_dir()
    if os.name == "posix":
        assert (tmp_path / "data" / "work").stat().st_mode & 0o777 == 0o700


def test_serve_creates_the_work_dir_it_is_given(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__WORK_DIR", str(tmp_path / "scratch" / "jobs"))
    result = run("serve")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "scratch" / "jobs").is_dir()
    assert not (tmp_path / "data" / "work").exists()


def test_work_dir_that_is_a_file_is_one_line(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    (tmp_path / "scratch").write_text("")
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__WORK_DIR", str(tmp_path / "scratch"))
    result = run("serve")
    assert result.exit_code == 1, result.output
    assert result.output == f"error: work directory {tmp_path / 'scratch'} is not a directory\n"
    assert uvicorn_calls == []


@pytest.mark.parametrize("args", [("serve",), ("migrate",)])
def test_data_dir_that_is_a_file_is_one_line(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args
):
    (tmp_path / "data").write_text("")
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    result = run(*args)
    assert result.exit_code == 1, result.output
    assert result.output == f"error: {_dir_label(args)} {tmp_path / 'data'} is not a directory\n"
    assert uvicorn_calls == []


def _dir_label(args: tuple[str, ...]) -> str:
    return "data directory" if args == ("serve",) else "database directory"


needs_permissions = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs file permissions enforced"
)


@needs_permissions
@pytest.mark.parametrize("args", [("serve",), ("migrate",)])
def test_unwritable_data_dir_is_one_line(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args
):
    """Before: a 25-line traceback, and in Docker a server reported healthy anyway."""
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o500)
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(data))
    try:
        result = run(*args)
    finally:
        data.chmod(0o700)
    assert result.exit_code == 1, result.output
    uid, gid = os.getuid(), os.getgid()
    assert result.output == (
        f"error: {_dir_label(args)} {data} is not writable by uid:gid {uid}:{gid} "
        f"(owner {uid}:{gid}); chown it to {uid}:{gid} (PUID:PGID in Docker)\n"
    )
    assert uvicorn_calls == []


@needs_permissions
def test_uncreatable_data_dir_is_one_line(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    parent = tmp_path / "ro"
    parent.mkdir()
    parent.chmod(0o500)
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(parent / "data"))
    try:
        result = run("serve")
    finally:
        parent.chmod(0o700)
    assert result.exit_code == 1
    assert result.output.startswith(f"error: cannot create data directory {parent / 'data'}: ")
    assert "Permission denied" in result.output and len(result.output.splitlines()) == 1


def test_serve_refuses_an_unopenable_sqlite_database(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    (tmp_path / "a-directory.db").mkdir()
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    url = f"sqlite+aiosqlite:///{tmp_path / 'a-directory.db'}"
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", url)
    result = run("serve")
    assert result.exit_code == 1, result.output
    assert result.output.startswith("error: database sqlite+aiosqlite:///")
    assert "unable to open database file (check that" in result.output
    assert len(result.output.splitlines()) == 1 and uvicorn_calls == []


def _newer_database(db: Path) -> None:
    assert run("migrate").exit_code == 0
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '9999'")
    conn.close()


NEWER = (
    "error: the database is at revision 9999, newer than this version of Boardtape knows "
    "(its latest is {head}); upgrade Boardtape or restore a backup\n"
)


@pytest.mark.parametrize(
    "args", [("migrate",), ("migrate", "--check"), ("migrate", "--down", "base"), ("serve",)]
)
def test_database_newer_than_this_version_is_explained(
    db: Path, uvicorn_calls: list[dict], args: tuple[str, ...]
):
    """Before: alembic's "Can't locate revision identified by '9999'"."""
    from alembic.script import ScriptDirectory

    from boardtape.db import migrate as m

    _newer_database(db)
    head = ScriptDirectory.from_config(m.alembic_config()).get_current_head()
    result = run(*args)
    assert result.exit_code == 1, result.output
    assert result.output == NEWER.format(head=head)
    assert uvicorn_calls == []


def test_serve_warns_about_a_database_behind_head(
    db: Path, uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch
):
    result = run("serve")  # never migrated
    assert result.exit_code == 0, result.output
    assert "warning: the database is at revision base, behind " in result.output
    assert len(uvicorn_calls) == 1
    assert run("migrate").exit_code == 0
    again = run("serve")
    assert again.exit_code == 0 and again.output == ""


@pytest.mark.parametrize(
    "error",
    [
        "attempt to write a readonly database",
        "disk I/O error",
        "database disk image is malformed",
    ],
)
def test_raw_sqlite_errors_get_a_hint(fake_migrations, monkeypatch, tmp_path: Path, error: str):
    from sqlalchemy.exc import OperationalError

    monkeypatch.chdir(tmp_path)  # migrate creates the relative x/ directory here
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "sqlite+aiosqlite:///x/bt.db")
    fake_migrations["upgrade"] = OperationalError("INSERT", None, Exception(error))
    result = run("migrate")
    assert result.exit_code == 1
    assert error in result.output and " (" in result.output.split(error, 1)[1]
    assert len(result.output.splitlines()) == 1


def test_create_app_settings_errors_are_one_line(
    uvicorn_calls: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A setting only create_app() rejects still gets the one-line treatment."""
    from pydantic_settings import SettingsError

    from boardtape.api import app as app_module

    def refuse(_settings):
        raise SettingsError("server.base_url: host is not a valid name")

    monkeypatch.setattr(app_module, "create_app", refuse)
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    result = run("serve")
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert result.output == (
        "error: invalid configuration: server.base_url: host is not a valid name\n"
    )
    assert uvicorn_calls == []


def test_migrate_reports_waiting_for_another_migration(monkeypatch: pytest.MonkeyPatch):
    """PostgreSQL's advisory lock is polled, and the wait is announced once."""
    import asyncio

    from boardtape.db import migrate as m

    class Result:
        def __init__(self, value: object) -> None:
            self.value = value

        def scalar(self) -> object:
            return self.value

    class Conn:
        def __init__(self) -> None:
            self.tries = 0
            self.queries: list[dict] = []

        async def execute(self, statement, params) -> Result:
            self.queries.append(params)
            if "pg_locks" in str(statement):
                assert params == {"high": 0x626F_6172, "low": 0x6474_6170}
                return Result(4242)
            self.tries += 1
            return Result(self.tries > 3)  # held by someone else three times

    monkeypatch.setattr(m, "LOCK_POLL_SECONDS", 0)
    lines: list[str] = []
    handler = __import__("logging").Handler()
    handler.emit = lambda record: lines.append(record.getMessage())  # type: ignore[method-assign]
    m.log.addHandler(handler)
    try:
        asyncio.run(m._postgres_lock(Conn()))  # type: ignore[arg-type]
    finally:
        m.log.removeHandler(handler)
    assert lines == ["waiting for another migration to finish (pid 4242)"]


# ---- the HTTP server's limits ------------------------------------------------------------


def test_serve_uses_h11_with_limits(uvicorn_calls: list[dict], monkeypatch, tmp_path: Path):
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    assert run("serve").exit_code == 0
    options = uvicorn_calls[-1]
    assert options["h11_max_incomplete_event_size"] == cli.MAX_HEADER_BYTES == 64 * 1024
    assert options["limit_concurrency"] == cli.LIMIT_CONCURRENCY
    assert options["timeout_graceful_shutdown"] == cli.GRACEFUL_SHUTDOWN_TIMEOUT
    assert options["timeout_keep_alive"] == cli.KEEP_ALIVE_TIMEOUT
    from uvicorn.protocols.http.h11_impl import H11Protocol

    assert issubclass(options["http"], H11Protocol)


@pytest.fixture
def live_server(tmp_path: Path):
    """A real uvicorn with serve's options on an ephemeral port; header timeout 1 s."""
    import socket
    import threading
    import time

    import uvicorn

    from boardtape.config import Settings

    async def hello(scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    options = cli.server_options(Settings(data_dir=tmp_path), "127.0.0.1", 0)
    options["http"] = cli.http_protocol(header_timeout=1.0)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = uvicorn.Config(hello, lifespan="off", log_level="critical", **options)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    yield sock.getsockname()
    server.should_exit = True
    thread.join(timeout=10)
    sock.close()


def _closed_within(conn, seconds: float) -> tuple[bool, bytes]:
    import time

    conn.settimeout(seconds)
    received = b""
    start = time.monotonic()
    try:
        while time.monotonic() - start < seconds:
            chunk = conn.recv(65536)
            if not chunk:
                return True, received
            received += chunk
    except TimeoutError:
        return False, received
    except ConnectionResetError:
        return True, received
    return False, received


def test_partial_request_head_is_closed_after_the_header_timeout(live_server):
    """Slowloris: a few header bytes and then silence held the connection forever."""
    import socket

    with socket.create_connection(live_server) as conn:
        conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Slow: ")
        closed, _ = _closed_within(conn, 5)
        assert closed


def test_silent_connection_is_closed_after_the_header_timeout(live_server):
    import socket

    with socket.create_connection(live_server) as conn:
        assert _closed_within(conn, 5)[0]


def test_keep_alive_request_head_is_timed_too(live_server):
    import socket
    import time

    with socket.create_connection(live_server) as conn:
        conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        time.sleep(0.2)
        assert conn.recv(65536).startswith(b"HTTP/1.1 200")
        time.sleep(1.3)  # longer than the header timeout: idle time is keep-alive's
        conn.sendall(b"GET / HTTP/1.1\r\nHost: local")  # then a second request, stalled
        assert _closed_within(conn, 5)[0]


def test_complete_requests_are_not_cut_off(live_server):
    import socket
    import time

    with socket.create_connection(live_server) as conn:
        conn.sendall(b"GET / HTTP/1.1\r\n")
        time.sleep(0.1)
        conn.sendall(b"Host: localhost\r\n\r\n")  # in time, though split
        time.sleep(1.5)  # the timer would have fired by now
        conn.settimeout(5)
        assert conn.recv(65536).startswith(b"HTTP/1.1 200")


def test_oversized_request_head_is_refused(live_server):
    """httptools buffered headers without limit; h11 stops at 64 KiB."""
    import socket

    with socket.create_connection(live_server) as conn:
        conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n")
        try:
            for _ in range(200):  # up to 1.6 MB, never finishing the head
                conn.sendall(b"X-Big: " + b"a" * 8000 + b"\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # refused before we were done
        closed, received = _closed_within(conn, 5)
        assert closed
        assert received.startswith((b"HTTP/1.1 400", b"HTTP/1.1 431")), received[:80]


def test_force_quit_still_runs_the_app_shutdown():
    """Second Ctrl-C: uvicorn skipped the lifespan shutdown (engine.dispose()) before."""
    import asyncio
    import socket
    import threading
    import time

    import uvicorn

    events: list[str] = []

    async def app(scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                else:
                    events.append("shutdown")  # where the app disposes its engine
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        await asyncio.sleep(30)  # a request that never finishes

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = uvicorn.Config(app, log_level="critical", http=cli.http_protocol())
    server = cli.server_class()(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    with socket.create_connection(sock.getsockname()) as conn:
        conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        time.sleep(0.2)
        server.should_exit = True  # first Ctrl-C: waits for the request ...
        time.sleep(0.3)
        server.force_exit = True  # ... second Ctrl-C: force quit
        thread.join(timeout=10)
    sock.close()
    assert not thread.is_alive()
    assert events == ["shutdown"]
