# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An operator's cookies and proxy: what is accepted, and what must never be logged.

**Cookies** (SRC-3) are the text of a ``cookies.txt`` in the Netscape format,
as a browser extension exports it: one cookie a line, seven fields with a tab
between them. ``check_cookies`` accepts only text that yt-dlp would take
whole. yt-dlp skips a line it cannot read, and prints that line, value
included, so a damaged file would both leak and run with some of its cookies.

**The proxy** (SRC-5) is an ``http``, ``https`` or ``socks5`` URL without
credentials, so that it can be shown; its user name and password are settings
of their own, and the password a secret.

No message here holds a cookie, a line of the file or a password: an error
about the file names the line's number.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from urllib.parse import quote, urlsplit

from pydantic import SecretStr

__all__ = [
    "COOKIE_NOTICE",
    "check_cookies",
    "check_proxy",
    "cookie_values",
    "proxy_secrets",
    "proxy_url",
]

#: The notice an operator acknowledges before cookies can be saved (CFG-9). The
#: product owner accepted this wording on 2026-12-16: change it only with the PRD.
COOKIE_NOTICE = (
    "Archive recordings you have permission to save. Check the source platform's terms "
    "before downloading. Cookies grant access as your account and must not be used to bypass "
    "paywalls, geographic limits, account-tier restrictions, login gates, or other platform "
    "access controls. Use them only when necessary for recordings you are otherwise authorized "
    "to archive."
)

_HTTPONLY = "#HttpOnly_"
_FIELDS = 7
_EXPIRES = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: Shorter values ("1", "en") are no credential, and would blank out ordinary text.
_MIN_SECRET = 4


def _cookies(text: str) -> Iterator[tuple[int, list[str]]]:
    """Each cookie line's number and fields, read as yt-dlp reads them."""
    # yt-dlp reads the file with universal newlines, so not str.splitlines(),
    # which also splits at characters a value may hold.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for number, line in enumerate(lines, 1):
        line = line.removeprefix(_HTTPONLY)
        if line.strip() and not line.startswith("#"):
            yield number, line.split("\t")


def check_cookies(text: str) -> None:
    """ValueError, without any of ``text``, unless yt-dlp can use every cookie in it."""
    if not text.strip():
        raise ValueError("the cookies are empty")
    if text.lstrip()[0] in "[{":
        raise ValueError("this is JSON; export the cookies in the Netscape cookies.txt format")
    youtube = False
    for number, fields in _cookies(text):
        if len(fields) != _FIELDS:
            raise ValueError(
                f"line {number} is not a cookie in the Netscape cookies.txt format, which has "
                f"{_FIELDS} fields with a tab between them"
            )
        domain, _subdomains, _path, _secure, expires, _name, _value = fields
        if expires and not _EXPIRES.fullmatch(expires):
            raise ValueError(f"line {number} has an expiry that is not a number")
        if any(unicodedata.category(ch) == "Cc" for field in fields for ch in field):
            raise ValueError(f"line {number} has a control character in it")
        host = domain.lower().lstrip(".")
        youtube = youtube or host == "youtube.com" or host.endswith(".youtube.com")
    if not youtube:
        raise ValueError("there is no cookie for youtube.com in it")


def cookie_values(cookies: SecretStr | None) -> frozenset[str]:
    """The values in ``cookies`` that must never be logged."""
    if cookies is None:
        return frozenset()
    return frozenset(
        value
        for _number, fields in _cookies(cookies.get_secret_value())
        if len(value := fields[-1].strip()) >= _MIN_SECRET
    )


_PROXY_SCHEMES = ("http", "https", "socks5")


def check_proxy(value: str) -> str:
    """``value`` without a trailing slash, or ValueError unless it is a proxy's address."""
    value = value.strip()
    problem = ValueError(
        "must be the address of an http, https or socks5 proxy, such as http://proxy.lan:3128"
    )
    if any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in value):
        raise problem
    try:
        parts = urlsplit(value)
        _ = parts.port  # ValueError unless a number from 0 to 65535
    except ValueError:  # also an unclosed IPv6 bracket
        raise problem from None
    if "@" in value:
        raise ValueError("must not hold a user name or password: they have settings of their own")
    if parts.scheme not in _PROXY_SCHEMES or not parts.hostname or "\\" in value:
        raise problem
    if parts.path not in ("", "/") or "?" in value or "#" in value:
        raise ValueError("must end after the host and port")
    return f"{parts.scheme}://{parts.netloc}"


def proxy_url(
    proxy: str | None, username: str | None, password: SecretStr | None
) -> SecretStr | None:
    """The proxy's whole URL, credentials included; None without a proxy."""
    if not proxy:
        return None
    secret = password.get_secret_value() if password is not None else ""
    if not username and not secret:
        return SecretStr(proxy)
    scheme, _, host = proxy.partition("://")
    credentials = quote(username or "", safe="") + (f":{quote(secret, safe='')}" if secret else "")
    return SecretStr(f"{scheme}://{credentials}@{host}")


def proxy_secrets(password: SecretStr | None) -> frozenset[str]:
    """The proxy's password as it may turn up in yt-dlp's output: as typed, and in a URL."""
    if password is None or not (secret := password.get_secret_value()):
        return frozenset()
    return frozenset({secret, quote(secret, safe=""), quote(secret)})
