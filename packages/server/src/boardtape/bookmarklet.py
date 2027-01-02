# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Make the 1001tracklists bookmarklet for one address (CFG-7, HA-12; ADR-0023 decision 22).

The bookmarklet is built by ``clients/bookmarklet/build.mjs``, which needs
Node; the server has none. So the package holds the built link with its
placeholder still in it (``build.mjs --template``, ``TEMPLATE``), and
``make_link`` puts the destination in as the build script does.

The origin and the path are untrusted text that ends up in a ``javascript:``
link, which runs on another site. Each is held to a short list of characters,
none of which can end a string, and the result replaces the quoted placeholder
as a JSON string literal, percent-encoded like the rest of the link.

``build.mjs`` accepts and refuses the same addresses: the tests of both read
``clients/bookmarklet/test/addresses.json``. The URL API that ``build.mjs``
uses normalises more than Python's ``urllib``, so ``normal_origin`` does it here.
It is the stricter one for a malformed internationalised name (``xn--``), which
the URL API lets through and no browser can open.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import idna

__all__ = [
    "TEMPLATE",
    "AddressRefused",
    "Bookmarklet",
    "TemplateMissing",
    "make_bookmarklet",
    "normal_origin",
    "normal_path",
]

#: The built link with its placeholder, put here by the package build (release.yml, the Dockerfile).
TEMPLATE = Path(__file__).with_name("bookmarklet.txt")

#: ``build.mjs``'s ``PLACEHOLDER``, the quotes included, encoded as the link is.
_PLACEHOLDER = quote('"__BOARDTAPE_BASE__"', safe="")

#: ``build.mjs``'s ``ORIGIN``: the scheme, the host as written and the port.
_ORIGIN = re.compile(
    r"(https?)://(\[[0-9a-f:.]+\]|[^\s/?#\\@:%\[\]\x00-\x1f\x7f\ufeff]+)(?::([0-9]{0,5}))?/?",
    re.IGNORECASE | re.ASCII,  # ASCII: or "\u017f" (long s) would match the s of https
)
#: ``build.mjs``'s ``HOST``, for a name.
_NAME = re.compile(r"(?:[a-z0-9-]+\.)*[a-z0-9-]+")
#: A last label that makes the URL API read the whole host as an IPv4 address.
_NUMERIC = re.compile(r"[0-9]+|0x[0-9a-f]*")
_PATH = re.compile(r"(?:/[A-Za-z0-9_-]+){1,2}")
_API = re.compile(r"/api(?:/.*)?")
_DEFAULT_PORTS = {"http": 80, "https": 443}


class AddressRefused(ValueError):
    """An address no bookmarklet is made for: ``field`` is ``origin`` or ``path``."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class TemplateMissing(RuntimeError):
    """This installation's package was built without the bookmarklet."""


@dataclass(frozen=True)
class Bookmarklet:
    #: The address it opens, which leads to the Add screen, without the fragment.
    opens: str
    #: The ``javascript:`` link itself.
    link: str


def normal_origin(text: str) -> str:
    """``text`` as the browser writes that origin, or ``AddressRefused``."""
    match = _ORIGIN.fullmatch(text)
    if match is None:
        raise AddressRefused(
            "origin",
            "Enter only http:// or https://, a host name and, if it has one, a port, such as "
            "http://192.168.1.20:8000: no user name, path, query or fragment.",
        )
    scheme, written, digits = match[1].lower(), match[2], match[3]
    port = int(digits) if digits else _DEFAULT_PORTS[scheme]
    if port > 65535:
        raise AddressRefused("origin", "The port must be 65535 or lower.")
    host = _ipv6(written) if written.startswith("[") else _name(written)
    return f"{scheme}://{host}" + ("" if port == _DEFAULT_PORTS[scheme] else f":{port}")


def _name(written: str) -> str:
    name = written.lower()
    if not name.isascii() or any(part.startswith("xn--") for part in name.split(".")):
        try:
            name = idna.encode(written, uts46=True, transitional=False).decode("ascii")
        except (idna.IDNAError, UnicodeError):
            raise AddressRefused("origin", "The host name is not a valid domain name.") from None
    if not _NAME.fullmatch(name):
        raise AddressRefused(
            "origin", "A host name has only letters, digits, hyphens and dots between its parts."
        )
    if _NUMERIC.fullmatch(name.rpartition(".")[2]):
        # The browser reads 192.168.1 as 192.168.0.1: another machine than was meant.
        try:
            whole = str(ipaddress.IPv4Address(name)) == written
        except ValueError:
            whole = False
        if not whole:
            raise AddressRefused(
                "origin", "Write an IPv4 address as four plain numbers, such as 192.168.1.20."
            )
    return name


def _ipv6(written: str) -> str:
    try:
        address = ipaddress.IPv6Address(written[1:-1])
    except ValueError:
        raise AddressRefused("origin", "The IPv6 address is not valid.") from None
    if address.ipv4_mapped is not None:
        # Python writes the last part of these as an IPv4 address; browsers do not.
        low = int(address) & 0xFFFFFFFF
        return f"[::ffff:{low >> 16:x}:{low & 0xFFFF:x}]"
    return f"[{address.compressed}]"


def normal_path(text: str) -> str:
    """A panel's path as given, or ``AddressRefused``.

    Nothing under ``/api``, so never Home Assistant's Ingress address, whose
    token belongs to Home Assistant and which no other site can open (HA-12).
    """
    if not _PATH.fullmatch(text) or _API.fullmatch(text):
        raise AddressRefused(
            "path",
            "A path has one or two parts of letters, digits, _ and -, such as /boardtape, "
            "and is not under /api.",
        )
    return text


def make_bookmarklet(origin: str, path: str | None = None) -> Bookmarklet:
    """The bookmarklet that hands its export to Boardtape at ``origin`` and ``path``."""
    destination = normal_origin(origin) + ("" if path is None else normal_path(path))
    try:
        template = TEMPLATE.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        raise TemplateMissing(f"{TEMPLATE} does not exist") from None
    before, placeholder, after = template.partition(_PLACEHOLDER)
    if not placeholder or _PLACEHOLDER in after:
        raise TemplateMissing(f"{TEMPLATE} does not hold exactly one placeholder")
    screen = "/ingest" if path is None else "/ingest/bookmarklet"
    return Bookmarklet(
        opens=destination + screen,
        link=before + quote(json.dumps(destination), safe="") + after,
    )
