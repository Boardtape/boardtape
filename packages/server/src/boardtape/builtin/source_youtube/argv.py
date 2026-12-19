# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""yt-dlp argument builder for one download job.

Ported from the prototype's sync script: the format chain, live/upcoming match
filter, request pacing, PO-token extractor args and cookie handling are the same.
What changed:

- dedupe moves to the database (no ``--download-archive``);
- files land in the job's workdir, named by id (library paths come from layout
  templates at publish time);
- the thumbnail is written, not embedded (artwork is normalised by the rendition
  pipeline);
- the chapters are not embedded: they reach a publication as a tracklist, read
  from the stored metadata (SET-3), and the render writes the plan's only (PUB-1);
- progress is machine-readable JSON lines, and the finished file is printed,
  both behind a per-job token (see ``StdoutMarkers``);
- yt-dlp gets a private copy of the cookie file (see ``install_cookies``).

A job makes a ``StdoutMarkers`` and runs ``prepare_download``, or
``install_cookies`` then ``download_argv`` with the path it returned.
``download_argv`` only builds a list, but refuses to build one with cookies
configured unless that copy exists: yt-dlp silently runs cookie-free when its
cookie file is unreadable, and a configured credential must never be dropped
silently.

``extra_args`` is an escape hatch editable by anyone who can edit plugin config.
``check_extra_args`` parses it with yt-dlp's own option parser, and the rule is:

- options only: no positional arguments (an extra URL such as ``--geo-bypass
  http://169.254.169.254/``), no bare ``--`` (it would turn the rest into URLs)
  and no option left without its value (it would swallow the builder's ``--``);
- long options spelled out: an abbreviation is checked against the yt-dlp
  Boardtape imports, but resolved again by the ``yt-dlp`` that runs, which on a
  bare-metal install may be another version with other options;
- no option in ``DENIED_OPTIONS``, however it is spelled: any alias, a short
  cluster (``-xo FILE``), ``--opt=value`` or an optparse prefix abbreviation.
  The check runs on the option object yt-dlp resolves, before its action runs;
- ``--extractor-args`` only for the extractors in ``ALLOWED_EXTRACTOR_ARG_KEYS``
  (``youtube``, ``youtubetab``) and never the arguments in ``DENIED_EXTRACTOR_ARGS``
  (``youtube:innertube_host``, ``pot_trace``, ``jsc_trace``). Checked on
  the mapping yt-dlp's parser builds (keys lower-cased, every occurrence), so
  ``youtubepot-*`` (PO-token providers: the bgutil script provider runs a
  script from any ``server_home``, the HTTP provider talks to any
  ``base_url``), ``youtubejsc-*``, ``youtube-ejs`` and ``generic`` are refused;
- ``--match-filters`` is taken out of ``extra_args`` and combined with the
  builder's live/upcoming filter (``match_filter_args``): yt-dlp downloads a
  video that passes *any* of its ``--match-filters``, so a filter passed as it
  is would let a live stream through. Each filter must parse (``match_str``);
  ``-``, yt-dlp's interactive prompt, is not a filter.

Denied are options that run programs or load code, read or write files outside
the workdir, load config, change where output or the cookie jar goes (or drop
the configured cookies), send traffic to other hosts (proxies, SponsorBlock, a
forced generic extractor) or weaken TLS; options that write text to stdout,
where it could mimic the job's marker lines (``--print``,
``--progress-template``, ``--get-*``, ``--dump-json``, ``--list-*``), or put
secrets in the job log (``--print-traffic``, ``--dump-pages``, ``--verbose``); options
that rewrite yt-dlp's internal fields (``--parse-metadata`` can set
``__finaldir`` or ``filepath``, moving files anywhere); and options that undo
what the job relies on: ``--no-match-filters`` (drops the live/upcoming
filter) and ``--encoding`` (the builder passes ``--encoding utf-8``, which the
parser reads, whatever the host's locale).

The builder also switches off the bgutil *script* PO-token providers (see
``SCRIPT_POT_DISABLED_HOME``): only the HTTP sidecar provider mints tokens.

yt-dlp writes cookie values into ``<id>.info.json``: the job must run
``infojson.scrub_info_json`` on it before reading or keeping it.

The yt-dlp subprocess must run with ``subprocess_env``, never the server's own
environment: yt-dlp loads plugins from ``$HOME``/``$XDG_CONFIG_HOME`` even with
``--ignore-config``, and the server environment holds secrets such as the
database URL. The Phase 1 runner must pass ``env=subprocess_env(workdir,
os.environ)`` and run the ``yt-dlp`` executable (not ``python -m yt_dlp``, which
would put the working directory on the plugin search path).
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from boardtape_sdk import PluginError

#: Stereo AAC first (SRC-6, ADR-0016 "Audio format"). 141 (256k AAC) needs
#: Premium cookies. Without them the best stereo AAC stream (140) comes next:
#: plain ``bestaudio[ext=m4a]`` picked AAC 5.1 (258), three times the size, in
#: the progress spike, and AC-3 and E-AC-3 formats are ``m4a`` too. ``<=?2``
#: also admits a format whose channel count YouTube doesn't report. The last
#: two choices are the fallbacks: any m4a, else Opus (transcoded to m4a).
FORMAT_CHAIN = (
    "141/bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a]/bestaudio"
)
MATCH_FILTER = "!is_live & live_status!=is_upcoming"
#: Right for a bare-metal install with the bgutil server on the same host. In a
#: container 127.0.0.1 is the container itself: the compose stack's sidecar is
#: ``COMPOSE_POT_BASE_URL``, set through the plugin instance config.
DEFAULT_POT_BASE_URL = "http://127.0.0.1:4416"
COMPOSE_POT_BASE_URL = "http://pot:4416"
_TOKEN = re.compile(r"[0-9a-f]{32}")
#: No control characters, whitespace, ";", "," or backslash (see DownloadOptions), and no
#: query or fragment: bgutil appends its paths ("/ping") to the URL.
_POT_BASE_URL = re.compile(r"https?://[^\x00-\x20\x7f\s;,\\?#]+", re.IGNORECASE)


@dataclass(frozen=True)
class StdoutMarkers:
    """The prefixes of the job's machine-readable stdout lines.

    yt-dlp prints text it got from the video on stdout: when the match filter
    skips a live stream, its log line holds the raw title, and a title may hold
    line breaks. A fixed prefix could therefore be forged by whoever sets a
    title. Each job makes its own ``new()`` markers, with a random token that
    nothing outside the job knows, and parses stdout with the same object.
    """

    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not _TOKEN.fullmatch(self.token):
            raise ValueError("token must be 32 lower-case hex digits")

    @classmethod
    def new(cls) -> StdoutMarkers:
        return cls(secrets.token_hex(16))

    @property
    def progress(self) -> str:
        """Before each ``--progress-template`` line (yt-dlp's progress as JSON)."""
        return f"[boardtape:progress:{self.token}] "

    @property
    def file(self) -> str:
        """Before the ``--print after_move:`` line (the finished file's path)."""
        return f"[boardtape:file:{self.token}] "

    @property
    def entry(self) -> str:
        """Before each ``--print`` line of a listing (one playlist entry as JSON)."""
        return f"[boardtape:entry:{self.token}] "

    @property
    def progress_template(self) -> str:
        return "download:" + self.progress + "%(progress)j"

    @property
    def file_template(self) -> str:
        return "after_move:" + self.file + "%(filepath)s"

    @property
    def entry_template(self) -> str:
        return "video:" + self.entry + "%(.{" + ",".join(ENTRY_FIELDS) + "})j"


#: The fields of a flat playlist entry that ``discover`` prints, as one JSON object.
ENTRY_FIELDS = (
    "id",
    "title",
    "timestamp",
    "release_timestamp",
    "upload_date",
    "live_status",
    "duration",
)


#: The job's private cookie copy, inside the workdir (yt-dlp rewrites it on exit).
COOKIE_COPY_NAME = ".cookies.txt"

# --------------------------------------------------------------------- extra_args
#
# See the module docstring for the rule. Checked against yt_dlp/options.py
# (2026.11.23); tests/test_youtube_extra_args.py re-checks every name against the
# installed yt-dlp.

DENIED_OPTIONS = frozenset(
    {
        # run programs or load code
        "--exec",
        "--exec-before-download",
        "--netrc-cmd",
        "--use-postprocessor",
        "--plugin-dirs",
        "--postprocessor-args",
        "--downloader",
        "--downloader-args",
        "--ffmpeg-location",
        "--js-runtimes",
        "--remote-components",
        "--bidi-workaround",
        "--sponskrub-location",
        "--sponskrub-args",
        "--update",
        "--update-to",
        "--alias",
        "--preset-alias",
        # re-enable behaviour yt-dlp removed for safety (allow-unsafe-ext,
        # allow-unsafe-exec-expansion, old filename sanitization); presets grow
        "--compat-options",
        # configuration and input files
        "--config-locations",
        "--batch-file",
        "--load-info-json",
        "--load-pages",
        "--netrc",
        "--netrc-location",
        "--client-certificate",
        "--client-certificate-key",
        "--enable-file-urls",
        # cookies: managed by the job (install_cookies); no silent cookie-free run
        "--cookies",
        "--no-cookies",
        "--cookies-from-browser",
        # output locations and other files written outside the workdir
        "--output",
        "--paths",
        "--print-to-file",
        "--cache-dir",
        "--rm-cache-dir",
        "--download-archive",
        "--write-pages",
        # attaches the unscrubbed info.json (cookie values, see infojson.py)
        # to an mkv/mka output, which is published
        "--embed-info-json",
        # rewrite internal fields: "__finaldir" or "filepath" move files anywhere
        "--parse-metadata",
        "--replace-in-metadata",
        "--metadata-from-title",
        # traffic to other hosts, or without TLS verification
        "--proxy",
        "--geo-verification-proxy",
        "--cn-verification-proxy",
        "--sponsorblock-mark",
        "--sponsorblock-remove",
        "--sponsorblock-chapter-title",
        "--sponsorblock-api",
        "--force-generic-extractor",
        "--use-extractors",
        "--no-check-certificates",
        "--legacy-server-connect",
        "--prefer-insecure",
        # text on stdout, where it could mimic the job's marker lines
        # (StdoutMarkers)
        "--print",
        "--progress-template",
        "--get-url",
        "--get-title",
        "--get-id",
        "--get-thumbnail",
        "--get-description",
        "--get-duration",
        "--get-filename",
        "--get-format",
        "--dump-json",
        "--dump-single-json",
        "--print-json",
        # secrets in the job log (request headers with cookies, raw pages;
        # --verbose logs each media URL, whose pot= is the PO token, and
        # ffmpeg's command line with it). DownloadOptions.verbose is the
        # operator's switch for debugging.
        "--print-traffic",
        "--dump-pages",
        "--verbose",
        # hand the download to ffmpeg, which logs its input (the media URL,
        # with pot=) at the log level the job keeps (--no-quiet)
        "--download-sections",
        "--hls-prefer-ffmpeg",
        # undo what the job relies on: the live/upcoming filter (extra
        # --match-filters are combined with it instead, see match_filter_args)
        # and UTF-8 output, which the parser reads (the builder passes
        # --encoding utf-8)
        "--no-match-filters",
        "--encoding",
        # print and exit
        "--help",
        "--version",
        "--list-extractors",
        "--extractor-descriptions",
        "--list-impersonate-targets",
        "--list-formats",
        "--list-subs",
        "--list-thumbnails",
        "--ap-list-mso",
    }
)

#: ``--extractor-args`` keys (yt-dlp lower-cases them) allowed in extra_args:
#: YoutubeIE and YoutubeTabIE. Everything else is refused, notably
#: ``youtubepot-*`` (the builder's own PO-token settings), ``youtubejsc-*``,
#: ``youtube-ejs`` and ``generic``.
ALLOWED_EXTRACTOR_ARG_KEYS = frozenset({"youtube", "youtubetab"})
#: Arguments refused even for an allowed key (names as yt-dlp normalises them:
#: lower case, ``-`` becomes ``_``):
#:
#: - ``innertube_host`` sends every API call, with its SAPISIDHASH authorization
#:   header, to an arbitrary host;
#: - ``pot_trace`` and ``jsc_trace`` switch the PO-token and JS-challenge
#:   providers to trace logging, which writes the minted PO tokens, their cache
#:   keys (visitor data, data sync id) and the challenge data into the job log;
#: - ``getpot_bgutil_baseurl`` is the bgutil HTTP provider's deprecated sidecar
#:   URL (2.0.2 refuses it with a warning; an older one would use it).
#:
#: Reviewed against yt-dlp 2026.11.23 and bgutil 2.0.2
#: (``tests/test_youtube_extra_args_audit.py`` lists every ``youtube:`` argument
#: the extractor and the installed plugins read).
DENIED_EXTRACTOR_ARGS = frozenset(
    {
        ("youtube", "innertube_host"),
        ("youtube", "pot_trace"),
        ("youtube", "jsc_trace"),
        ("youtube", "getpot_bgutil_baseurl"),
    }
)

#: The bgutil script PO-token providers (Node and Deno) run
#: ``<server_home>/build/generate_once.js`` or ``<server_home>/src/generate_once.ts``
#: when that file exists, by default under ``~/bgutil-ytdlp-pot-provider/server``.
#: yt-dlp has no switch to disable one provider, so the builder points
#: ``server_home`` below ``/dev/null``, where no file can exist: the providers
#: report themselves unavailable without running anything. Only the HTTP
#: provider (``pot_base_url``) is used.
SCRIPT_POT_DISABLED_HOME = "/dev/null/boardtape-bgutil-script-disabled"


class _Denied(ValueError):
    pass


def _option_names(option: Any) -> frozenset[str]:
    return frozenset(option._long_opts) | frozenset(option._short_opts)


def _guard(option: Any, seen: list[tuple[str, object, str]]) -> Callable[..., Any]:
    process = option.process

    def guarded(opt: str, value: object, values: object, parser: object) -> Any:
        if _option_names(option) & DENIED_OPTIONS:
            raise _Denied(f"yt-dlp option {opt} is not allowed in extra_args")
        result = process(opt, value, values, parser)
        if option.dest == "extractor_args":
            _check_extractor_args(opt, getattr(values, "extractor_args", None))
        seen.append((option.dest, value, opt))
        return result

    return guarded


def _check_extractor_args(opt: str, parsed: object) -> None:
    """Check the mapping yt-dlp built so far; it only ever gains keys."""
    if not isinstance(parsed, dict):
        raise _Denied(f"yt-dlp option {opt} is not allowed in extra_args (unexpected value)")
    for key, args in parsed.items():
        if key not in ALLOWED_EXTRACTOR_ARG_KEYS:
            allowed = ", ".join(sorted(ALLOWED_EXTRACTOR_ARG_KEYS))
            raise _Denied(f"{opt} for {key!r} is not allowed in extra_args (only {allowed})")
        if not isinstance(args, dict):
            raise _Denied(f"{opt} for {key!r} is not allowed in extra_args (unexpected value)")
        for name in args:
            if (key, name) in DENIED_EXTRACTOR_ARGS:
                raise _Denied(f"{opt} {key}:{name} is not allowed in extra_args")


def check_extra_args(args: Sequence[str]) -> None:
    """Parse ``args`` with yt-dlp's own parser; ValueError unless they are allowed.

    Each option is checked before its action runs, so a denied ``--alias`` or
    ``--version`` never takes effect, even during the check. Nothing is read
    from disk: config files are only loaded by ``parseOpts``, not the parser.
    """
    _not_a_string(args, "extra_args")
    split_match_filters(args)


def _not_a_string(args: object, what: str) -> None:
    if isinstance(args, str | bytes):
        raise TypeError(f"{what} must be a sequence of strings, not a single string")


def split_match_filters(args: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Check ``args`` (see ``check_extra_args``) and take out their match filters.

    Returns the other arguments, as given, and the ``--match-filters`` values in
    order (``--match-filters F`` or ``--match-filters=F``). The builder combines
    them with its own filter (``match_filter_args``). ``--break-match-filters``
    values stay in the other arguments, checked the same way.
    """
    import optparse

    from yt_dlp.options import create_parser  # slow import: only when needed
    from yt_dlp.utils import match_str

    _not_a_string(args, "extra_args")
    parser = create_parser()
    seen: list[tuple[str, object, str]] = []
    for option in parser._get_all_options():
        option.process = _guard(option, seen)
    args = tuple(args)
    rargs = list(args)
    values = parser.get_default_values()
    parser.rargs, parser.largs, parser.values = rargs, [], values
    kept: list[str] = []
    filters: list[str] = []
    try:
        while rargs:
            arg = rargs[0]
            if arg == "--":
                raise _Denied("a bare '--' is not allowed in extra_args")
            if arg == "-" or not arg.startswith("-"):
                raise _Denied(
                    f"positional argument {arg!r} is not allowed in extra_args"
                    " (options only: Boardtape adds the URL itself)"
                )
            start = len(args) - len(rargs)
            seen.clear()
            if arg.startswith("--"):
                parser._process_long_opt(rargs, values)
            else:
                parser._process_short_opts(rargs, values)
            step = args[start : len(args) - len(rargs)]
            typed = arg.split("=", 1)[0]
            if arg.startswith("--") and seen and typed != seen[0][2]:
                raise _Denied(
                    f"spell out {seen[0][2]} (not {typed}) in extra_args: an abbreviation"
                    " can mean another option in another yt-dlp version"
                )
            for dest, value, opt in seen:
                if dest in _FILTER_DESTS and value is not None:
                    _check_filter(opt, value, match_str)
            found = [value for dest, value, _opt in seen if dest == "match_filter"]
            if not found:
                kept.extend(step)
                continue
            if len(seen) != 1 or not isinstance(found[0], str):
                raise _Denied(f"{arg!r}: give --match-filters on its own in extra_args")
            filters.append(found[0])
    except _Denied:
        raise
    except optparse.AmbiguousOptionError as exc:
        # optparse lists every candidate: hundreds of names for a short prefix
        raise ValueError(f"extra_args rejected by yt-dlp: ambiguous option {exc.opt_str}") from None
    except optparse.OptParseError as exc:
        # yt-dlp's message is "<usage>\n<prog>: error: <detail>"
        detail = (str(exc).strip().splitlines() or [type(exc).__name__])[-1]
        detail = detail.split("error: ", 1)[-1]
        raise ValueError(f"extra_args rejected by yt-dlp: {detail}") from None
    return tuple(kept), tuple(filters)


#: The options whose value is a yt-dlp match filter.
_FILTER_DESTS = frozenset({"match_filter", "breaking_match_filter"})


def _check_filter(opt: str, value: object, match_str: Callable[..., Any]) -> None:
    """Refuse a filter that is empty, yt-dlp's prompt, or not valid syntax.

    Only the syntax is checked: a bad regular expression or a comparison of the
    wrong type (``duration~=5``) still fails at download time.
    """
    if not isinstance(value, str):
        raise _Denied(f"{opt} is not allowed in extra_args (unexpected value)")
    if not value.strip():
        raise _Denied(f"an empty {opt} is not allowed in extra_args")
    if value.strip() == "-":
        raise _Denied(
            f"{opt} - (yt-dlp's interactive prompt, not a filter) is not allowed in extra_args"
        )
    try:
        match_str(value, {}, incomplete=True)
    except (ValueError, TypeError) as exc:
        raise _Denied(f"{opt} {value!r} is not a valid filter: {exc}") from None


def match_filter_args(user_filters: Sequence[str] = ()) -> list[str]:
    """``--match-filters`` arguments that always skip live streams and premieres.

    yt-dlp downloads a video that passes any one of its ``--match-filters``, and
    within one filter ``&`` means all of its conditions (there is no "or").
    So each user filter gets ``MATCH_FILTER`` in front: the video must be
    neither live nor upcoming, and pass at least one of the user's filters.
    """
    _not_a_string(user_filters, "user_filters")
    if not user_filters:
        return ["--match-filters", MATCH_FILTER]
    return [arg for f in user_filters for arg in ("--match-filters", f"{MATCH_FILTER} & {f}")]


def validate_extra_args(extra_args: object) -> tuple[str, ...]:
    if isinstance(extra_args, str | bytes):
        raise TypeError("extra_args must be a sequence of strings, not a single string")
    if not isinstance(extra_args, list | tuple):
        raise TypeError(f"extra_args must be a list or tuple, not {type(extra_args).__name__}")
    args = tuple(extra_args)
    for arg in args:
        if not isinstance(arg, str):
            raise TypeError(f"extra_args items must be strings, got {type(arg).__name__}")
        if "\0" in arg:
            raise ValueError("extra_args items must not contain NUL characters")
    if args:
        check_extra_args(args)
    return args


def _is_pot_base_url(value: object) -> bool:
    if not isinstance(value, str) or not _POT_BASE_URL.fullmatch(value):
        return False
    try:
        parts = urlsplit(value)
        _ = parts.port  # ValueError unless a number from 0 to 65535
    except ValueError:  # also an unclosed IPv6 bracket
        return False
    return bool(parts.hostname)


@dataclass(frozen=True)
class DownloadOptions:
    #: bgutil PO-token server. Comes from the plugin instance config (Phase 1);
    #: see ``DEFAULT_POT_BASE_URL`` for which value fits which install.
    pot_base_url: str = DEFAULT_POT_BASE_URL
    #: Operator's cookie file. Validated and copied per job, never handed to
    #: yt-dlp directly (see ``install_cookies``).
    cookies: Path | None = None
    audio_quality: str = "256K"
    sleep_requests: float = 1
    sleep_interval: float = 5
    max_sleep_interval: float = 15
    simulate: bool = False
    #: yt-dlp's debug log. It contains each media URL, whose ``pot=`` is the PO
    #: token: an operator's switch for debugging, refused in ``extra_args``.
    verbose: bool = False
    #: Escape hatch for emergencies, configured per plugin instance. Checked by
    #: ``check_extra_args`` (yt-dlp's parser plus ``DENIED_OPTIONS``).
    extra_args: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Pasted into an --extractor-args value, where ";" starts another
        # argument and "," another value.
        if not _is_pot_base_url(self.pot_base_url):
            raise ValueError(
                "pot_base_url must be an http(s) URL with a host, an optional port and"
                " path, and no query, fragment, ';', ',', backslash, whitespace or"
                f" control characters, not {self.pot_base_url!r}"
            )
        object.__setattr__(self, "extra_args", validate_extra_args(self.extra_args))


def pot_extractor_arg(base_url: str) -> str:
    return f"youtubepot-bgutilhttp:base_url={base_url.rstrip('/')}"


def script_pot_disabled_arg() -> str:
    """Extractor arg that keeps the bgutil script providers from running anything."""
    return f"youtubepot-bgutilscript:server_home={SCRIPT_POT_DISABLED_HOME}"


def cookie_copy_path(workdir: Path) -> Path:
    return workdir / COOKIE_COPY_NAME


def install_cookies(options: DownloadOptions, workdir: Path) -> Path | None:
    """Validate the configured cookie file and give this job a private copy.

    A configured file that is missing, empty or unreadable is an error: the job
    never silently falls back to cookie-free mode (the prototype refused to run
    too). yt-dlp rewrites its cookie file on exit, non-atomically, so concurrent
    jobs sharing one file would race, and a read-only secret mount would fail;
    each job therefore gets its own copy (mode 0600) in its workdir.

    The copy is written to a randomly named, exclusively created temporary file
    that replaces the copy atomically, so two jobs sharing a workdir don't
    collide. On any failure the temporary file is removed (no cookie data is
    left behind), and an ``OSError`` (a full disk, a read-only workdir) becomes
    ``PluginError("youtube.cookies_install_failed")``; the message never
    includes cookie content.
    """
    if options.cookies is None:
        return None
    source = options.cookies
    hint = "Export a fresh cookies.txt, or clear the cookies setting to run cookie-free."
    try:
        size = source.stat().st_size
    except FileNotFoundError:
        raise PluginError(
            "youtube.cookies_invalid", f"cookies file {source} does not exist", hint=hint
        ) from None
    except OSError as exc:
        raise PluginError(
            "youtube.cookies_invalid", f"cookies file {source}: {exc.strerror}", hint=hint
        ) from exc
    if not source.is_file():
        raise PluginError(
            "youtube.cookies_invalid", f"cookies file {source} is not a file", hint=hint
        )
    if size == 0:
        raise PluginError("youtube.cookies_invalid", f"cookies file {source} is empty", hint=hint)

    try:
        src = source.open("rb")
    except OSError as exc:
        raise PluginError(
            "youtube.cookies_invalid",
            f"cookies file {source} is not readable: {exc.strerror}",
            hint="Make the cookies file readable by the Boardtape user.",
        ) from exc

    target = cookie_copy_path(workdir)
    partial: str | None = None
    try:
        with src:
            workdir.mkdir(parents=True, exist_ok=True)
            _remove_legacy_partial(target)
            # mkstemp: O_EXCL, mode 0600, a random name no other job uses.
            fd, partial = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".partial", dir=workdir)
            with os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(partial, 0o600)
            os.replace(partial, target)
            partial = None
    except BaseException as exc:
        if partial is not None:
            with contextlib.suppress(OSError):
                os.unlink(partial)
        if isinstance(exc, OSError):
            raise PluginError(
                "youtube.cookies_install_failed",
                f"could not copy the cookies file into the job's work directory: "
                f"{exc.strerror or type(exc).__name__}",
                hint="Check that the work directory is writable and has free space.",
            ) from None
        raise
    return target


def _remove_legacy_partial(target: Path) -> None:
    """Best effort: remove the fixed-name partial copy older versions left after a crash."""
    with contextlib.suppress(OSError):
        target.with_name(target.name + ".partial").unlink(missing_ok=True)


def _check_workdir(workdir: Path) -> None:
    if not workdir.is_absolute():
        raise ValueError(f"workdir must be an absolute path, not {str(workdir)!r}")


def download_argv(
    url: str,
    workdir: Path,
    options: DownloadOptions | None = None,
    *,
    markers: StdoutMarkers,
    cookie_file: Path | None = None,
) -> list[str]:
    """Arguments (without the executable) to download one item into ``workdir``.

    ``markers`` are the job's own (``StdoutMarkers.new()``); parse the output
    with the same object. ``workdir`` must be absolute: yt-dlp prints the
    finished file relative to it otherwise, and the parser wants an absolute path.

    ``cookie_file`` is what :func:`install_cookies` returned. With cookies
    configured it must be the job's copy and exist, else this raises
    ``PluginError("youtube.cookies_invalid")`` rather than build arguments that
    yt-dlp would run cookie-free.
    """
    _check_workdir(workdir)
    options = options or DownloadOptions()
    extra, user_filters = split_match_filters(validate_extra_args(options.extra_args))
    args = [
        *_common_head(options),
        "-f",
        FORMAT_CHAIN,
        # No-op for AAC sources; only the opus/webm fallback is transcoded, so
        # every download is .m4a (the chapter tooling depends on it).
        "-x",
        "--audio-format",
        "m4a",
        "--audio-quality",
        options.audio_quality,
        "-P",
        f"home:{workdir}",
        "-P",
        f"temp:{workdir / '.partial'}",
        "-o",
        "%(id)s.%(ext)s",
        "-o",
        "infojson:%(id)s",
        "-o",
        "thumbnail:%(id)s",
        "--write-info-json",
        "--no-write-playlist-metafiles",
        "--embed-metadata",
        # --embed-metadata would attach the info.json (cookie values included,
        # see infojson.py) to an mkv/mka output
        "--no-embed-info-json",
        # --embed-metadata would also embed the video's chapters. They reach a
        # publication only as a tracklist (SET-2, SET-3), never through the
        # working copy (PUB-1, #188).
        "--no-embed-chapters",
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        *match_filter_args(user_filters),
        "--no-overwrites",
        "--continue",
        "--no-playlist",
        "--newline",
        "--progress",
        "--progress-template",
        markers.progress_template,
        "--sleep-requests",
        _num(options.sleep_requests),
        "--sleep-interval",
        _num(options.sleep_interval),
        "--max-sleep-interval",
        _num(options.max_sleep_interval),
        "--print",
        markers.file_template,
        "--no-quiet",  # --print implies --quiet; keep yt-dlp's normal log for the job log
    ]
    args += _cookie_args(workdir, options, cookie_file)
    if options.simulate:
        args.append("--simulate")
    if options.verbose:
        args.append("--verbose")
    args += extra
    args += ["--", url]
    return args


def _common_head(options: DownloadOptions) -> list[str]:
    """What every run starts with: no config, UTF-8 output, PO tokens from the sidecar only."""
    return [
        "--ignore-config",
        # the parser reads UTF-8, whatever the host's locale
        "--encoding",
        "utf-8",
        "--extractor-args",
        pot_extractor_arg(options.pot_base_url),
        "--extractor-args",
        script_pot_disabled_arg(),
    ]


def _common_tail(
    url: str, workdir: Path, options: DownloadOptions, cookie_file: Path | None
) -> list[str]:
    """Pacing, cookies, the debug switch, ``extra_args`` (no filters) and the URL."""
    extra, _filters = split_match_filters(validate_extra_args(options.extra_args))
    args = [
        "--sleep-requests",
        _num(options.sleep_requests),
        "--no-quiet",  # --print implies --quiet; keep yt-dlp's normal log for the job log
    ]
    args += _cookie_args(workdir, options, cookie_file)
    if options.verbose:
        args.append("--verbose")
    args += extra
    args += ["--", url]
    return args


def discover_argv(
    url: str,
    workdir: Path,
    options: DownloadOptions | None = None,
    *,
    markers: StdoutMarkers,
    cookie_file: Path | None = None,
) -> list[str]:
    """Arguments to list the items of a playlist or channel, one JSON line each.

    yt-dlp resolves the listing without visiting each video (``--flat-playlist``)
    and lazily (``--lazy-playlist``), so a caller that stops early stops the
    run. Each entry is printed behind ``markers.entry`` with the fields in
    ``ENTRY_FIELDS``; nothing is downloaded and nothing is written but the
    subprocess's own ``HOME`` under ``workdir``. ``extra_args`` apply, except
    their match filters, which are for downloads.
    """
    _check_workdir(workdir)
    options = options or DownloadOptions()
    return [
        *_common_head(options),
        "--flat-playlist",
        "--lazy-playlist",
        "--yes-playlist",
        "--skip-download",
        "--no-write-info-json",
        "--no-write-thumbnail",
        "--newline",
        "--print",
        markers.entry_template,
        *_common_tail(url, workdir, options, cookie_file),
    ]


def metadata_argv(
    url: str,
    workdir: Path,
    options: DownloadOptions | None = None,
    *,
    cookie_file: Path | None = None,
) -> list[str]:
    """Arguments to write one item's ``<id>.info.json`` into ``workdir``, and nothing else.

    The job must scrub the file (``infojson.scrub_info_json``) before reading it.
    The live/upcoming filter is not applied: describing a stream is harmless.
    """
    _check_workdir(workdir)
    options = options or DownloadOptions()
    return [
        *_common_head(options),
        "--skip-download",
        "--no-playlist",
        "-P",
        f"home:{workdir}",
        "-P",
        f"temp:{workdir / '.partial'}",
        "-o",
        "infojson:%(id)s",
        "--write-info-json",
        "--no-write-playlist-metafiles",
        "--no-write-thumbnail",
        *_common_tail(url, workdir, options, cookie_file),
    ]


def prepare_download(
    url: str,
    workdir: Path,
    options: DownloadOptions | None = None,
    *,
    markers: StdoutMarkers,
) -> list[str]:
    """``install_cookies`` then ``download_argv``: what a download job runs."""
    _check_workdir(workdir)
    options = options or DownloadOptions()
    cookie_file = install_cookies(options, workdir)
    return download_argv(url, workdir, options, markers=markers, cookie_file=cookie_file)


#: Directory inside the job's workdir that the yt-dlp subprocess gets as HOME.
SUBPROCESS_HOME_NAME = ".home"
#: Variables ``subprocess_env`` copies from the server environment when set.
_PASSED_ENV = ("LANG", "LC_ALL", "TZ")


def read_only_deno_dir(base: Mapping[str, str]) -> str | None:
    """``base``'s ``DENO_DIR``, if it names a directory this process cannot write.

    Deno, as yt-dlp runs it to solve YouTube's challenges (``--cached-only``,
    ``--no-code-cache``, ``--no-remote``, ``--no-npm``), loads nothing from its
    cache, and runs with a cache it cannot write (ADR-0016). A shared cache
    that every job could write would let one job leave entries that a later
    job runs, so a writable ``DENO_DIR`` is not passed: the job then gets its
    own cache under its HOME, as without one. The image sets ``DENO_DIR`` to an
    empty directory on its read-only root.
    """
    value = base.get("DENO_DIR")
    if not value or not os.path.isabs(value) or not os.path.isdir(value):
        return None
    if os.access(value, os.W_OK):
        return None
    return value


def subprocess_env(workdir: Path, base: Mapping[str, str]) -> dict[str, str]:
    """The complete environment for the yt-dlp subprocess of one job.

    Nothing else from ``base`` (the server's environment) is passed: no
    ``BOARDTAPE*`` settings (the database URL carries a password), no
    ``PYTHON*`` variables (``PYTHONPATH`` would add plugin directories), no
    proxy variables (yt-dlp would send YouTube traffic through them; a proxy is
    an explicit setting, not something inherited), no ``SSL_*`` overrides.

    ``HOME`` and the XDG base directories point inside ``workdir``: yt-dlp loads
    plugins from ``$XDG_CONFIG_HOME/yt-dlp/plugins``, ``~/.yt-dlp/plugins`` and
    ``~/yt-dlp-plugins`` even with ``--ignore-config``, and the bgutil script
    provider looks for its server under ``~``. ``--no-plugin-dirs`` is no
    alternative: it also disables the pip-installed bgutil HTTP provider.

    ``PATH`` keeps only absolute entries (an empty or relative entry would
    search the working directory) and falls back to ``os.defpath``. ``LANG``
    defaults to ``C.UTF-8`` when no locale is set, so file paths in the
    marker lines are UTF-8. ``DENO_DIR`` is passed only when
    :func:`read_only_deno_dir` accepts it. Creates nothing.
    """
    home = Path(os.path.abspath(workdir)) / SUBPROCESS_HOME_NAME
    path = os.pathsep.join(
        entry
        for entry in (base.get("PATH") or "").split(os.pathsep)
        if entry and os.path.isabs(entry)
    )
    env = {
        "PATH": path or os.defpath,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
    }
    for name in _PASSED_ENV:
        if value := base.get(name):
            env[name] = value
    if deno_dir := read_only_deno_dir(base):
        env["DENO_DIR"] = deno_dir
    if "LANG" not in env and "LC_ALL" not in env:
        env["LANG"] = "C.UTF-8"
    return env


def _cookie_args(workdir: Path, options: DownloadOptions, cookie_file: Path | None) -> list[str]:
    if options.cookies is None:
        if cookie_file is not None:
            raise ValueError("cookie_file given, but no cookies are configured")
        return []
    expected = cookie_copy_path(workdir)
    if cookie_file is None:
        raise PluginError(
            "youtube.cookies_invalid",
            "cookies are configured but were not installed for this job",
            hint="Run install_cookies (or prepare_download) before building the arguments.",
        )
    if cookie_file != expected:
        raise ValueError(f"cookie_file must be the job's copy {expected}, got {cookie_file}")
    if not cookie_file.is_file() or cookie_file.is_symlink():
        raise PluginError(
            "youtube.cookies_invalid",
            f"the job's cookie copy {cookie_file} is missing",
            hint="Run install_cookies (or prepare_download) before building the arguments.",
        )
    return ["--cookies", str(cookie_file)]


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)
