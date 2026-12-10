"""Shared fixtures: fake HA surfaces, config subentries as memory storage."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))

from ha_assist_memory.const import (  # noqa: E402
    CONF_BOUND_ID,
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


def make_bank(subentry_id, bound_id="rid-1", title="bank", data=None):
    if data is None:
        data = {CONF_BOUND_ID: bound_id}
    return SimpleNamespace(
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_BANK,
        title=title,
        data=dict(data),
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


@pytest.fixture
def hass_stub():
    fake = FakeHass()
    return SimpleNamespace(
        events=fake.events,
        bus=SimpleNamespace(async_fire=fake.fire),
        config_entries=SimpleNamespace(async_update_subentry=fake.update_subentry),
        config=SimpleNamespace(config_dir="/unused"),
    )


@pytest.fixture
def bank():
    return make_bank("b1")


@pytest.fixture
def entry(bank):
    return FakeEntry(subentries={"b1": bank})


@pytest.fixture
def store(hass_stub, entry):
    return MemoryStore(hass_stub, entry, "b1", lambda: 200)
