# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""YouTubeSource.claims(): exact ids, canonical URLs, no raw user strings stored."""

import pytest

from boardtape.builtin._skeleton import NoConfig
from boardtape.builtin.source_youtube import YouTubeSource
from boardtape_sdk.testing import FakePluginContext

VID = "Synth_ID-01"
CHANNEL = "UC" + "a" * 21 + "Z"  # 24 characters
WATCH = f"https://www.youtube.com/watch?v={VID}"


def claim(url: str):
    return YouTubeSource(NoConfig(), FakePluginContext()).claims(url)


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={VID}",
        f"https://www.youtube.com/watch?v={VID}&t=5",
        f"https://www.youtube.com/watch?feature=share&v={VID}&list=PLsynthetic",
        f"http://youtube.com/watch?v={VID}",
        f"https://m.youtube.com/watch?v={VID}",
        f"https://music.youtube.com/watch?v={VID}&si=abc",
        f"https://youtu.be/{VID}",
        f"https://youtu.be/{VID}?si=abc&t=10",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://m.youtube.com/shorts/{VID}",
        f"https://www.youtube.com/live/{VID}?feature=share",
        f"https://music.youtube.com/live/{VID}",
        f"https://www.youtube.com/embed/{VID}",
        f"https://www.youtube-nocookie.com/embed/{VID}?start=3",
        f"https://youtube-nocookie.com/embed/{VID}",
        f"https://www.youtube.com/v/{VID}",
        f"HTTPS://WWW.YOUTUBE.COM/watch?v={VID}",
        f"https://YouTu.Be/{VID}",
        f"https://www.youtube.com/watch/?v={VID}",
    ],
)
def test_items_are_canonical(url: str):
    ref = claim(url)
    assert ref is not None, url
    assert (ref.source, ref.kind, ref.id) == ("youtube", "item", VID)
    assert ref.url == WATCH


@pytest.mark.parametrize(
    "url",
    [
        f"https://youtu.be/{VID}X",  # 12 characters: never truncate to 11
        f"https://youtu.be/{VID[:-1]}",  # 10 characters
        f"https://www.youtube.com/watch?v={VID}abcde",  # 16 characters
        f"https://www.youtube.com/shorts/{VID}X",
        f"https://www.youtube.com/embed/{VID}/extra",
        f"https://www.youtube.com/watch?v={VID}%21",
        "https://www.youtube.com/watch?v=Synth.ID-01",
        "https://www.youtube.com/watch?x=1",
        f"https://example.invalid/watch?v={VID}",
        f"https://youtube.com.example.invalid/watch?v={VID}",
        f"https://notyoutube.com/watch?v={VID}",
        f"ftp://www.youtube.com/watch?v={VID}",
        f"javascript://www.youtube.com/watch?v={VID}",
        f"www.youtube.com/watch?v={VID}",
        "https://www.youtube.com/",
        "https://www.youtube.com/feed/subscriptions",
        "https://youtu.be/",
        "https://[::1/watch",
    ],
)
def test_not_claimed(url: str):
    assert claim(url) is None, url


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={VID}\n--exec=touch /tmp/x",
        f"https://www.youtube.com/watch?v={VID} --exec=x",
        f" https://www.youtube.com/watch?v={VID}",
        f"https://www.youtube.com/watch?v={VID}\t",
        f"https://www.youtube.com/watch?v={VID}\x00",
        f"https://www.youtube.com/watch?v={VID}\u200b",  # zero-width space
        f"https://www.youtube.com/watch?v={VID}\r\n",
        f"https://youtu.be/{VID}%0A--exec=x",
        "https://www.youtube.com/@synthetic%0Ahandle",
    ],
)
def test_whitespace_and_control_characters_are_refused(url: str):
    assert claim(url) is None, repr(url)


@pytest.mark.parametrize(
    ("url", "list_id"),
    [
        ("https://www.youtube.com/playlist?list=PLsynthetic_-01", "PLsynthetic_-01"),
        ("https://music.youtube.com/playlist?list=OLAK5uy_synthetic", "OLAK5uy_synthetic"),
        ("https://m.youtube.com/playlist?feature=x&list=UUsynthetic", "UUsynthetic"),
        ("https://www.youtube.com/embed/videoseries?list=PLsynthetic", "PLsynthetic"),
    ],
)
def test_playlists_are_canonical(url: str, list_id: str):
    ref = claim(url)
    assert ref is not None
    assert (ref.kind, ref.id) == ("playlist", list_id)
    assert ref.url == f"https://www.youtube.com/playlist?list={list_id}"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/playlist?list=PL<script>",
        "https://www.youtube.com/playlist?list=",
        "https://www.youtube.com/playlist",
    ],
)
def test_bad_playlists_not_claimed(url: str):
    assert claim(url) is None


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/channel/{CHANNEL}",
        f"https://www.youtube.com/channel/{CHANNEL}/videos",
        f"https://m.youtube.com/channel/{CHANNEL}",
        f"https://music.youtube.com/channel/{CHANNEL}",
        f"https://WWW.YouTube.com/channel/{CHANNEL}/",
    ],
)
def test_channel_ids_are_bare(url: str):
    ref = claim(url)
    assert ref is not None
    assert (ref.kind, ref.id) == ("channel", CHANNEL)  # no "channel/" prefix
    assert len(ref.id) == 24
    assert ref.url == f"https://www.youtube.com/channel/{CHANNEL}"


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/channel/{CHANNEL}X",  # 25 characters: not truncated
        f"https://www.youtube.com/channel/{CHANNEL[:-1]}",
        "https://www.youtube.com/channel/XX" + "a" * 22,
    ],
)
def test_bad_channel_ids_not_claimed(url: str):
    assert claim(url) is None


@pytest.mark.parametrize(
    ("url", "handle"),
    [
        ("https://www.youtube.com/@synthetic.channel", "@synthetic.channel"),
        ("https://www.youtube.com/@synthetic.channel/streams", "@synthetic.channel"),
        ("https://m.youtube.com/@Synthetic_Channel-1", "@synthetic_channel-1"),
        ("https://music.youtube.com/@synthetic", "@synthetic"),
        ("https://youtube.com/@Zo%C3%AB", "@zoë"),
    ],
)
def test_handles_are_distinguishable_channels(url: str, handle: str):
    ref = claim(url)
    assert ref is not None
    assert (ref.kind, ref.id) == ("channel", handle)
    assert ref.id.startswith("@")
    assert ref.url is not None and ref.url.startswith("https://www.youtube.com/@")


@pytest.mark.parametrize(
    ("url", "channel_id"),
    [
        ("https://www.youtube.com/c/SyntheticChannel", "c/syntheticchannel"),
        ("https://www.youtube.com/c/SyntheticChannel/videos", "c/syntheticchannel"),
        ("https://www.youtube.com/user/syntheticuser", "user/syntheticuser"),
        ("https://www.youtube.com/user/SyntheticUser", "user/syntheticuser"),
    ],
)
def test_legacy_channel_urls(url: str, channel_id: str):
    ref = claim(url)
    assert ref is not None
    assert (ref.kind, ref.id) == ("channel", channel_id)
    assert ref.url == f"https://www.youtube.com/{channel_id}"


def test_users_string_is_never_stored():
    url = f"https://m.youtube.com/watch?v={VID}&utm_source=tracker&t=1"
    ref = claim(url)
    assert ref is not None and ref.url == WATCH and "tracker" not in WATCH


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/@Synthetic",
        "https://www.youtube.com/@synthetic",
        "https://www.youtube.com/@SYNTHETIC/videos",
        "https://m.youtube.com/@sYnThEtIc",
    ],
)
def test_handles_are_case_insensitive(url: str):
    ref = claim(url)
    assert ref is not None
    assert (ref.kind, ref.id, ref.url) == (
        "channel",
        "@synthetic",
        "https://www.youtube.com/@synthetic",
    )


def test_legacy_names_are_case_insensitive():
    a = claim("https://www.youtube.com/c/SyntheticChannel")
    b = claim("https://www.youtube.com/c/syntheticCHANNEL")
    assert a is not None and b is not None and a.id == b.id == "c/syntheticchannel"


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com/@Zo%C3%AB",  # NFC: o + U+00EB
        "https://youtube.com/@Zoe%CC%88",  # NFD: e + combining diaeresis
        "https://youtube.com/@ZOE%CC%88",
    ],
)
def test_nfd_handles_are_normalised(url: str):
    ref = claim(url)
    assert ref is not None
    assert ref.id == "@zo\u00eb"
    assert ref.url == "https://www.youtube.com/@zo%C3%AB"


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com/@Zoe%CC%88%E2%80%8B",  # NFD plus a zero-width space
        "https://youtube.com/@Zoe%CC%88%0A",
        "https://youtube.com/@%CC%88",  # a lone combining mark
    ],
)
def test_normalisation_keeps_the_unsafe_character_checks(url: str):
    assert claim(url) is None


# ---- gaps found by mutation testing ---------------------------------------------

RLO, ZWSP, LRI, ZWJ = chr(0x202E), chr(0x200B), chr(0x2066), chr(0x200D)


@pytest.mark.parametrize("char", [RLO, ZWSP, LRI, ZWJ, chr(0xFEFF), chr(0x00AD)])
def test_format_characters_are_unsafe_even_where_nothing_else_checks(char: str):
    """Cf characters (bidi controls, zero-width) count as unsafe, not only Cc."""
    from boardtape.builtin.source_youtube import has_unsafe_chars

    assert has_unsafe_chars(f"x{char}y")
    assert claim(f"{WATCH}&utm={char}") is None  # an ignored query parameter


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/@synthetic/streams%0A",
        f"https://www.youtube.com/channel/{CHANNEL}/videos%E2%80%8B",
        "https://www.youtube.com/c/SyntheticChannel/videos%E2%80%AE",
        "https://www.youtube.com/user/syntheticuser/x%00y",
    ],
)
def test_percent_encoded_unsafe_characters_in_any_segment_are_refused(url: str):
    """Tab segments are not otherwise validated: the decoded-segment check must catch these."""
    assert claim(url) is None


@pytest.mark.parametrize(
    ("url", "claimed"),
    [
        (f"//www.youtube.com/watch?v={VID}", False),  # scheme-relative: no scheme
        (f"www.youtube.com/watch?v={VID}", False),
        (f"HtTpS://www.youtube.com/watch?v={VID}", True),  # schemes are case-insensitive
        (f"hTTp://youtu.be/{VID}", True),
    ],
)
def test_scheme_must_be_http_or_https_in_any_case(url: str, claimed: bool):
    assert (claim(url) is not None) is claimed


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch/extra?v={VID}",
        f"https://www.youtube.com/watch/{VID}?v={VID}",
    ],
)
def test_watch_with_extra_path_segments_is_refused(url: str):
    assert claim(url) is None


# ---- channel names need a letter or digit (L9) ----------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/c/..",
        "https://www.youtube.com/c/../videos",
        "https://www.youtube.com/c/.",
        "https://www.youtube.com/c/%2E%2E",
        "https://www.youtube.com/user/..",
        "https://www.youtube.com/user/._-",
        "https://www.youtube.com/user/___",
        "https://www.youtube.com/@-",
        "https://www.youtube.com/@.",
        "https://www.youtube.com/@..",
        "https://www.youtube.com/@_",
        "https://www.youtube.com/@-._/videos",
        "https://www.youtube.com/@",
        "https://www.youtube.com/c/",
    ],
)
def test_channel_names_without_a_letter_or_digit_are_refused(url: str):
    assert claim(url) is None, url


@pytest.mark.parametrize(
    ("url", "channel_id"),
    [
        ("https://www.youtube.com/@a", "@a"),
        ("https://www.youtube.com/@-1-", "@-1-"),
        ("https://www.youtube.com/@..x..", "@..x.."),
        ("https://www.youtube.com/c/._a", "c/._a"),
        ("https://www.youtube.com/user/_7", "user/_7"),
        ("https://www.youtube.com/@%C3%A9.", "@é."),
    ],
)
def test_channel_names_with_one_letter_or_digit_are_claimed(url: str, channel_id: str):
    ref = claim(url)
    assert ref is not None and ref.id == channel_id
    assert ref.url is not None and claim(ref.url) == ref


@pytest.mark.parametrize("ch", [chr(0x202E), chr(0x2066), chr(0x200B), chr(0x200E), chr(0x061C)])
def test_bidi_and_zero_width_characters_are_refused_in_any_part(ch: str):
    from urllib.parse import quote

    from boardtape.builtin.source_youtube import has_unsafe_chars

    assert has_unsafe_chars(ch)
    encoded = quote(ch)
    for url in (
        f"https://www.youtube.com/@synthetic{ch}",
        f"https://www.youtube.com/@synthetic{encoded}",
        f"https://www.youtube.com/c/Synthetic{encoded}",
        f"https://www.youtube.com/channel/{CHANNEL}/videos{encoded}",
        f"https://youtu.be/{VID}{encoded}",
        f"{WATCH}{ch}",
    ):
        assert claim(url) is None, repr(url)


@pytest.mark.parametrize("encoded", ["%0A", "%0D", "%09", "%00", "%7F", "%C2%85", "%E2%80%A8"])
def test_percent_encoded_controls_and_separators_are_refused(encoded: str):
    for url in (
        f"https://www.youtube.com/@synthetic{encoded}",
        f"https://www.youtube.com/@synthetic/streams{encoded}",
        f"https://www.youtube.com/user/synthetic{encoded}x",
        f"https://youtu.be/{VID}{encoded}",
        f"https://www.youtube.com/shorts/{VID}{encoded}",
    ):
        assert claim(url) is None, url
