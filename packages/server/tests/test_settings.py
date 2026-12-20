# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
import os
import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.engine import make_url

from boardtape.config import Settings
from boardtape.config import settings as settings_module
from boardtape.db.engine import ensure_sqlite_parent_dir, sqlite_file

PASSWORD = "hunter2"
PG_WITH_PASSWORD = f"postgresql+psycopg://bt:{PASSWORD}@db/bt"
needs_permissions = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs file permissions enforced"
)


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def write(text: str) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setenv("BOARDTAPE_CONFIG", str(path))
        return path

    return write


def test_defaults(config):
    config("")
    s = Settings()
    assert s.database_url == "sqlite+aiosqlite:///data/boardtape.db"
    assert s.server.port == 8000


def test_default_config_file_may_be_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BOARDTAPE_CONFIG")
    monkeypatch.chdir(tmp_path)  # no ./config.yaml here
    assert Settings().server.port == 8000


def test_default_config_file_is_read_from_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BOARDTAPE_CONFIG")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("server:\n  port: 9001\n", encoding="utf-8")
    assert Settings().server.port == 9001


def test_explicit_config_file_must_exist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE_CONFIG", str(tmp_path / "missing.yaml"))
    with pytest.raises(SettingsError, match=r"BOARDTAPE_CONFIG=.*missing\.yaml does not exist"):
        Settings()


def test_yaml_then_env_precedence(config, monkeypatch: pytest.MonkeyPatch):
    config(
        "data_dir: /srv/bt\nserver:\n  port: 9000\n  host: 0.0.0.0\ncors:\n"
        "  allowed_origins: [https://ui.example.invalid]\n",
    )
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    s = Settings()
    assert s.server.port == 9100  # env beats YAML
    assert s.server.host == "0.0.0.0"  # YAML beats defaults
    assert s.cors.allowed_origins == ["https://ui.example.invalid"]
    assert s.database_url == "sqlite+aiosqlite:////srv/bt/boardtape.db"


def test_explicit_database_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "postgresql+psycopg://bt@db/bt")
    assert Settings().database_url == "postgresql+psycopg://bt@db/bt"


def test_empty_env_does_not_blank_yaml(config, monkeypatch: pytest.MonkeyPatch):
    # compose: BOARDTAPE__SERVER__BASE_URL: ${BT_BASE_URL:-}
    config("server:\n  base_url: https://bt.example.invalid\n")
    monkeypatch.setenv("BOARDTAPE__SERVER__BASE_URL", "")
    assert Settings().server.base_url == "https://bt.example.invalid"


def test_docker_secret_fills_nested_field(tmp_path: Path, config, monkeypatch: pytest.MonkeyPatch):
    config("database:\n  url: sqlite+aiosqlite:///yaml.db\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "database__url").write_text("postgresql+psycopg://bt:s3cret@db/bt\n")
    (secrets / "unrelated_service_password").write_text("x")  # other secrets are ignored
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", str(secrets))
    assert Settings().database_url == "postgresql+psycopg://bt:s3cret@db/bt"  # secret > YAML
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "postgresql+psycopg://bt@env/bt")
    assert Settings().database_url == "postgresql+psycopg://bt@env/bt"  # env > secret


def test_secrets_dir_init_override_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "database__url").write_text("postgresql+psycopg://bt@init/bt")
    # _secrets_dir is pydantic-settings' runtime init option; it isn't in the signature.
    settings = Settings(_secrets_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    assert settings.database_url == "postgresql+psycopg://bt@init/bt"
    monkeypatch.delenv("BOARDTAPE_SECRETS_DIR")
    assert settings_module.secrets_dir() == Path("/run/secrets")


def test_missing_default_secrets_dir_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BOARDTAPE_SECRETS_DIR")
    monkeypatch.setattr(settings_module, "DEFAULT_SECRETS_DIR", str(tmp_path / "nope"))
    assert Settings().server.port == 8000
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", "")  # empty: unset, the default
    assert Settings().server.port == 8000


def test_missing_explicit_secrets_dir_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Before: a typo in BOARDTAPE_SECRETS_DIR silently dropped every secret."""
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", str(tmp_path / "nope"))
    with pytest.raises(SettingsError, match=r"secrets directory .*nope does not exist"):
        Settings()
    with pytest.raises(SettingsError, match=r"secrets directory .*nope does not exist"):
        Settings(_secrets_dir=tmp_path / "nope")  # pyright: ignore[reportCallIssue]
    (tmp_path / "nope").write_text("")
    with pytest.raises(SettingsError, match=r"secrets directory .*nope is not a directory"):
        Settings()


@pytest.mark.parametrize(
    "yaml",
    [
        "database:\n  uri: postgresql+psycopg://bt@db/bt\n",
        "server:\n  prot: 9000\n",
        "web:\n  dsit: /srv/ui\n",
        "cors:\n  allowed_origin: [https://x.invalid]\n",
    ],
)
def test_yaml_typos_in_sections_are_errors(config, yaml: str):
    config(yaml)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Settings()


def test_unknown_top_level_env_is_ignored_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("BOARDTAPE__SOMETHING_ELSE", "1")
    monkeypatch.setenv("BOARDTAPE__OTHER__NESTED", PASSWORD)
    with caplog.at_level(logging.WARNING, logger="boardtape.config.settings"):
        assert Settings().server.port == 8000
    logged = caplog.text
    assert "BOARDTAPE__SOMETHING_ELSE" in logged and "BOARDTAPE__OTHER__NESTED" in logged
    assert PASSWORD not in logged  # names only, never values


def test_known_env_is_not_warned_about(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    monkeypatch.setenv("boardtape__data_dir", "/srv/bt")  # names are case-insensitive
    with caplog.at_level(logging.WARNING, logger="boardtape.config.settings"):
        Settings()
    assert not caplog.records


@pytest.mark.parametrize(
    "yaml",
    [
        f"databse:\n  url: {PG_WITH_PASSWORD}\n",
        f"database_url: {PG_WITH_PASSWORD}\n",
    ],
)
def test_unknown_top_level_yaml_key_is_an_error(config, yaml: str):
    config(yaml)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted") as info:
        Settings()
    key = yaml.split(":", 1)[0]
    assert info.value.errors()[0]["loc"] == (key,)
    assert PASSWORD not in str(info.value)


def test_unknown_init_kwarg_is_an_error():
    with pytest.raises(ValidationError, match="databse"):
        Settings(databse={"url": "sqlite+aiosqlite://"})  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    ("yaml", "env"),
    [
        ("", {"BOARDTAPE__DATABASE__URI": PG_WITH_PASSWORD}),  # unknown key in a section
        (f"database: {PG_WITH_PASSWORD}\n", {}),  # a string where a section belongs
        (f"database:\n  url: {PG_WITH_PASSWORD}\n  echo: maybe\n", {}),
        (f"server:\n  port: {PASSWORD}\n", {}),
        ("", {"BOARDTAPE__DATABASE__URL": f"postgresql+psycopg://bt:{PASSWORD}@db:port/bt"}),
    ],
)
def test_validation_errors_never_show_the_input(
    config, monkeypatch: pytest.MonkeyPatch, yaml: str, env: dict[str, str]
):
    config(yaml)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as info:
        Settings()
    assert PASSWORD not in str(info.value) and PASSWORD not in repr(info.value)


def test_sections_hide_input_on_their_own():
    with pytest.raises(ValidationError) as info:
        settings_module.DatabaseSettings(url=PG_WITH_PASSWORD, echo=PASSWORD)  # pyright: ignore[reportArgumentType]
    assert PASSWORD not in str(info.value)


@pytest.mark.parametrize(
    "url", ["not a url", "", "postgresql+psycopg://bt:hunter2@db:notaport/bt", "://x"]
)
def test_database_url_must_parse(monkeypatch: pytest.MonkeyPatch, config, url: str):
    config(f"database:\n  url: '{url}'\n")
    if not url:  # empty means unset: the SQLite default
        assert Settings().database_url.startswith("sqlite+aiosqlite:///")
        return
    with pytest.raises(ValidationError, match="not a valid database URL") as info:
        Settings()
    assert info.value.errors()[0]["loc"] == ("database", "url")
    assert PASSWORD not in str(info.value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("server:\n  port: [9000\n", r"is not valid YAML at line 3, column 1: expected ','"),
        ("server: {port: 9000\n", "is not valid YAML at line"),
        ("\tserver: 1\n", "is not valid YAML at line 1"),
        ("- server\n- web\n", r"must be a mapping of settings \(key: value\), not a list"),
        ("just text\n", "must be a mapping of settings .*, not a str"),
    ],
)
def test_malformed_yaml_is_a_settings_error(config, text: str, message: str):
    path = config(text)
    with pytest.raises(SettingsError, match=message) as info:
        Settings()
    assert str(path) in str(info.value)


@needs_permissions
def test_unreadable_config_file(config):
    path = config("server:\n  port: 9000\n")
    path.chmod(0)
    with pytest.raises(SettingsError, match=r"cannot read .*config\.yaml: Permission denied"):
        Settings()


@pytest.fixture
def secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir()
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", str(directory))
    return directory


@needs_permissions
def test_unrelated_secrets_are_never_opened(secrets: Path):
    other = secrets / "other_service_password"
    other.write_text("x")
    other.chmod(0)  # would raise PermissionError if read
    (secrets / "not_utf8").write_bytes(b"\xff\xfe")
    (secrets / "a-directory").mkdir()
    (secrets / "SERVER__PORT").write_text("9100\n")  # case-insensitive
    assert Settings().server.port == 9100


@needs_permissions
def test_unreadable_boardtape_secret_names_the_file(secrets: Path):
    secret = secrets / "database__url"
    secret.write_text(PG_WITH_PASSWORD)
    secret.chmod(0)
    with pytest.raises(SettingsError, match=r"cannot read secret .*database__url: Permission"):
        Settings()


def test_non_utf8_boardtape_secret_names_the_file(secrets: Path):
    (secrets / "database__url").write_bytes(b"postgresql+psycopg://bt:\xff@db/bt")
    with pytest.raises(SettingsError, match=r"cannot read secret .*database__url: not UTF-8"):
        Settings()


def test_secret_symlink_out_of_the_directory_is_an_error(secrets: Path, tmp_path: Path):
    """Never followed (as in pydantic-settings), and no longer silently skipped."""
    outside = tmp_path / "outside"
    outside.write_text("9100")
    (secrets / "server__port").symlink_to(outside)
    with pytest.raises(SettingsError, match=r"secret .*server__port links outside"):
        Settings()


def test_secret_symlink_inside_the_directory_is_followed(secrets: Path):
    """Kubernetes secret volumes: name -> ..data/name, ..data -> ..<timestamp>."""
    (secrets / "..2026_01_01").mkdir()
    (secrets / "..2026_01_01" / "server__port").write_text("9100\n")
    (secrets / "..data").symlink_to("..2026_01_01")
    (secrets / "server__port").symlink_to("..data/server__port")
    assert Settings().server.port == 9100


@pytest.mark.parametrize(
    ("kind", "problem"),
    [
        ("directory", "is a directory"),
        ("dangling", "is a broken symbolic link"),
        ("loop", "is a symbolic link loop"),
        ("fifo", "is a FIFO"),
    ],
)
def test_secret_that_is_not_a_file_is_an_error(secrets: Path, kind: str, problem: str):
    """Before: skipped, so database__url fell back to the SQLite default."""
    secret = secrets / "database__url"
    if kind == "directory":
        secret.mkdir()
    elif kind == "dangling":
        secret.symlink_to(secrets / "gone")
    elif kind == "loop":
        secret.symlink_to(secrets / "other")
        (secrets / "other").symlink_to(secret)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs here")
        os.mkfifo(secret)  # must not block startup
    with pytest.raises(SettingsError, match=rf"secret .*database__url {problem}"):
        Settings()


def test_unrelated_secret_that_is_not_a_file_is_ignored(secrets: Path):
    (secrets / "other_service").mkdir()
    (secrets / "other_link").symlink_to(secrets / "gone")
    if hasattr(os, "mkfifo"):
        os.mkfifo(secrets / "other_fifo")
    assert Settings().server.port == 8000


def test_secret_size_is_capped_per_file_not_per_directory(secrets: Path):
    """pydantic-settings refuses a directory over 16 MiB in total, other services' too."""
    with (secrets / "other_service_tls_bundle.pem").open("wb") as bundle:
        bundle.truncate(17 << 20)  # sparse: 17 MiB without writing them
    (secrets / "server__port").write_text("9100\n")
    assert Settings().server.port == 9100
    big = "postgresql+psycopg://bt@db/bt?options=" + "x" * settings_module.MAX_SECRET_BYTES
    (secrets / "database__url").write_text(big)
    with pytest.raises(SettingsError, match=r"secret .*database__url is larger than 64 KiB"):
        Settings()


def test_secrets_source_accepts_both_load_secrets_signatures(secrets: Path):
    """pydantic-settings 2.16.4 calls load_secrets(path, max_size); 2.16.3 load_secrets(path)."""
    (secrets / "server__port").write_text("9100\n")
    (secrets / "unrelated").write_bytes(b"x" * 100)
    source = settings_module._SecretsSource
    assert source.load_secrets(secrets) == {"server__port": "9100"}
    # The new call passes the directory-wide budget: smaller than the unrelated file.
    assert source.load_secrets(secrets, 10) == {"server__port": "9100"}
    assert source.load_secrets(secrets, max_size=None) == {"server__port": "9100"}


def test_settings_load_with_the_newer_pydantic_settings_call(
    secrets: Path, monkeypatch: pytest.MonkeyPatch
):
    """Simulates 2.16.4's _load_env_vars, which passes max_size positionally."""
    from pydantic_settings.sources.utils import parse_env_vars

    (secrets / "server__port").write_text("9100\n")

    def load_env_vars(self):
        loaded: dict[str, str | None] = {}
        for path in self.secrets_paths:
            found = self.load_secrets(path, self.secrets_dir_max_size)
            loaded.update(parse_env_vars(found, self.case_sensitive, False, None))
        return loaded

    monkeypatch.setattr(settings_module._SecretsSource, "_load_env_vars", load_env_vars)
    assert Settings().server.port == 9100


@pytest.mark.parametrize("name", ["a b", "a%20b", "a?b", "50%", "a#b", "zoë"])
def test_data_dir_is_quoted_in_the_default_url(tmp_path: Path, name: str):
    data_dir = tmp_path / name / "data"
    s = Settings(data_dir=data_dir)
    expected = data_dir / "boardtape.db"
    assert make_url(s.database_url).database == expected.as_posix()
    assert sqlite_file(s.database_url) == expected
    ensure_sqlite_parent_dir(s.database_url)
    assert data_dir.is_dir()
    assert [p.name for p in tmp_path.iterdir()] == [name]  # nothing created elsewhere


def test_unknown_key_in_env_section_is_an_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__DATABASE__URI", "postgresql+psycopg://bt@db/bt")
    with pytest.raises(ValidationError, match=r"database\.uri"):
        Settings()


def test_database_url_not_in_repr(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "postgresql+psycopg://bt:hunter2@db/bt")
    s = Settings()
    assert "hunter2" not in repr(s) and "hunter2" not in str(s)
    assert "hunter2" not in repr(s.database)


def test_yaml_is_read_as_utf8_whatever_the_locale(config, monkeypatch: pytest.MonkeyPatch):
    """A non-UTF-8 locale (a Windows code page, LANG=C on old systems) must not matter."""
    path = config("")
    path.write_bytes(
        "server:\n  base_url: https://bt.example.invalid/Zoë\n"
        "cors:\n  allowed_origins: ['https://ångström.example.invalid']\n".encode()
    )
    real_open = Path.open
    encodings: list[str | None] = []

    def latin1_locale(self: Path, mode: str = "r", *args, encoding=None, **kw):
        if self == path:
            encodings.append(encoding)
        if "b" not in mode and encoding is None:
            encoding = "latin-1"  # what the locale default would give
        return real_open(self, mode, *args, encoding=encoding, **kw)

    monkeypatch.setattr(Path, "open", latin1_locale)
    s = Settings()
    assert encodings in ([], ["utf-8"])  # read as bytes and decoded as UTF-8, or opened so
    assert s.server.base_url == "https://bt.example.invalid/Zoë"
    assert s.cors.allowed_origins == ["https://ångström.example.invalid"]


@pytest.mark.parametrize("content", ["", "\n", "  \t\r\n"])
@pytest.mark.parametrize("name", ["database__url", "data_dir", "DATA_DIR", "server__base_url"])
def test_empty_secret_is_an_error_naming_the_file(secrets: Path, name: str, content: str):
    (secrets / name).write_text(content)
    with pytest.raises(SettingsError, match=rf"secret .*{name} is empty") as info:
        Settings()
    assert str(secrets / name) in str(info.value)


def test_empty_secret_does_not_fall_back_to_defaults(secrets: Path, tmp_path: Path, monkeypatch):
    """Before: an empty database__url meant SQLite, an empty data_dir meant "."."""
    monkeypatch.chdir(tmp_path)
    (secrets / "data_dir").write_text("\n")
    with pytest.raises(SettingsError, match="is empty"):
        Settings()
    (secrets / "data_dir").unlink()
    (secrets / "database__url").write_text("")
    with pytest.raises(SettingsError, match="is empty"):
        Settings()


def test_secret_with_a_value_still_strips_the_newline(secrets: Path):
    (secrets / "data_dir").write_text("/srv/bt\n")
    assert Settings().data_dir == Path("/srv/bt")


@pytest.mark.parametrize(
    ("name", "hint"),
    [
        ("BOARDTAPE_BASE_URL", "renamed to BT_BASE_URL, a docker compose variable"),
        ("BOARDTAPE_PORT", "renamed to BT_PORT, a docker compose variable"),
        ("BOARDTAPE_BIND", "renamed to BT_BIND, a docker compose variable"),
        ("BOARDTAPE_VERSION", "renamed to BT_VERSION, a docker compose variable"),
        ("BOARDTAPE_DATA", "renamed to BT_DATA, a docker compose variable"),
        ("BOARDTAPE_LIBRARY", "renamed to BT_LIBRARY, a docker compose variable"),
        ("BOARDTAPE_ALLOWED_HOSTS", "renamed to BT_ALLOWED_HOSTS, a docker compose variable"),
        ("BOARDTAPE_FFMPEG", "renamed to BOARDTAPE__TOOLS__FFMPEG"),
        ("BOARDTAPE_FFPROBE", "renamed to BOARDTAPE__TOOLS__FFPROBE"),
        ("BOARDTAPE_WORK_DIR", "did you mean BOARDTAPE__WORK_DIR"),
        ("BOARDTAPE_SERVER__BASE_URL", "did you mean BOARDTAPE__SERVER__BASE_URL"),
        ("BOARDTAPE_DATABASE_URL", "did you mean BOARDTAPE__DATABASE__URL"),
        ("BOARDTAPE_DATA_DIR", "did you mean BOARDTAPE__DATA_DIR"),
        ("BOARDTAPE_HOST", "did you mean BOARDTAPE__SERVER__HOST"),
        ("BOARDTAPE_NONSENSE", "two underscores: BOARDTAPE__<SECTION>__<KEY>"),
        ("boardtape_config", "two underscores"),  # names are matched exactly
    ],
)
def test_single_underscore_env_is_an_error(monkeypatch: pytest.MonkeyPatch, name: str, hint: str):
    monkeypatch.setenv(name, PG_WITH_PASSWORD)
    with pytest.raises(SettingsError) as info:
        Settings()
    message = str(info.value)
    assert f"unknown environment variable(s): {name} (" in message
    assert hint in message
    assert PASSWORD not in message and PG_WITH_PASSWORD not in repr(info.value)


def test_every_unknown_single_underscore_env_is_listed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE_PORT", "9000")
    monkeypatch.setenv("BOARDTAPE_BASE_URL", "https://bt.example.invalid")
    with pytest.raises(SettingsError, match=r"BOARDTAPE_BASE_URL .*; BOARDTAPE_PORT "):
        Settings()


@pytest.mark.parametrize("name", sorted(settings_module.KNOWN_ENV - {"BOARDTAPE_CONFIG"}))
def test_known_single_underscore_env_is_fine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
):
    # The secrets directory must exist when named; the others are read elsewhere.
    monkeypatch.setenv(name, str(tmp_path) if name == "BOARDTAPE_SECRETS_DIR" else "/nonexistent")
    assert Settings().server.port == 8000


def test_known_env_matches_what_the_code_reads():
    """Every BOARDTAPE_* name read in the source tree must be allowlisted."""
    root = Path(__file__).resolve().parents[2]
    pattern = re.compile(r"""["'](BOARDTAPE_(?!_)[A-Z0-9_]+)["']""")
    found = {
        name
        for path in [*root.glob("*/src/**/*.py"), *root.glob("*/tests/**/*.py")]
        for name in pattern.findall(path.read_text(encoding="utf-8"))
    }
    expected = {"BOARDTAPE_CONFIG", "BOARDTAPE_SECRETS_DIR", "BOARDTAPE_TEST_DATABASE_URL"}
    assert expected <= found  # the scan sees real reads
    # Test-only names that exist to exercise the error itself are not reads.
    # (Renamed names, listed to give a hint, are not reads either.)
    deliberate = settings_module.RENAMED_ENV.keys() | {
        "BOARDTAPE_WORK_DIR",
        "BOARDTAPE_SERVER__BASE_URL",
        "BOARDTAPE_DATABASE_URL",
        "BOARDTAPE_DATA_DIR",
        "BOARDTAPE_HOST",
        "BOARDTAPE_NONSENSE",
    }
    assert found - deliberate <= settings_module.KNOWN_ENV


def test_compose_interpolation_vars_are_not_passed_to_the_container():
    """compose.yaml uses BT_* only in ${...}, never as a container variable."""
    text = _deploy_file("compose.yaml")
    assert "env_file" not in text
    used = set(re.findall(r"\$\{(BT_[A-Z0-9_]+)", text))
    assert used and used <= set(settings_module.RENAMED_ENV.values()) | NEW_COMPOSE_VARIABLES
    keys = re.findall(r"^\s+-?\s*((?:BOARDTAPE_(?!_)|BT_)[A-Z0-9_]*)\s*[:=]", text, re.MULTILINE)
    assert keys == []


@pytest.mark.parametrize(
    "url",
    ["bt.example.invalid", "/relative", "ftp://bt.example.invalid", "https://", "http://h:x/"],
)
def test_base_url_must_be_absolute_http(config, url: str):
    config(f"server:\n  base_url: '{url}'\n")
    with pytest.raises(ValidationError, match="absolute http") as info:
        Settings()
    assert info.value.errors()[0]["loc"] == ("server", "base_url")


def test_api_docs_default_off(config, monkeypatch: pytest.MonkeyPatch):
    config("")
    assert Settings().server.api_docs is False
    monkeypatch.setenv("BOARDTAPE__SERVER__API_DOCS", "true")
    assert Settings().server.api_docs is True


@pytest.mark.parametrize("text", ['data_dir: ""\n', "data_dir: ''\n", 'data_dir: "  "\n'])
def test_empty_data_dir_in_yaml_is_an_error(config, tmp_path: Path, monkeypatch, text: str):
    """Before: data_dir: "" became ".", so the database landed in the working directory."""
    monkeypatch.chdir(tmp_path)
    config(text)
    with pytest.raises(ValidationError, match=r"data_dir\n.*must not be empty"):
        Settings()


@pytest.mark.parametrize("value", ["", " ", "\t\n"])
def test_empty_data_dir_from_init_is_an_error(value: str):
    with pytest.raises(ValidationError, match="must not be empty"):
        Settings(data_dir=value)  # pyright: ignore[reportArgumentType] - a str, as YAML gives


def test_empty_data_dir_env_is_unset_not_the_working_directory(
    config, monkeypatch: pytest.MonkeyPatch
):
    config("data_dir: /srv/bt\n")
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", "")
    assert Settings().data_dir == Path("/srv/bt")  # compose's ${VAR:-} passthrough


def test_dot_still_means_the_working_directory(config):
    config("data_dir: .\n")
    assert Settings().data_dir == Path(".")


# ---- config.yaml that is not a (sane) file ------------------------------------------


def _make_not_a_file(path: Path, kind: str) -> None:
    if kind == "directory":
        path.mkdir()
    elif kind == "dangling":
        path.symlink_to(path.parent / "gone.yaml")
    elif kind == "loop":
        path.symlink_to(path.parent / "other.yaml")
        (path.parent / "other.yaml").symlink_to(path)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs here")
        os.mkfifo(path)  # reading it would block startup forever


NOT_A_FILE = [
    ("directory", "is a directory"),
    ("dangling", "is a broken symbolic link"),
    ("loop", "is a symbolic link loop"),
    ("fifo", r"is a FIFO \(named pipe\)"),
]


@pytest.mark.parametrize(("kind", "problem"), NOT_A_FILE)
def test_default_config_that_is_not_a_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, problem: str
):
    """Before: silently skipped, so every setting (database.url too) fell back to defaults."""
    monkeypatch.delenv("BOARDTAPE_CONFIG")
    monkeypatch.chdir(tmp_path)
    _make_not_a_file(tmp_path / "config.yaml", kind)
    with pytest.raises(SettingsError, match=rf"config\.yaml {problem}; it must be a regular file"):
        Settings()


def test_config_directory_error_explains_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BOARDTAPE_CONFIG")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").mkdir()  # docker run -v ./missing.yaml:/data/config.yaml
    with pytest.raises(SettingsError, match="bind-mounted file is missing on the host"):
        Settings()


@pytest.mark.parametrize(("kind", "problem"), NOT_A_FILE)
def test_explicit_config_that_is_not_a_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, problem: str
):
    path = tmp_path / "settings.yaml"
    _make_not_a_file(path, kind)
    monkeypatch.setenv("BOARDTAPE_CONFIG", str(path))
    with pytest.raises(SettingsError, match=rf"BOARDTAPE_CONFIG=.*settings\.yaml {problem}"):
        Settings()


def test_non_utf8_config_is_one_line(config):
    path = config("")
    path.write_bytes("data_dir: caf\u00e9\n".encode("latin-1"))
    with pytest.raises(SettingsError) as info:
        Settings()
    assert str(info.value) == f"{path} is not UTF-8 text (byte 0xe9 at offset 13)"


def test_config_is_capped_at_one_mib(config):
    path = config("")
    path.write_text("# padding\n" * (settings_module.MAX_CONFIG_BYTES // 10) + "server: {}\n")
    with pytest.raises(SettingsError, match=r"config\.yaml is larger than 1 MiB"):
        Settings()
    path.write_text("# padding\n" * (settings_module.MAX_CONFIG_BYTES // 10 - 2) + "server: {}\n")
    assert Settings().server.port == 8000  # just under: fine


# ---- server.port, base_url, allowed_hosts --------------------------------------------


@pytest.mark.parametrize("port", [-1, 65536, 70000])
def test_port_must_be_in_range(config, port: int):
    """Before: 70000 was accepted and the socket layer bound 70000 % 65536 = 4464."""
    config(f"server:\n  port: {port}\n")
    with pytest.raises(ValidationError) as info:
        Settings()
    assert info.value.errors()[0]["loc"] == ("server", "port")


@pytest.mark.parametrize("port", [0, 1, 65535])
def test_port_range_edges(config, port: int):
    config(f"server:\n  port: {port}\n")
    assert Settings().server.port == port


@pytest.mark.parametrize(
    "url",
    [
        "https://*.example.invalid",
        "https://bt.*",
        "https://bt example.invalid",
        "https://bt_ex%41mple.invalid",
        "https://-bt.example.invalid",
        "https://bt..example.invalid",
        "https://999.1.1.1",
        "https://user:pw@bt.example.invalid",
    ],
)
def test_base_url_host_must_be_a_plain_name(config, url: str):
    config(f"server:\n  base_url: '{url}'\n")
    with pytest.raises(ValidationError) as info:
        Settings()
    assert info.value.errors()[0]["loc"] == ("server", "base_url")
    assert "pw" not in str(info.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://bt.example.invalid",
        "http://BT.Example.Invalid:8080/sub/",
        "http://192.168.1.20:8000",
        "http://[fd00::20]:8000",
        "https://bücher.example.invalid",
        "http://nas",
        "http://boardtape_app:8000",  # a Docker service name
    ],
)
def test_base_url_hosts_that_are_fine(config, url: str):
    config(f"server:\n  base_url: '{url}'\n")
    assert Settings().server.base_url == url


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("nas.local", "nas.local"),
        ("NAS.Local", "nas.local"),
        ("nas.local.", "nas.local"),
        (" nas ", "nas"),
        ("Bücher.example.invalid", "xn--bcher-kva.example.invalid"),
        ("faß.example.invalid", "xn--fa-hia.example.invalid"),  # IDNA 2008: not "fass"
        ("10.0.0.20", "10.0.0.20"),
        ("::1", "[::1]"),
        ("[FD00:0::20]", "[fd00::20]"),
        ("boardtape_app", "boardtape_app"),
    ],
)
def test_allowed_hosts_are_normalised(config, given: str, stored: str):
    config(f"server:\n  allowed_hosts: ['{given}']\n")
    assert Settings().server.allowed_hosts == [stored]


@pytest.mark.parametrize(
    "entry",
    [
        "https://nas.local",
        "nas.local:8000",
        "nas.local/",
        "*.local",
        "*",
        ".local",
        "nas..local",
        "nas local",
        "",
        "[nas.local]",
        "999.1.1.1",
        "user@nas.local",
        "x" * 64 + ".local",
    ],
)
def test_allowed_hosts_refuse_anything_but_a_host(config, entry: str):
    config(f"server:\n  allowed_hosts: [nas.local, '{entry}']\n")
    with pytest.raises(ValidationError, match="host name or IP address") as info:
        Settings()
    assert info.value.errors()[0]["loc"] == ("server", "allowed_hosts")


@pytest.mark.parametrize(
    "value",
    ['["nas.local", "NAS"]', "nas.local,NAS", " nas.local , nas , ", '["nas.local","nas","nas"]'],
)
def test_allowed_hosts_from_env_json_or_commas(monkeypatch: pytest.MonkeyPatch, value: str):
    monkeypatch.setenv("BOARDTAPE__SERVER__ALLOWED_HOSTS", value)
    assert Settings().server.allowed_hosts == ["nas.local", "nas"]


def test_allowed_hosts_from_env_starting_with_an_ipv6_literal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__SERVER__ALLOWED_HOSTS", "[::1],nas")
    assert Settings().server.allowed_hosts == ["[::1]", "nas"]
    monkeypatch.setenv("BOARDTAPE__SERVER__ALLOWED_HOSTS", "[]")  # compose's default
    assert Settings().server.allowed_hosts == []


def test_allowed_hosts_from_a_secret(secrets: Path):
    (secrets / "server__allowed_hosts").write_text("nas.local,nas\n")
    assert Settings().server.allowed_hosts == ["nas.local", "nas"]


# ---- tool paths, the work directory and compose's own variables (ADR-0019) -----------


def test_tools_default_to_the_names_on_path():
    s = Settings()
    assert (s.tools.ffmpeg, s.tools.ffprobe) == ("ffmpeg", "ffprobe")


def test_tools_from_env_yaml_and_secrets(config, monkeypatch: pytest.MonkeyPatch, secrets: Path):
    config("tools:\n  ffmpeg: /opt/ff/bin/ffmpeg\n  ffprobe: /opt/ff/bin/ffprobe\n")
    assert Settings().tools.ffprobe == "/opt/ff/bin/ffprobe"
    (secrets / "tools__ffprobe").write_text("/srv/ffprobe\n")
    assert Settings().tools.ffprobe == "/srv/ffprobe"
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", "/usr/local/bin/ffmpeg")
    assert Settings().tools.ffmpeg == "/usr/local/bin/ffmpeg"


def test_media_code_runs_the_configured_tools(monkeypatch: pytest.MonkeyPatch):
    from boardtape.media.probe import ffmpeg_bin, ffprobe_bin

    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", "/opt/a/ffmpeg")
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", "/opt/a/ffprobe")
    settings_module.get_settings.cache_clear()
    assert (ffmpeg_bin(), ffprobe_bin()) == ("/opt/a/ffmpeg", "/opt/a/ffprobe")


@pytest.mark.parametrize("text", ['tools: {ffmpeg: ""}', 'tools: {ffprobe: "  "}'])
def test_empty_tool_is_an_error(config, text: str):
    config(text)
    with pytest.raises(ValidationError, match="must name a program"):
        Settings()


def test_unknown_tool_is_an_error(config):
    config("tools: {yt_dlp: /usr/bin/yt-dlp}")
    with pytest.raises(ValidationError, match=r"tools\.yt_dlp"):
        Settings()


def test_work_dir_defaults_to_work_in_the_data_dir(monkeypatch: pytest.MonkeyPatch):
    assert Settings().work_dir == Path("data/work")
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", "/srv/bt")
    assert Settings().work_dir == Path("/srv/bt/work")
    assert Settings(data_dir=Path("/elsewhere")).work_dir == Path("/elsewhere/work")


def test_work_dir_can_be_set(config, monkeypatch: pytest.MonkeyPatch, secrets: Path):
    config("work_dir: /scratch/yaml\n")
    assert Settings().work_dir == Path("/scratch/yaml")
    (secrets / "work_dir").write_text("/scratch/secret\n")
    assert Settings().work_dir == Path("/scratch/secret")
    monkeypatch.setenv("BOARDTAPE__WORK_DIR", "/scratch/env")
    s = Settings()
    assert s.work_dir == Path("/scratch/env")
    assert s.data_dir == Path("data")  # the database stays where it was


def test_empty_work_dir_is_an_error(config):
    config('work_dir: ""\n')
    with pytest.raises(ValidationError, match="work_dir"):
        Settings()


def test_invalid_data_dir_is_reported_not_the_work_dir_default(config):
    config("data_dir: [1, 2]\n")
    with pytest.raises(ValidationError) as info:
        Settings()
    assert [e["loc"] for e in info.value.errors()] == [("data_dir",)]


def test_compose_variables_are_never_read(monkeypatch: pytest.MonkeyPatch, caplog):
    """BT_* names in the container change nothing and log nothing."""
    for name in ("BT_VERSION", "BT_PORT", "BT_DATA", "BT_BASE_URL", "BT_SOMETHING_NEW"):
        monkeypatch.setenv(name, "9999")
    with caplog.at_level(logging.WARNING, logger=settings_module.__name__):
        s = Settings()
    assert s.server.port == 8000 and s.server.base_url is None
    assert caplog.records == []


DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "compose"
#: Compose variables that are not Boardtape's own and keep their names.
OTHER_COMPOSE_VARIABLES = {"PUID", "PGID", "TZ", "BGUTIL_IMAGE_TAG"}
#: Compose variables added after 0.1.0a1, so never renamed from a BOARDTAPE_* name.
NEW_COMPOSE_VARIABLES = {"BT_IMPORT"}
_INTERPOLATION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")


def _deploy_file(name: str) -> str:
    path = DEPLOY / name
    if not path.is_file():
        pytest.skip("deploy/compose not in this checkout")
    return path.read_text(encoding="utf-8")


def _env_example_names() -> set[str]:
    lines = _deploy_file(".env.example").splitlines()
    return {
        line.split("=", 1)[0].strip()
        for line in lines
        if "=" in line and not line.lstrip().startswith("#")
    }


def test_compose_variables_take_a_prefix_the_server_never_reads():
    used: set[str] = set()
    for name in ("compose.yaml", "compose.build.yaml"):
        used |= set(_INTERPOLATION.findall(_deploy_file(name)))
    defined = _env_example_names()
    for names in (used, defined):
        ours = names - OTHER_COMPOSE_VARIABLES
        assert ours, "the scan finds the compose variables"
        assert all(n.startswith(settings_module.COMPOSE_ENV_PREFIX) for n in ours), ours
        assert not any(n.upper().startswith("BOARDTAPE") for n in names), names
    # .env.example documents every variable compose.yaml reads.
    assert used <= defined


def test_every_renamed_compose_variable_exists():
    renamed = {
        new
        for new in settings_module.RENAMED_ENV.values()
        if new.startswith(settings_module.COMPOSE_ENV_PREFIX)
    }
    assert renamed == _env_example_names() - OTHER_COMPOSE_VARIABLES - NEW_COMPOSE_VARIABLES
    assert all(n.startswith(settings_module.COMPOSE_ENV_PREFIX) for n in NEW_COMPOSE_VARIABLES)


def test_the_compose_prefix_is_outside_the_servers():
    prefix = settings_module.COMPOSE_ENV_PREFIX
    assert not prefix.upper().startswith("BOARDTAPE")
    assert not settings_module.ENV_PREFIX.startswith(prefix)
