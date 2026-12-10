"""Shared fixtures: fake HA surfaces, config subentries as memory storage."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))

from ha_assist_memory.const import (  # noqa: E402
    CONF_BANK_TYPE,
    CONF_BOUND_ID,
    CONF_DESCRIPTION,
    CONF_MAX_CHARS,
    SUBENTRY_TYPE_BANK,
)
from ha_assist_memory.store import MemoryStore  # noqa: E402

_UNDEFINED = object()


class FakeEntry:
    entry_id = "entry-1"

    def __init__(self, data=None, options=None, subentries=None):
        self.data = data or {}
        self.options = options or {}
        self.subentries = subentries or {}
        # Real ConfigEntry attribute: flow machinery reads it when a subentry
        # update would schedule a reload.
        self.update_listeners = []


def make_bank(subentry_id, bound_id="rid-1", title="bank", data=None, cap=None, bank_type=None, description=None):
    """A bank subentry; ``cap`` is its own limit, as it is in real storage.

    ``bank_type`` is only set when a test asks for it: a bank with no type key
    is what real storage holds for banks created before types existed, and it
    has to read as operational. Same for ``description``: an untitled purpose
    is stored as "" and must add nothing to a prompt.
    """
    if data is None:
        data = {CONF_BOUND_ID: bound_id}
    data = dict(data)
    if cap is not None:
        data.setdefault(CONF_MAX_CHARS, cap)
    if bank_type is not None:
        data.setdefault(CONF_BANK_TYPE, bank_type)
    if description is not None:
        data.setdefault(CONF_DESCRIPTION, description)
    return SimpleNamespace(
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_BANK,
        title=title,
        data=data,
    )


class FakeHass:
    def __init__(self):
        self.events = []

    def fire(self, name, payload=None):
        self.events.append((name, payload))

    def update_subentry(self, entry, subentry, *, data=_UNDEFINED, title=_UNDEFINED):
        if data is not _UNDEFINED:
            subentry.data = dict(data)
        if title is not _UNDEFINED:
            subentry.title = title
        return True

    def update_entry(self, entry, *, data=_UNDEFINED, options=_UNDEFINED, title=_UNDEFINED):
        if data is not _UNDEFINED:
            entry.data = dict(data)
        if options is not _UNDEFINED:
            entry.options = dict(options)
        if title is not _UNDEFINED:
            entry.title = title
        return True


@pytest.fixture
def hass_stub():
    fake = FakeHass()
    return SimpleNamespace(
        events=fake.events,
        bus=SimpleNamespace(async_fire=fake.fire),
        config_entries=SimpleNamespace(
            async_update_subentry=fake.update_subentry,
            async_update_entry=fake.update_entry,
        ),
        config=SimpleNamespace(config_dir="/unused"),
    )


@pytest.fixture
def bank():
    return make_bank("b1", cap=200)


@pytest.fixture
def entry(bank):
    return FakeEntry(subentries={"b1": bank})


@pytest.fixture
def store(hass_stub, entry):
    return MemoryStore(hass_stub, entry, "b1")
