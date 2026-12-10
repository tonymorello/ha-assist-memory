"""Tests for the service surface: read a bank, search it, address one entry.

Everything here is the human-facing path, so it is checked against the same
store the agent writes through: a fact added by the agent must be listable,
findable and deletable by id, and a write that overflows a bank must fail
loudly. One bank is knowledge type to prove search and editing do not care.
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
from homeassistant.helpers.service import SERVICE_DESCRIPTION_CACHE

from ha_assist_memory.const import (
    BANK_TYPE_KNOWLEDGE,
    CONF_BANK_ID,
    DOMAIN,
    CONF_CONTENT,
 CONF_ENTRY_ID,
    CONF_MAX_CHARS,
    CONF_MEMORIES,
    CONF_QUERY,
    CONF_TARGET_BANK_ID,
    SEARCH_RESULT_LIMIT,
    CONF_TEXT,
    SERVICE_ADD,
    SERVICE_LIST,
    SERVICE_MOVE,
    SERVICE_REMOVE,
    SERVICE_SEARCH,
    SERVICE_SET,
    SERVICE_UPDATE,
)

from homeassistant.core import ServiceValidationError


@pytest.fixture
def entry():
    return FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-janet", "janet", cap=5000),
            "b2": make_bank(
                "b2", "rid-janet", "household", cap=200, bank_type=BANK_TYPE_KNOWLEDGE
            ),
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
    # Entries and characters are counted separately and named separately: a bare
    # number next to a character cap invites the wrong reading.
    assert response["entry_count"] == 2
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
    assert response["entry_count"] == 0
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
        lambda m: m.handle_search(call(query="x", memory_bank_id="nope")),
        lambda m: m.handle_add(call(memory_bank_id="nope", content="x")),
        lambda m: m.handle_update(call(memory_bank_id="nope", memory_id="a", text="x")),
        lambda m: m.handle_remove(call(memory_bank_id="nope", memory_id="a")),
        lambda m: m.handle_set(call(memory_bank_id="nope", content="x")),
    ],
)
async def test_every_service_rejects_an_unknown_bank(manager, handler):
    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        await handler(manager)


async def test_search_finds_across_banks_and_names_the_bank_and_id(manager):
    """Type decides what is injected, not what can be found — so a knowledge
    bank is searched exactly like an operational one."""
    janet = manager.store_for_bank("b1")
    household = manager.store_for_bank("b2")
    wake = await janet.async_add("The wake word is Janet")
    maxim = await janet.async_add("Tony's mother's maxim is in Italian")
    code = await household.async_add("The garage door code is 4 8 2 1")

    response = await manager.handle_search(call(query="garage door code"))

    assert response["query"] == "garage door code"
    # Named as matches: a bare "count" next to character usage is what made an
    # agent report "1 of 5000 characters used" for a single entry.
    assert response["match_count"] == 1
    found = response["entries"][0]
    assert found["id"] == code["id"]
    assert found["bank"] == "household"
    assert found["text"] == "The garage door code is 4 8 2 1"
    assert found["matches"] == 3

    both = await manager.handle_search(call(query="janet tony italian"))
    # The maxim matches two of the three words, so it comes first; the bank
    # field says which bank each id belongs to.
    assert [e["id"] for e in both["entries"]] == [maxim["id"], wake["id"]]
    assert [e["matches"] for e in both["entries"]] == [2, 1]
    assert [e["bank"] for e in both["entries"]] == ["janet", "janet"]


async def test_search_scopes_to_the_named_bank(manager):
    janet = manager.store_for_bank("b1")
    household = manager.store_for_bank("b2")
    await janet.async_add("The garage door code for the house is 1 2 3 4")
    code = await household.async_add("The garage door code is 4 8 2 1")

    response = await manager.handle_search(
        call(query="garage door code", memory_bank_id="b2")
    )
    assert [e["id"] for e in response["entries"]] == [code["id"]]


async def test_search_ranks_best_match_first_and_stops_at_a_few(manager):
    store = manager.store_for_bank("b1")
    for text in (
        "printer",
        "printer paper mill",
        "paper mill in Conover prints nothing at all",
        "the paper mill printer jam log for the weekend",
    ):
        await store.async_add(text)

    response = await manager.handle_search(call(query="paper mill printer"))
    assert [e["matches"] for e in response["entries"]] == [3, 3, 2, 1]
    assert response["match_count"] == len(response["entries"]) <= SEARCH_RESULT_LIMIT
    # Storage order breaks ties, so the answer is stable, not arbitrary.
    assert response["entries"][0]["text"] == "printer paper mill"


async def test_search_is_case_insensitive_and_ignores_punctuation(manager):
    store = manager.store_for_bank("b1")
    entry = await store.async_add("Nightstands means BOTH nightstands")

    for query in ("nightstands", "NIGHTSTANDS", "nightstands, plural!"):
        response = await manager.handle_search(call(query=query))
        assert [e["id"] for e in response["entries"]] == [entry["id"]]

    # Single letters are noise, so they find nothing rather than everything.
    assert (await manager.handle_search(call(query="a b")))["match_count"] == 0


async def test_search_says_so_when_nothing_matches(manager):
    await manager.store_for_bank("b1").async_add("The wake word is Janet")
    response = await manager.handle_search(call(query="subwoofer"))
    assert response["match_count"] == 0
    assert response["entries"] == []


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

    def supports_response(self, domain, service):
        from homeassistant.core import SupportsResponse

        return self.registered[service][2].get(
            "supports_response", SupportsResponse.NONE
        )


@pytest.fixture
def services_hass(hass_stub):
    """A fake hass that records what register_services installs, including the
    service descriptions the Actions form is built from."""
    hass_stub.services = Recorder()
    hass_stub.data = {}
    return hass_stub


def description(services_hass, name):
    return services_hass.data[SERVICE_DESCRIPTION_CACHE][(DOMAIN, name)]


def test_all_memory_services_are_registered_with_live_dropdowns(services_hass, entry, manager):
    register_services(services_hass, entry, manager)

    assert set(services_hass.services.registered) == {
        SERVICE_LIST,
        SERVICE_SEARCH,
        SERVICE_MOVE,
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
        (SERVICE_SEARCH, {CONF_QUERY, CONF_BANK_ID}),
        (SERVICE_MOVE, {CONF_BANK_ID, CONF_ENTRY_ID, CONF_TARGET_BANK_ID}),
        (SERVICE_ADD, {CONF_BANK_ID, CONF_CONTENT}),
        (SERVICE_UPDATE, {CONF_BANK_ID, CONF_ENTRY_ID, CONF_TEXT}),
        (SERVICE_REMOVE, {CONF_BANK_ID, CONF_ENTRY_ID}),
        (SERVICE_SET, {CONF_BANK_ID, CONF_CONTENT}),
    ):
        assert {str(key) for key in schemas[name].schema} == expected


def schemas_of(services_hass):
    return {
        name: schema
        for name, (_h, schema, _k) in services_hass.services.registered.items()
    }


async def test_the_actions_form_is_fields_not_yaml(services_hass, entry, manager):
    """The UI builds its form from the service description, so every field of
    every service has to arrive with a widget — otherwise the dialog falls back
    to a raw YAML box."""
    await manager.store_for_bank("b1").async_add("Bins go out Wednesday")
    register_services(services_hass, entry, manager)

    for name, schema in schemas_of(services_hass).items():
        desc = description(services_hass, name)
        assert desc["name"] and desc["description"]
        # Not isinstance(): HA imports probatio in place of voluptuous, so the
        # marker class the plugin builds with is not the one this module sees.
        required = {
            str(key): type(key).__name__ == "Required" for key in schema.schema
        }
        assert set(desc["fields"]) == set(required), f"{name} offers the wrong fields"
        for field, metadata in desc["fields"].items():
            assert metadata["name"], f"{name}.{field} has no label"
            assert metadata["description"], f"{name}.{field} has no description"
            assert (
                metadata["required"] is required[field]
            ), f"{name}.{field} disagrees with the schema behind it"
            assert "selector" in metadata, f"{name}.{field} has no widget"


async def test_the_fields_offered_match_the_schema_behind_them(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    for name, schema in schemas_of(services_hass).items():
        required = {str(key) for key in schema.schema}
        assert set(description(services_hass, name)["fields"]) == required


async def test_the_dropdowns_offered_to_the_ui_are_the_live_ones(services_hass, entry, manager):
    await manager.store_for_bank("b1").async_add("Bins go out Wednesday")
    memory_id = entry.subentries["b1"].data[CONF_MEMORIES][0]["id"]

    register_services(services_hass, entry, manager)

    bank_field = description(services_hass, SERVICE_REMOVE)["fields"][CONF_BANK_ID]
    assert list(bank_field["selector"]) == ["select"]
    assert bank_field["selector"]["select"]["options"] == [
        {"value": "b1", "label": "janet"},
        {"value": "b2", "label": "household"},
    ]

    entry_field = description(services_hass, SERVICE_REMOVE)["fields"][CONF_ENTRY_ID]
    assert entry_field["selector"]["select"]["options"] == [
        {"value": memory_id, "label": "janet: Bins go out Wednesday"}
    ]
    assert entry_field["selector"]["select"]["custom_value"] is True

    # A write then a re-registration: the form is rebuilt, not left behind.
    await manager.store_for_bank("b2").async_add("Garage door code is 4 8 2 1")
    register_services(services_hass, entry, manager)
    rebuilt = description(services_hass, SERVICE_UPDATE)["fields"][CONF_ENTRY_ID]
    assert [o["value"] for o in rebuilt["selector"]["select"]["options"]] == [
        memory_id,
        entry.subentries["b2"].data[CONF_MEMORIES][0]["id"],
    ]


async def test_the_text_fields_are_multiline(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    for name, field in ((SERVICE_ADD, CONF_CONTENT), (SERVICE_UPDATE, CONF_TEXT), (SERVICE_SET, CONF_CONTENT)):
        metadata = description(services_hass, name)["fields"][field]
        assert list(metadata["selector"]) == ["text"]
        assert metadata["selector"]["text"]["multiline"] is True


async def test_the_response_flag_reaches_the_ui(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    # list always answers; the writes answer only when asked.
    assert description(services_hass, SERVICE_LIST)["response"] == {"optional": False}
    for name in (SERVICE_ADD, SERVICE_UPDATE, SERVICE_REMOVE):
        assert description(services_hass, name)["response"] == {"optional": True}
    assert "response" not in description(services_hass, SERVICE_SET)


def test_the_id_dropdown_is_live_but_accepts_a_typed_id(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    _handler, schema, _kwargs = services_hass.services.registered[SERVICE_REMOVE]
    selector = schema.schema[vol.Required(CONF_ENTRY_ID)]

    # HA selectors keep their config as a dict.
    assert selector.config["custom_value"] is True
    # An id typed from list output passes even though no bank has entries yet.
    assert schema({CONF_BANK_ID: "b1", CONF_ENTRY_ID: "abc123"})[CONF_ENTRY_ID] == "abc123"


# --- moving an entry between banks ------------------------------------------

def move_call(source_bank, entry_id, target_bank):
    return SimpleNamespace(
        data={
            CONF_BANK_ID: source_bank,
            CONF_ENTRY_ID: entry_id,
            CONF_TARGET_BANK_ID: target_bank,
        }
    )


async def test_move_carries_an_entry_between_banks(manager):
    janet = manager.store_for_bank("b1")
    household = manager.store_for_bank("b2")
    written = await janet.async_add("The printer toner is in the third drawer")

    result = await manager.handle_move(move_call("b1", written["id"], "b2"))
    assert result["id"] == written["id"]
    assert result["from"] == "janet"
    assert result["to"] == "household"
    assert janet.entries() == []
    assert [memory["id"] for memory in household.entries()] == [written["id"]]
    assert result["used_chars"] == household.used()
    assert result["max_chars"] == 200


async def test_move_still_requires_the_pair_of_bank_and_id(manager):
    """Naming the wrong source bank is a mistake, not a guess — the same check
    update and remove make."""
    written = await manager.store_for_bank("b1").async_add("Only in janet")
    with pytest.raises(ServiceValidationError, match="No memory entry with id"):
        await manager.handle_move(move_call("b2", written["id"], "b2"))


async def test_move_to_an_unknown_bank_is_refused(manager):
    written = await manager.store_for_bank("b1").async_add("a fact")
    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        await manager.handle_move(move_call("b1", written["id"], "nope"))


async def test_move_into_a_full_bank_leaves_the_entry_in_place(manager):
    household = manager.store_for_bank("b2")
    await household.async_add("z" * 195)
    written = await manager.store_for_bank("b1").async_add(
        "far too long for the destination"
    )
    with pytest.raises(ServiceValidationError, match="Memory is full"):
        await manager.handle_move(move_call("b1", written["id"], "b2"))
    assert manager.store_for_bank("b1").entries()[0]["id"] == written["id"]
    assert len(household.entries()) == 1


async def test_move_between_banks_of_different_assistants_is_allowed(manager, entry):
    """A person promoting a fact into a shared bank need not own that bank."""
    entry.subentries["b3"] = make_bank("b3", "rid-sylph", "sylph", cap=500)
    written = await manager.store_for_bank("b1").async_add("A fact worth sharing")
    result = await manager.handle_move(move_call("b1", written["id"], "b3"))
    assert result["to"] == "sylph"
    assert manager.store_for_bank("b3").entries()[0]["id"] == written["id"]


def test_move_service_offers_two_bank_dropdowns(services_hass, entry, manager):
    register_services(services_hass, entry, manager)
    desc = description(services_hass, SERVICE_MOVE)
    assert desc["fields"][CONF_TARGET_BANK_ID]["required"] is True
    options = {
        option["value"]: option["label"]
        for option in desc["fields"][CONF_TARGET_BANK_ID]["selector"]["select"]["options"]
    }
    assert options == {"b1": "janet", "b2": "household"}
