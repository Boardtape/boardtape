# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The core exception base (ADR-0017)."""

import json
import pickle

from boardtape.db.migrate import MigrationError, UnknownRevisionError
from boardtape.errors import BoardtapeError, CodedError, error_fields
from boardtape_sdk.errors import PluginConfigError, PluginError


class SyntheticBusy(BoardtapeError):
    code = "synthetic.busy"
    retryable = True


def test_base_carries_the_four_fields():
    err = BoardtapeError("something failed", hint="try the other thing")
    assert (err.code, err.message, err.hint, err.retryable) == (
        "core.error",
        "something failed",
        "try the other thing",
        False,
    )
    assert str(err) == "something failed"
    assert repr(err) == "BoardtapeError(code='core.error', message='something failed')"


def test_subclasses_fix_code_and_retryable():
    err = SyntheticBusy("the synthetic resource is busy")
    assert (err.code, err.retryable, err.hint) == ("synthetic.busy", True, None)
    assert SyntheticBusy("not this time", retryable=False).retryable is False
    assert SyntheticBusy.retryable is True  # an override changes the instance only


def test_to_dict_is_the_stored_shape_and_json_safe():
    err = SyntheticBusy("busy", hint="wait")
    fields = err.to_dict()
    assert fields == {
        "code": "synthetic.busy",
        "message": "busy",
        "hint": "wait",
        "retryable": True,
    }
    assert json.loads(json.dumps(fields)) == fields


def test_survives_pickling_with_every_field():
    err = SyntheticBusy("busy", hint="wait", retryable=False)
    copy = pickle.loads(pickle.dumps(err))
    assert type(copy) is SyntheticBusy
    assert copy.to_dict() == err.to_dict()


def test_plugin_errors_share_the_shape():
    """The SDK's PluginError cannot subclass the server's base, but has the same fields."""
    plugin = PluginError("synthetic.rate_limited", "slow down", hint="later", retryable=True)
    config = PluginConfigError("bad option")
    for err in (plugin, config, SyntheticBusy("busy")):
        assert isinstance(err, CodedError)
    assert error_fields(plugin) == {
        "code": "synthetic.rate_limited",
        "message": "slow down",
        "hint": "later",
        "retryable": True,
    }
    assert error_fields(config)["code"] == "plugin.config_invalid"


def test_migration_errors_are_core_errors():
    assert issubclass(UnknownRevisionError, MigrationError)
    assert issubclass(MigrationError, BoardtapeError)
    assert MigrationError("x").code == "db.migration_failed"
    assert UnknownRevisionError("x").code == "db.unknown_revision"
    assert not MigrationError("x").retryable
