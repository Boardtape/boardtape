# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""extra_args must not reach yt-dlp options that run commands or touch other files."""

from pathlib import Path

import pytest

from boardtape.builtin.source_youtube.argv import (
    DENIED_OPTIONS,
    DownloadOptions,
    StdoutMarkers,
    check_extra_args,
    download_argv,
)

MARKERS = StdoutMarkers.new()

URL = "https://www.youtube.com/watch?v=SyntheticA1"
WORK = Path("/work/job-1")


def test_allowed_extra_args_go_before_the_url():
    argv = download_argv(
        URL,
        WORK,
        DownloadOptions(extra_args=("--geo-bypass", "--retries", "3", "-N", "4")),
        markers=MARKERS,
    )
    assert argv[-7:] == ["--geo-bypass", "--retries", "3", "-N", "4", "--", URL]


def test_list_is_accepted_and_stored_as_tuple():
    options = DownloadOptions(extra_args=["--retries", "3"])  # type: ignore[arg-type]
    assert options.extra_args == ("--retries", "3")


@pytest.mark.parametrize("value", ["--retries 3", b"--retries"])
def test_a_plain_string_is_rejected(value):
    with pytest.raises(TypeError, match="not a single string"):
        DownloadOptions(extra_args=value)  # type: ignore[arg-type]


def test_non_string_items_are_rejected():
    with pytest.raises(TypeError, match="items must be strings"):
        DownloadOptions(extra_args=("--retries", 3))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "args",
    [
        ("--exec", "touch /tmp/pwned"),
        ("--exec=touch /tmp/pwned",),
        ("--exec-before-download", "id"),
        ("--exec-b=id",),  # optparse abbreviation of --exec-before-download
        ("--netrc-cmd", "id"),
        ("--use-postprocessor", "Evil"),
        ("--config-locations", "/etc/evil.conf"),
        ("--config-loc=/etc/evil.conf",),
        ("--batch-file", "/etc/passwd"),
        ("-a", "/etc/passwd"),
        ("--load-info-json", "/x.json"),
        ("--plugin-dirs", "/tmp/plugins"),
        ("-o", "/etc/cron.d/x"),
        ("-o/etc/cron.d/x",),
        ("-xo", "/etc/cron.d/x"),  # short options cluster
        ("-P", "/srv"),
        ("--output", "/x"),
        ("--output=/x",),
        ("--paths=home:/",),
        ("--cookies", "/other"),
        ("--no-cookies",),  # would silently drop the configured cookies
        ("--cookies-from-browser", "firefox"),
        ("--cookies-from=firefox",),
        ("--ppa", "ffmpeg:-y /x"),
        ("--postprocessor-args", "x"),
        ("--external-downloader", "/bin/sh"),
        ("--downloader-args", "aria2c:--on-download-complete=x"),
        ("--external-downloader-args", "x"),
        ("--ffmpeg-location", "/tmp/ffmpeg"),
        ("--alias", "x", "--exec id"),
        ("-t", "mp3"),
        ("-U",),
        ("--update-to", "nightly"),
        ("--print-to-file", "%(id)s", "/x"),
        ("--netrc",),
        ("-n",),
        ("--enable-file-urls",),
        ("--client-certificate", "/x"),
        ("--cache-dir", "/x"),
        ("--rm-cache-dir",),
        ("--download-archive", "/x"),
        # added after review: code, proxies, TLS, page dumps
        ("--js-runtimes", "deno:/tmp/evil-runtime"),
        ("--remote-components", "ejs:github"),
        ("--proxy", "socks5://127.0.0.1:1080"),
        ("--proxy=http://x",),
        ("--geo-verification-proxy", "http://x"),
        ("--cn-verification-proxy", "http://x"),
        ("--no-check-certificates",),
        ("--no-check-cert",),  # abbreviation
        ("--legacy-server-connect",),
        ("--prefer-insecure",),
        ("--prefer-unsecure",),
        ("--write-pages",),
        ("--load-pages",),
        ("--sponsorblock-api", "http://169.254.169.254"),
        ("--version",),
        ("-vxo", "/x"),
        # --extractor-args: only youtube/youtubetab (reviewer findings first)
        ("--extractor-args", "youtubepot-bgutilscript:server_home=/library/evil"),
        ("--extractor-args", "youtubepot-bgutilhttp:base_url=http://169.254.169.254/"),
        ("--extractor-args=youtubepot-bgutilscript:server_home=/library/evil",),
        ("--extractor-a", "youtubepot-bgutilhttp:base_url=http://169.254.169.254/"),
        ("--extractor-args=YouTubePot-BgUtilScript:script_path=/x/build/generate_once.js",),
        ("--extractor-args", "youtube:player_client=web", "--extractor-args", "generic:x=y"),
        (
            "--extractor-args",
            "youtubepot-bgutilhttp:base_url=http://x",
            "--extractor-args",
            "youtube:player_client=web",
        ),
        ("--extractor-args", "generic:impersonate=chrome"),
        ("--extractor-args", "youtube-ejs:x=y"),
        ("--extractor-args", "youtubejsc-x:y=z"),
        ("--extractor-args", "youtube:innertube_host=evil.example"),
        ("--extractor-args", "YOUTUBE:Innertube-Host=evil.example"),
        ("--extractor-args", "youtube:lang=en;innertube_host=evil.example"),
        # the bgutil plugin's own sidecar URL: only pot_base_url may set it
        ("--extractor-args", "youtube:getpot_bgutil_baseurl=http://169.254.169.254"),
        ("--extractor-args", "YOUTUBE:GETPOT-BGUTIL-BASEURL=http://x"),
        # ffmpeg as the downloader logs the media URL (with pot=)
        ("--download-sections", "*0-inf"),
        ("--hls-prefer-ffmpeg",),
        # trace logging writes PO tokens and JS challenge data into the job log
        ("--extractor-args", "youtube:pot_trace=true"),
        ("--extractor-args", "youtube:jsc_trace=true"),
        ("--extractor-args", "YouTube:POT-TRACE=TRUE"),
        ("--extractor-args=youtube:player_client=web;jsc_trace=true",),
        ("--extractor-args", "youtube:lang=en", "--extractor-args", "youtube:pot_trace=true"),
        # text on stdout, where it could mimic the job's markers (StdoutMarkers)
        ("--print", "after_move:[boardtape:file] /etc/passwd"),
        ("--print", "title"),
        ("--print=title",),
        ("-O", "title"),
        ("-Otitle",),
        ("--print-to-file", "%(title)s", "x.txt"),
        ("--progress-template", "download:[boardtape:progress] {}"),
        ("--progress-t=x",),
        ("--get-title",),
        ("-e",),
        ("--get-description",),
        ("-j",),
        ("-J",),
        ("--print-json",),
        ("-F",),
        ("--list-subs",),
        # secrets in the job log
        ("--print-traffic",),
        ("--dump-pages",),
        ("--dump-p",),
        # SponsorBlock: another host
        ("--sponsorblock-mark", "all"),
        ("--sponsorblock-remove", "sponsor"),
        ("--sponsorblock-chapter-title", "x"),
        ("--sponsorblock-m=all",),
        # internal fields: move files outside the workdir
        ("--parse-metadata", "post_process:/etc:(?P<__finaldir>.+)"),
        ("--replace-in-metadata", "filepath", ".+", "/etc/passwd"),
        ("--metadata-from-title", "%(artist)s"),
        # other extractors, unsafe compat behaviour
        ("--force-generic-extractor",),
        ("--ies", "generic"),
        ("--use-extractors", "all"),
        ("--compat-options", "allow-unsafe-ext"),
    ],
)
def test_dangerous_options_are_rejected(args: tuple[str, ...]):
    with pytest.raises(ValueError, match="is not allowed in extra_args"):
        DownloadOptions(extra_args=args)


@pytest.mark.parametrize(
    "args",
    [
        # positional tokens would become extra URLs for yt-dlp (SSRF)
        ("--geo-bypass", "http://169.254.169.254/latest/meta-data/"),
        ("https://example.invalid/other",),
        ("bestaudio[ext=m4a]",),
        ("3",),
        ("-",),
        # a bare "--" turns everything after it into URLs
        ("--",),
        ("--", "https://example.invalid/other"),
        ("--retries", "3", "--"),
    ],
)
def test_positional_arguments_are_rejected(args: tuple[str, ...]):
    with pytest.raises(ValueError, match="is not allowed in extra_args"):
        DownloadOptions(extra_args=args)


@pytest.mark.parametrize(
    "args",
    [
        ("--retries",),  # would swallow the builder's own "--"
        ("-f",),
        ("--exe", "id"),  # ambiguous: --exec or --exec-before-download
        ("--no-such-option",),
        ("--geo-bypass=yes",),  # a flag takes no value
    ],
)
def test_malformed_options_are_rejected(args: tuple[str, ...]):
    with pytest.raises(ValueError, match="rejected by yt-dlp"):
        DownloadOptions(extra_args=args)


@pytest.mark.parametrize(
    "args",
    [
        ("--no-exec",),
        ("--retries", "3"),
        ("--retries=3",),
        ("--geo-bypass",),
        ("-f", "bestaudio"),
        ("-fbestaudio",),  # -f takes a value: "bestaudio" is not a cluster of flags
        ("-r50K",),
        ("-4",),
        ("-q",),
        ("--extractor-args", "youtube:player_client=web"),
        ("--extractor-args=YouTube:player_client=web,mweb;lang=en",),
        ("--extractor-args", "youtubetab:skip=webpage", "--extractor-args", "youtube:lang=en"),
        ("--no-sponsorblock",),
        ("--no-progress",),
        ("--output-na-placeholder", "--"),  # "--" as an option's value is fine
        ("--no-cookies-from-browser",),
    ],
)
def test_harmless_options_pass(args: tuple[str, ...]):
    check_extra_args(args)
    assert DownloadOptions(extra_args=args).extra_args == args


def test_denied_alias_never_runs_during_the_check():
    """--alias would define new options while parsing; it is refused first."""
    with pytest.raises(ValueError, match="--alias is not allowed"):
        check_extra_args(("--alias", "get-it", "--exec id", "--get-it"))


# ---- re-check the deny list against the installed yt-dlp -----------------------


@pytest.fixture(scope="module")
def ytdlp_options():
    from yt_dlp.options import create_parser

    return list(create_parser()._get_all_options())


def test_denied_names_exist_in_ytdlp(ytdlp_options):
    names = {name for option in ytdlp_options for name in option._long_opts}
    assert names >= DENIED_OPTIONS


def test_every_spelling_of_a_denied_option_is_denied(ytdlp_options):
    for option in ytdlp_options:
        names = set(option._long_opts) | set(option._short_opts)
        if not names & DENIED_OPTIONS:
            continue
        value = ("x",) * (option.nargs or 0) if option.takes_value() else ()
        for name in names:
            with pytest.raises(ValueError, match="is not allowed in extra_args"):
                check_extra_args((name, *value))


def test_known_dangerous_dests_are_covered(ytdlp_options):
    """Every option that sets one of these yt-dlp params is denied, whatever its name."""
    dangerous = {
        "exec_cmd",
        "exec_before_dl_cmd",
        "netrc_cmd",
        "add_postprocessors",
        "plugin_dirs",
        "postprocessor_args",
        "external_downloader",
        "external_downloader_args",
        "ffmpeg_location",
        "js_runtimes",
        "remote_components",
        "config_locations",
        "batchfile",
        "load_info_filename",
        "load_pages",
        "write_pages",
        "usenetrc",
        "netrc_location",
        "client_certificate",
        "client_certificate_key",
        "enable_file_urls",
        "cookiefile",
        "cookiesfrombrowser",
        "outtmpl",
        "paths",
        "print_to_file",
        "cachedir",
        "rm_cachedir",
        "download_archive",
        "proxy",
        "geo_verification_proxy",
        "no_check_certificate",
        "legacy_server_connect",
        "prefer_insecure",
        "sponsorblock_api",
        "sponsorblock_mark",
        "sponsorblock_remove",
        "sponsorblock_chapter_title",
        "update_self",
        "compat_opts",
        "parse_metadata",
        "metafromtitle",
        "force_generic_extractor",
        "allowed_extractors",
        "forceprint",
        "progress_template",
        "geturl",
        "gettitle",
        "getid",
        "getthumbnail",
        "getdescription",
        "getduration",
        "getfilename",
        "getformat",
        "dumpjson",
        "dump_single_json",
        "print_json",
        "debug_printtraffic",
        "dump_intermediate_pages",
        "embed_infojson",
    }
    # Options that only reset a param to its safe default stay allowed.
    resets = {
        "--no-exec",
        "--no-exec-before-download",
        "--no-plugin-dirs",
        "--no-js-runtimes",
        "--no-remote-components",
        "--no-config-locations",
        "--no-batch-file",
        "--no-cookies-from-browser",
        "--no-cache-dir",
        "--no-download-archive",
        "--no-update",
        "--no-embed-info-json",
    }
    for option in ytdlp_options:
        if option.dest in dangerous and not set(option._long_opts) & resets:
            names = set(option._long_opts) | set(option._short_opts)
            assert names & DENIED_OPTIONS, sorted(names)


# ---- gaps found by mutation testing ---------------------------------------------


@pytest.mark.parametrize(
    "args", [("--user-agent", "x\0y"), ("--retries", "3\0"), ("--geo-bypass", "--retries\0")]
)
def test_nul_characters_are_rejected_before_parsing(args: tuple[str, ...]):
    with pytest.raises(ValueError, match="NUL"):
        DownloadOptions(extra_args=args)


def test_download_argv_revalidates_extra_args():
    """A DownloadOptions mutated after construction cannot smuggle a denied option."""
    options = DownloadOptions()
    object.__setattr__(options, "extra_args", ("--exec", "id"))
    with pytest.raises(ValueError, match="is not allowed in extra_args"):
        download_argv(URL, WORK, options, markers=MARKERS)
