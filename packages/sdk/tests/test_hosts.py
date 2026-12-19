# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Declared hosts: check_hosts and host_declared (PRD-0001 SEC-5)."""

import pytest
from pydantic import ValidationError

from boardtape_sdk import check_hosts, host_declared
from boardtape_sdk.testing import FAKE_HOST, FakeSource, FakeSourceConfig

HOSTS = frozenset({"img.example.invalid", "*.cdn.example.invalid", "192.0.2.7", "2001:db8::7"})


@pytest.mark.parametrize(
    "host",
    [
        "img.example.invalid",
        "IMG.Example.Invalid",
        "img.example.invalid.",
        "a.cdn.example.invalid",
        "a.b.cdn.example.invalid",
        "192.0.2.7",
        "2001:db8::7",
        "2001:DB8:0:0::7",
    ],
)
def test_declared_hosts_match(host: str):
    assert host_declared(host, HOSTS)


@pytest.mark.parametrize(
    "host",
    [
        "",
        ".",
        "example.invalid",
        "other.example.invalid",
        "img.example.invalid.attacker.invalid",
        "attackerimg.example.invalid",
        "cdn.example.invalid",
        "xcdn.example.invalid",
        ".cdn.example.invalid",
        "192.0.2.8",
        "127.0.0.1",
        "2001:db8::8",
        "::1",
    ],
)
def test_other_hosts_do_not_match(host: str):
    assert not host_declared(host, HOSTS)


def test_a_wildcard_never_matches_an_address():
    assert not host_declared("10.0.0.1", frozenset({"*.0.0.1"}))


def test_nothing_matches_no_hosts():
    assert not host_declared("img.example.invalid", frozenset())


def test_valid_declarations_are_returned():
    assert check_hosts(HOSTS) == HOSTS
    assert check_hosts(frozenset()) == frozenset()
    assert check_hosts(frozenset({"xn--bcher-kva.example"})) == {"xn--bcher-kva.example"}


@pytest.mark.parametrize(
    "hosts",
    [
        None,
        "img.example.invalid",
        {"img.example.invalid"},
        ("img.example.invalid",),
        frozenset({1}),
        frozenset({""}),
        frozenset({"Img.example.invalid"}),
        frozenset({"img.example.invalid."}),
        frozenset({"https://img.example.invalid"}),
        frozenset({"img.example.invalid:443"}),
        frozenset({"img.example.invalid/path"}),
        frozenset({"*"}),
        frozenset({"*."}),
        frozenset({"*.*.example.invalid"}),
        frozenset({"img.*.invalid"}),
        frozenset({"bad host"}),
        frozenset({"[2001:db8::7]"}),
        frozenset({"bücher.example"}),
        frozenset({"-img.example.invalid"}),
        frozenset({"a" * 64 + ".invalid"}),
    ],
)
def test_invalid_declarations_are_refused(hosts: object):
    with pytest.raises(ValueError, match=r"frozenset|host name"):
        check_hosts(hosts)


def test_the_fake_source_declares_its_own_host():
    assert FakeSource.thumbnail_hosts == {FAKE_HOST}
    assert FakeSource().thumbnail_hosts == {FAKE_HOST}


def test_a_fake_source_instance_can_declare_other_hosts():
    source = FakeSource(FakeSourceConfig(thumbnail_hosts=frozenset({"*.example.invalid"})))
    assert source.thumbnail_hosts == {"*.example.invalid"}
    assert FakeSource.thumbnail_hosts == {FAKE_HOST}


def test_a_fake_source_refuses_invalid_hosts():
    with pytest.raises(ValidationError, match="host name"):
        FakeSourceConfig(thumbnail_hosts=frozenset({"https://example.invalid"}))
