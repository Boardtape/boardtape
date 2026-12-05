# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every yt-dlp option and YouTube extractor argument has been reviewed for extra_args.

A yt-dlp upgrade that adds an option or a ``youtube:`` extractor argument fails
here until someone decides whether it belongs in ``DENIED_OPTIONS`` /
``DENIED_EXTRACTOR_ARGS`` or in the reviewed lists below.
"""

import re
from pathlib import Path

import pytest

from boardtape.builtin.source_youtube.argv import (
    ALLOWED_EXTRACTOR_ARG_KEYS,
    DENIED_EXTRACTOR_ARGS,
    DENIED_OPTIONS,
    check_extra_args,
)


def _names(table: str) -> frozenset[str]:
    return frozenset(table.split())


#: Options reviewed and allowed (first long name of each). None of them runs a
#: program, touches files outside the workdir, contacts a host other than
#: YouTube's, prints free text to stdout or logs secrets.
REVIEWED_ALLOWED_OPTIONS = _names(
    """
    --no-update --ignore-errors --no-abort-on-error --abort-on-error --default-search
    --ignore-config --no-config-locations --no-plugin-dirs --no-js-runtimes
    --no-remote-components --flat-playlist --no-flat-playlist --live-from-start
    --no-live-from-start --wait-for-video --no-wait-for-video --mark-watched
    --no-mark-watched --no-colors --color
    --socket-timeout --source-address --impersonate --force-ipv4 --force-ipv6
    --xff --geo-bypass --no-geo-bypass --geo-bypass-country --geo-bypass-ip-block
    --playlist-start --playlist-end --playlist-items --match-title --reject-title
    --min-filesize --max-filesize --date --datebefore --dateafter --min-views --max-views
    --match-filters --break-match-filters --no-break-match-filters
    --no-playlist --yes-playlist --age-limit --no-download-archive --max-downloads
    --break-on-existing --no-break-on-existing --break-on-reject --break-per-input
    --no-break-per-input --skip-playlist-after-errors
    --concurrent-fragments --limit-rate --throttled-rate --retries --file-access-retries
    --fragment-retries --retry-sleep --skip-unavailable-fragments
    --abort-on-unavailable-fragments --keep-fragments --no-keep-fragments --buffer-size
    --resize-buffer --no-resize-buffer --http-chunk-size --test --playlist-reverse
    --no-playlist-reverse --playlist-random --lazy-playlist --no-lazy-playlist
    --hls-prefer-native --hls-prefer-ffmpeg --hls-use-mpegts --no-hls-use-mpegts
    --download-sections
    --no-batch-file --id --output-na-placeholder --autonumber-size --autonumber-start
    --restrict-filenames --no-restrict-filenames --windows-filenames
    --no-windows-filenames --trim-filenames --no-overwrites --force-overwrites
    --no-force-overwrites --continue --no-continue --part --no-part --mtime --no-mtime
    --write-description --no-write-description --write-info-json --no-write-info-json
    --write-playlist-metafiles --no-write-playlist-metafiles --clean-info-json
    --no-clean-info-json --write-comments --no-write-comments --no-cookies-from-browser
    --no-cache-dir
    --write-thumbnail --no-write-thumbnail --write-all-thumbnails
    --write-link --write-url-link --write-webloc-link --write-desktop-link
    --quiet --no-quiet --no-warnings --simulate --no-simulate --ignore-no-formats-error
    --no-ignore-no-formats-error --skip-download --force-write-archive --newline
    --no-progress --progress --console-title --progress-delta
    --user-agent --referer --add-headers --sleep-requests --sleep-interval
    --max-sleep-interval --sleep-subtitles
    --format --format-sort --format-sort-reset --format-sort-force
    --no-format-sort-force --video-multistreams --no-video-multistreams
    --audio-multistreams --no-audio-multistreams --all-formats --prefer-free-formats
    --no-prefer-free-formats --check-formats --check-all-formats --no-check-formats
    --list-formats-as-table --list-formats-old --merge-output-format
    --allow-unplayable-formats --no-allow-unplayable-formats
    --write-subs --no-write-subs --write-auto-subs --no-write-auto-subs --all-subs
    --sub-format --sub-langs
    --username --password --twofactor --video-password --ap-mso --ap-username
    --ap-password --client-certificate-password
    --extract-audio --audio-format --audio-quality --remux-video --recode-video
    --keep-video --no-keep-video --post-overwrites --no-post-overwrites --embed-subs
    --no-embed-subs --embed-thumbnail --no-embed-thumbnail --embed-metadata
    --no-embed-metadata --embed-chapters --no-embed-chapters
    --no-embed-info-json --xattrs --concat-playlist --fixup --no-exec
    --no-exec-before-download --convert-subs --convert-thumbnails --split-chapters
    --no-split-chapters --remove-chapters --no-remove-chapters --force-keyframes-at-cuts
    --no-force-keyframes-at-cuts
    --no-sponsorblock
    --extractor-retries --allow-dynamic-mpd --ignore-dynamic-mpd --hls-split-discontinuity
    --no-hls-split-discontinuity --extractor-args
    """
) | _names(
    # deprecated switches: yt-dlp only records them and warns (no-ops)
    """
    --xattr-set-filesize --dump-user-agent --youtube-include-dash-manifest
    --no-youtube-skip-dash-manifest --youtube-skip-dash-manifest
    --no-youtube-include-dash-manifest --youtube-include-hls-manifest
    --no-youtube-skip-hls-manifest --youtube-skip-hls-manifest
    --no-youtube-include-hls-manifest --youtube-print-sig-code --sponskrub --no-sponskrub
    --sponskrub-cut --no-sponskrub-cut --sponskrub-force --no-sponskrub-force
    --prefer-avconv --no-prefer-ffmpeg --prefer-ffmpeg --no-prefer-avconv -C --call-home
    --no-call-home --include-ads --no-include-ads --write-annotations
    --no-write-annotations
    """
)


def _name(option) -> str:
    return (option._long_opts or option._short_opts)[0]


#: ``youtube``/``youtubetab`` extractor arguments read by yt-dlp's YouTube code
#: and by the installed yt-dlp plugins (``ie_key='youtube'``).
#: Reviewed (yt-dlp 2026.11.23): ``innertube_host`` is the only one that names a
#: host; ``pot_trace`` and ``jsc_trace`` log PO tokens and challenge data. All
#: three are in DENIED_EXTRACTOR_ARGS. ``player_js_version`` is checked by yt-dlp
#: against ``[0-9]{5,}@[0-9a-f]{8,}`` and ``player_js_variant`` against a fixed
#: map, so neither leaves youtube.com. ``po_token``, ``visitor_data``,
#: ``data_sync_id``, ``innertube_key`` and ``player_params`` are values the config
#: editor supplies; none of them sends traffic elsewhere or logs a secret it
#: didn't get from the config (a malformed ``po_token`` is echoed in a warning).
REVIEWED_YOUTUBE_EXTRACTOR_ARGS = frozenset(
    {
        "approximate_date",
        "bind_to_visitor_id",  # youtubepot-webpo, refused by key anyway
        "comment_sort",
        "data_sync_id",
        "fetch_pot",
        "getpot_bgutil_baseurl",  # bgutil's deprecated sidecar URL: denied
        "formats",
        "include_duplicate_formats",
        "innertube_host",
        "innertube_key",
        "jsc_trace",
        "lang",
        "max_comments",
        "player_client",
        "player_js_variant",
        "player_js_version",
        "player_params",
        "player_skip",
        "po_token",
        "pot_trace",
        "raise_incomplete_data",
        "skip",
        "use_ad_playback_context",
        "visitor_data",
        "webpage_client",
        "webpage_skip",
    }
)


@pytest.fixture(scope="module")
def ytdlp_options():
    from yt_dlp.options import create_parser

    return list(create_parser()._get_all_options())


def test_every_ytdlp_option_is_reviewed(ytdlp_options):
    unreviewed = sorted(
        _name(option)
        for option in ytdlp_options
        if not (set(option._long_opts) | set(option._short_opts)) & DENIED_OPTIONS
        and _name(option) not in REVIEWED_ALLOWED_OPTIONS
    )
    assert not unreviewed, f"review these yt-dlp options for extra_args: {unreviewed}"


def test_reviewed_options_exist_and_are_not_denied(ytdlp_options):
    names = {_name(option) for option in ytdlp_options}
    assert names >= REVIEWED_ALLOWED_OPTIONS
    assert not REVIEWED_ALLOWED_OPTIONS & DENIED_OPTIONS


def test_allowed_extractor_arg_keys_are_the_youtube_extractors():
    from yt_dlp.extractor.youtube import YoutubeIE, YoutubeTabIE

    assert {YoutubeIE.ie_key().lower(), YoutubeTabIE.ie_key().lower()} == set(
        ALLOWED_EXTRACTOR_ARG_KEYS
    )


def test_every_youtube_extractor_arg_is_reviewed():
    import yt_dlp.extractor.youtube as youtube
    import yt_dlp_plugins

    # The extractor's own reads: _configuration_arg('name', ...).
    positional = re.compile(r"(?:_configuration_arg|get_single_config_arg)\(\s*'([A-Za-z_]+)'")
    # Anyone's reads of the youtube key: _configuration_arg(ie_key='youtube', key='name').
    keyword = re.compile(
        r"_configuration_arg\(\s*ie_key=['\"]youtube['\"],\s*key=['\"]([A-Za-z_]+)['\"]"
    )
    extractor = list(Path(youtube.__file__).parent.rglob("*.py"))
    plugins = [p for root in yt_dlp_plugins.__path__ for p in Path(root).rglob("*.py")]
    found = {
        name for path in extractor for name in positional.findall(path.read_text(encoding="utf-8"))
    } | {
        name
        for path in extractor + plugins
        for name in keyword.findall(path.read_text(encoding="utf-8"))
    }
    assert "getpot_bgutil_baseurl" in found, "the plugin scan found nothing: update it"
    assert found, "the source scan found nothing: update the pattern"
    unreviewed = sorted(found - REVIEWED_YOUTUBE_EXTRACTOR_ARGS)
    assert not unreviewed, f"review these youtube extractor args: {unreviewed}"
    assert {name for _key, name in DENIED_EXTRACTOR_ARGS} <= found


@pytest.mark.parametrize("name", sorted(REVIEWED_YOUTUBE_EXTRACTOR_ARGS))
def test_reviewed_youtube_args_are_allowed_unless_denied(name: str):
    args = ("--extractor-args", f"youtube:{name}=x")
    if ("youtube", name) in DENIED_EXTRACTOR_ARGS:
        with pytest.raises(ValueError, match="is not allowed in extra_args"):
            check_extra_args(args)
    else:
        check_extra_args(args)


def test_removing_any_denied_entry_fails_the_review(ytdlp_options):
    """Each DENIED_OPTIONS entry is pinned: drop it and its option becomes unreviewed."""
    by_name = {
        name: option
        for option in ytdlp_options
        for name in (*option._long_opts, *option._short_opts)
    }
    for entry in sorted(DENIED_OPTIONS):
        option = by_name[entry]
        names = set(option._long_opts) | set(option._short_opts)
        assert names & DENIED_OPTIONS == {entry}, f"{entry}: list one name per option"
        assert _name(option) not in REVIEWED_ALLOWED_OPTIONS, entry


def test_the_trace_args_are_denied():
    """pot_trace/jsc_trace write PO tokens and challenge data into the job log."""
    assert {("youtube", "pot_trace"), ("youtube", "jsc_trace")} <= DENIED_EXTRACTOR_ARGS
