"""Tests for the service surface: read a bank, then address one entry.

Everything here is the human-facing path, so it is checked against the same
store the agent writes through: a fact added by the agent must be listable and
deletable by id, and a write that overflows a bank must fail loudly.
"""

from types import SimpleNamespace

import pytest
import voluptuous as vol

from conftest import FakeEntry, make_bank
from ha_assist_memory import (
    MemoryManager,
    entry_options,
    register_services,
    service_signature,
)
from ha_assist_memory.const import (
    CONF_BANK_ID,
    CONF_CONTENT,
 CONF_ENTRY_ID,
    CONF_MAX_CHARS,
    CONF_MEMORIES,
    CONF_TEXT,
    SERVICE_ADD,
    SERVICE_LIST,
    SERVICE_REMOVE,
    SERVICE_SET,
    SERVICE_UPDATE,
)

from homeassistant.core import ServiceValidationError


@pytest.fixture
def entry():
    return FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-janet", "janet", cap=5000),
            "b2": make_bank("b2", "rid-janet", "household", cap=200),
        },
    )


@pytest.fixture
def manager(hass_stub, entry):
    mgr = MemoryManager(hass_stub, entry)
    mgr._registry_entry = {
        "conversation.janet_conversation_agent": SimpleNamespace(id="rid-janet")
    }.get
    return mgr


def call(**data):
    return SimpleNamespace(data=data)


async def seeded(manager):
    """Two facts in janet's bank, as the agent would have written them."""
    store = manager.store_for_bank("b1")
    first = await store.async_add("Tony's mother's maxim is in Italian")
    second = await store.async_add("The wake word is Janet")
    return store, first, second


async def test_list_reports_the_bank_and_its_entries(manager):
    store, first, second = await seeded(manager)

    response = await manager.handle_list(call(memory_bank_id="b1"))

    assert response["bank"] == "janet"
    assert response["max_chars"] == 5000
    assert response["used_chars"] == store.used()
    assert [entry["text"] for entry in response["entries"]] == [
        "Tony's mother's maxim is in Italian",
        "The wake word is Janet",
    ]
    assert [entry["id"] for entry in response["entries"]] == [
        first["id"],
        second["id"],
    ]
    # Timestamps are reported so a person can tell a fresh fact from an old one.
    assert all(entry["created"] and entry["updated"] for entry in response["entries"])


async def test_list_of_an_empty_bank_reports_no_entries(manager):
    response = await manager.handle_list(call(memory_bank_id="b2"))
    assert response["entries"] == []
    assert response["used_chars"] == 0


async def test_add_returns_the_id_the_entry_was_given(manager, entry):
    response = await manager.handle_add(
        call(memory_bank_id="b1", content="Bins go out Wednesday")
    )

    assert response["text"] == "Bins go out Wednesday"
    memories = entry.subentries["b1"].data[CONF_MEMORIES]
    assert [memory["id"] for memory in memories] == [response["id"]]
    assert response["used_chars"] == len("Bins go out Wednesday")
    assert response["max_chars"] == 5000


async def test_update_rewrites_the_named_entry_and_keeps_its_id(manager, entry):
    store, first, second = await seeded(manager)

    response = await manager.handle_update(
        call(
            memory_bank_id="b1",
            memory_id=second["id"],
            text="The wake word is Janet, trained as a custom openWakeWord",
        )
    )

    memories = entry.subentries["b1"].data[CONF_MEMORIES]
    assert [memory["text"] for memory in memories] == [
        "Tony's mother's maxim is in Italian",
        "The wake word is Janet, trained as a custom openWakeWord",
    ]
    assert response["id"] == second["id"]
    assert memories[1]["created"] == second["created"]
    assert memories[1]["updated"] >= second["updated"]
    # The other entry is untouched.
    assert memories[0]["id"] == first["id"]


async def test_remove_deletes_the_named_entry(manager, entry):
    store, first, second = await seeded(manager)

    response = await manager.handle_remove(
        call(memory_bank_id="b1", memory_id=first["id"])
    )

    memories = entry.subentries["b1"].data[CONF_MEMORIES]
    assert [memory["id"] for memory in memories] == [second["id"]]
    assert response["removed"] == first["id"]
    assert response["entries"] == 1
    assert response["used_chars"] == store.used()


async def test_writes_only_touch_the_named_bank(manager, entry):
    await seeded(manager)
    await manager.handle_add(call(memory_bank_id="b2", content="Garage door code is 4 8 2 1"))

    assert len(entry.subentries["b1"].data[CONF_MEMORIES]) == 2
    assert len(entry.subentries["b2"].data[CONF_MEMORIES]) == 1


async def test_an_entry_id_from_another_bank_is_refused(manager):
    """Naming a bank and an id has to agree; silently editing elsewhere would
    be the same class of bug as an id resolved against the wrong subentry."""
    store, first, _ = await seeded(manager)

    with pytest.raises(ServiceValidationError, match="No memory entry with id") as exc:
        await manager.handle_update(
            call(memory_bank_id="b2", memory_id=first["id"], text="wrong bank")
        )
    assert "household" in str(exc.value)
    assert first["id"] in str(exc.value)

    with pytest.raises(ServiceValidationError, match="No memory entry with id"):
        await manager.handle_remove(call(memory_bank_id="b2", memory_id=first["id"]))


async def test_an_unknown_id_lists_what_the_bank_does_hold(manager):
    store, first, _ = await seeded(manager)

    with pytest.raises(ServiceValidationError, match="Known entries") as exc:
        await manager.handle_remove(call(memory_bank_id="b1", memory_id="zzzzzz"))
    assert first["id"] in str(exc.value)

    with pytest.raises(ServiceValidationError, match="Known entries: none") as exc:
        await manager.handle_remove(call(memory_bank_id="b2", memory_id="zzzzzz"))


async def test_add_reports_the_cap_instead_of_truncating(manager):
    with pytest.raises(ServiceValidationError, match="Memory is full"):
        await manager.handle_add(call(memory_bank_id="b2", content="y" * 300))


async def test_update_reports_the_cap_instead_of_truncating(manager):
    store = manager.store_for_bank("b2")
    entry = await store.async_add("Garage door code is 4 8 2 1")
    with pytest.raises(ServiceValidationError, match="Memory is full"):
        await manager.handle_update(
            call(memory_bank_id="b2", memory_id=entry["id"], text="z" * 300)
        )


@pytest.mark.parametrize(
    "handler",
    [
        lambda m: m.handle_list(call(memory_bank_id="nope")),
        lambda m: m.handle_add(call(memory_bank_id="nope", content="x")),
        lambda m: m.handle_update(call(memory_bank_id="nope", memory_id="a", text="x")),
        lambda m: m.handle_remove(call(memory_bank_id="nope", memory_id="a")),
        lambda m: m.handle_set(call(memory_bank_id="nope", content="x")),
    ],
)
async def test_every_service_rejects_an_unknown_bank(manager, handler):
    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        await handler(manager)


def test_entry_options_offer_ids_labelled_by_bank_and_fact(manager, entry):
    import asyncio

    async def write():
        await manager.store_for_bank("b1").async_add(
            "A rather long fact about the paper mill that will need truncating "
            "because a dropdown has to stay readable"
        )
        await manager.store_for_bank("b2").async_add("Garage door code is 4 8 2 1")

    asyncio.run(write())

    options = entry_options(entry)
    assert [o["value"] for o in options] == [
        memory["id"]
        for subentry in entry.subentries.values()
        for memory in subentry.data[CONF_MEMORIES]
    ]
    assert options[0]["label"].startswith("janet: A rather long fact about the paper mill")
    assert len(options[0]["label"]) <= len("janet: ") + 48
    assert options[1]["label"] == "household: Garage door code is 4 8 2 1"


def test_entry_options_survive_entries_without_text(manager, entry):
    entry.subentries["b1"].data[CONF_MEMORIES] = [
        {"id": "abc123", "text": None},
        {"id": "def456"},
    ]
    assert [o["label"] for o in entry_options(entry)] == ["janet", "janet"]


def test_service_signature_follows_the_memory(manager, entry):
    import asyncio

    before = service_signature(entry)
    asyncio.run(manager.store_for_bank("b2").async_add("Garage door code is 4 8 2 1"))
    after = service_signature(entry)

    assert before != after
    # Reading the same state again is not a change.
    assert service_signature(entry) == after


class Recorder:
    def __init__(self):
        self.registered = {}

    def async_register(self, domain, service, handler, schema=None, **kwargs):
        self.registered[service] = (handler, schema, kwargs)


@pytest.fixture
def services_hass(hass_stub):
    """A fake hass that records what register_services installs."""
    hass_stub.services = Recorder()
    return hass_stub


def test_all_memory_services_are_registered_with_live_dropdowns(services_hass, entry, manager):
    register_services(services_hass, entry, manager)

    assert set(services_hass.services.registered) == {
        SERVICE_LIST,
        SERVICE_ADD,
        SERVICE_UPDATE,
        SERVICE_REMOVE,
        SERVICE_SET,
    }
    # Only list answers a question; the writes take effect and report the result.
    from homeassistant.core import SupportsResponse

    assert services_hass.services.registered[SERVICE_LIST][2]["supports_response"] is (
        SupportsResponse.ONLY
    )
    assert "supports_response" not in services_hass.services.registered[SERVICE_SET][2]


def test_service_schemas_name_the_bank_and_the_entry(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    schemas = {
        name: schema for name, (_handler, schema, _kwargs) in services_hass.services.registered.items()
    }

    for name, expected in (
        (SERVICE_LIST, {CONF_BANK_ID}),
        (SERVICE_ADD, {CONF_BANK_ID, CONF_CONTENT}),
        (SERVICE_UPDATE, {CONF_BANK_ID, CONF_ENTRY_ID, CONF_TEXT}),
        (SERVICE_REMOVE, {CONF_BANK_ID, CONF_ENTRY_ID}),
        (SERVICE_SET, {CONF_BANK_ID, CONF_CONTENT}),
    ):
        assert {str(key) for key in schemas[name].schema} == expected


def test_the_id_dropdown_is_live_but_accepts_a_typed_id(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    _handler, schema, _kwargs = services_hass.services.registered[SERVICE_REMOVE]
    selector = schema.schema[vol.Required(CONF_ENTRY_ID)]

    # HA selectors keep their config as a dict.
    assert selector.config["custom_value"] is True
    # An id typed from list output passes even though no bank has entries yet.
    assert schema({CONF_BANK_ID: "b1", CONF_ENTRY_ID: "abc123"})[CONF_ENTRY_ID] == "abc123"
