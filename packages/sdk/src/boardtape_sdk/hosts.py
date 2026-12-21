# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The hosts a plugin declares, and how a URL's host is matched against them.

A plugin's ``hosts`` (see :class:`~boardtape_sdk.PluginBase`) and a source's
``thumbnail_hosts`` (see :class:`~boardtape_sdk.SourcePlugin`) are each a
``frozenset`` of entries, each one of:

- a host name, lowercase ASCII (``"i.example.org"``; an internationalised name
  in its ``xn--`` form), which matches that host only;
- a wildcard, ``"*."`` and a host name (``"*.example.org"``), which matches every
  subdomain of that name, at any depth, but not the name itself;
- an IPv4 or IPv6 address (``"192.0.2.7"``, ``"2001:db8::7"``), which matches
  that address only.

A trailing dot on the URL's host is ignored, and its case does not matter.
Ports and schemes are not part of an entry (ADR-0028): a declared host may be
reached on any port, over ``http`` or ``https``.

:func:`url_host` gives the entry for a URL's host, for a plugin whose settings
hold the address it contacts.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable

import httpx

__all__ = ["check_hosts", "host_declared", "url_host"]

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_NAME = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*$")


def _address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _valid_entry(entry: object) -> bool:
    if not isinstance(entry, str) or len(entry) > 253:
        return False
    if entry.startswith("*."):
        return _NAME.match(entry[2:]) is not None
    return _NAME.match(entry) is not None or _address(entry) is not None


def check_hosts(hosts: object) -> frozenset[str]:
    """``hosts`` if it is a ``frozenset`` of valid entries; else ``ValueError``."""
    if not isinstance(hosts, frozenset):
        raise ValueError("hosts must be a frozenset of strings")
    entries: frozenset[object] = hosts
    bad = sorted(repr(e) for e in entries if not _valid_entry(e))
    if bad:
        raise ValueError(
            f"not a lowercase host name, '*.' wildcard or IP address: {', '.join(bad)}"
        )
    return frozenset(str(e) for e in entries)


def host_declared(host: str, hosts: Iterable[str]) -> bool:
    """Whether ``host`` (a URL's host, without brackets or port) is one of ``hosts``.

    An address matches an entry for the same address however either is written
    (``2001:DB8::7`` and ``2001:db8:0::7``); it never matches a wildcard.
    """
    name = host.lower().removesuffix(".")
    if not name:
        return False
    address = _address(name)
    for entry in hosts:
        if address is not None:
            if address == _address(entry):
                return True
        elif entry.startswith("*."):
            if name.endswith(entry[1:]) and len(name) > len(entry) - 1:
                return True
        elif name == entry:
            return True
    return False


def url_host(url: str) -> str:
    """The entry for ``url``'s host: lowercase, in ``xn--`` form, without brackets, port
    or trailing dot. An IP address is written as Python writes it (``2001:db8::7``).

    For a plugin whose settings name the address it contacts::

        self.hosts = frozenset({url_host(config.url)})

    Raises ``ValueError`` for a URL without a host that could be declared.
    """
    try:
        raw = httpx.URL(url).raw_host
    except (httpx.InvalidURL, TypeError) as exc:
        raise ValueError(f"not a URL with a host: {exc}") from None
    try:
        host = raw.decode("ascii").lower().removesuffix(".")
    except UnicodeDecodeError:
        raise ValueError("the URL's host is not a valid host name") from None
    if not host:
        raise ValueError("the URL has no host")
    address = _address(host)
    if address is not None:
        host = str(address)
    if not _valid_entry(host):
        raise ValueError(f"the URL's host is not a host name or an IP address: {host!r}")
    return host
