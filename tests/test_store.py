"""Tests for the memory store: structured entries, per-bank caps, upgrades."""

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory.const import (
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONF_MEMORIES,
    DEFAULT_MAX_CHARS,
    ENTRY_CREATED,
    ENTRY_ID,
    ENTRY_SEPARATOR,
    ENTRY_TEXT,
    ENTRY_UPDATED,
    EVENT_MEMORY_UPDATED,
    LEGACY_CONTENT_FIELD,
)
from ha_assist_memory.store import (
    MemoryStore,
    MemoryStoreError,
    bank_max_chars,
    check_cap,
    render,
    upgrade_bank,
    upgrade_entry_options,
)


async def test_empty_bank_has_no_entries(store):
    assert store.entries() == []
    assert store.rendered() == ""


async def test_add_returns_a_structured_entry(store, bank):
    entry = await store.async_add("User prefers concise answers.")
    assert entry[ENTRY_ID] == "m1"
    assert entry[ENTRY_TEXT] == "User prefers concise answers."
    assert entry[ENTRY_CREATED] == entry[ENTRY_UPDATED]
    assert bank.data[CONF_MEMORIES] == [entry]


async def test_add_strips_and_rejects_empty(store):
    entry = await store.async_add("  padded fact  ")
    assert entry[ENTRY_TEXT] == "padded fact"
    with pytest.raises(MemoryStoreError):
        await store.async_add("   ")


async def test_entries_are_numbered_in_order(store):
    first = await store.async_add("one")
    second = await store.async_add("two")
    assert (first[ENTRY_ID], second[ENTRY_ID]) == ("m1", "m2")
    assert store.rendered() == "- [m1] one\n- [m2] two"


async def test_ids_are_unique_across_banks_and_never_reused(hass_stub):
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", cap=200),
            "b2": make_bank("b2", bound_id="rid-2", title="household", cap=200),
        }
    )
    janet = MemoryStore(hass_stub, entry, "b1")
    household = MemoryStore(hass_stub, entry, "b2")

    assert (await janet.async_add("for janet"))[ENTRY_ID] == "m1"
    assert (await household.async_add("for the household"))[ENTRY_ID] == "m2"

    # Deleting an entry must not free its number for something else.
    await janet.async_remove("m1")
    assert (await janet.async_add("a different fact"))[ENTRY_ID] == "m3"


async def test_add_respects_the_bank_cap(store, bank):
    await store.async_add("x" * 150)
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("y" * 60)
    # Failed write left the bank untouched
    assert len(store.entries()) == 1


async def test_update_keeps_id_and_bumps_timestamp(store):
    created = await store.async_add("Janet wakes on the word Janet")
    updated = await store.async_update("m1", "Janet wakes on a trained wake word")
    assert updated[ENTRY_ID] == created[ENTRY_ID]
    assert updated[ENTRY_CREATED] == created[ENTRY_CREATED]
    assert updated[ENTRY_TEXT] == "Janet wakes on a trained wake word"
    assert store.entries()[0][ENTRY_TEXT] == updated[ENTRY_TEXT]


async def test_update_unknown_id_raises(store):
    with pytest.raises(MemoryStoreError, match="No memory entry with id 'm9'"):
        await store.async_update("m9", "anything")


async def test_update_rejects_empty_text(store):
    await store.async_add("fact")
    with pytest.raises(MemoryStoreError, match="must not be empty"):
        await store.async_update("m1", "  ")


async def test_update_respects_the_bank_cap(store):
    await store.async_add("short")
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_update("m1", "z" * 250)
    assert store.entries()[0][ENTRY_TEXT] == "short"


async def test_removes_by_id(store):
    await store.async_add("keep me")
    await store.async_add("drop me")
    kept = await store.async_remove("m2")
    assert [entry[ENTRY_TEXT] for entry in kept] == ["keep me"]
    assert store.rendered() == "- [m1] keep me"


async def test_remove_unknown_id_raises(store):
    await store.async_add("fact")
    with pytest.raises(MemoryStoreError, match="No memory entry with id 'm4'"):
        await store.async_remove("m4")
    assert len(store.entries()) == 1


async def test_replace_all_splits_lines_into_entries(store):
    await store.async_add("old fact that goes away")
    memories = await store.async_replace_all(
        "first fact\n\n  second fact  \n\t\nthird fact"
    )
    assert [entry[ENTRY_TEXT] for entry in memories] == [
        "first fact",
        "second fact",
        "third fact",
    ]
    # The earlier entry took m1, and a deleted id is never handed out again.
    assert [entry[ENTRY_ID] for entry in memories] == ["m2", "m3", "m4"]


async def test_replace_all_honors_the_section_marker(store):
    memories = await store.async_replace_all("one § two\nthree")
    # Marker present: the newline inside the second entry stays part of it.
    assert [entry[ENTRY_TEXT] for entry in memories] == ["one", "two\nthree"]


async def test_replace_all_drops_control_characters(store):
    memories = await store.async_replace_all("fact\x00with\x01controls\r\nnext line")
    assert [entry[ENTRY_TEXT] for entry in memories] == [
        "factwithcontrols",
        "next line",
    ]


async def test_replace_all_respects_the_cap(store):
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_replace_all("x" * 201)
    assert store.entries() == []


async def test_write_lands_in_subentry_and_fires_event(store, bank, hass_stub):
    await store.async_add("fact")
    assert bank.data[CONF_MEMORIES][0][ENTRY_TEXT] == "fact"
    assert hass_stub.events == [(EVENT_MEMORY_UPDATED, {"bank": "b1"})]


async def test_failed_cap_write_changes_nothing(store, bank, hass_stub):
    with pytest.raises(MemoryStoreError):
        await store.async_replace_all("x" * 201)
    assert CONF_MEMORIES not in bank.data
    assert hass_stub.events == []


async def test_write_to_deleted_bank_raises(hass_stub):
    entry = type("E", (), {"subentries": {}})()
    store = MemoryStore(hass_stub, entry, "gone")
    with pytest.raises(MemoryStoreError, match="no longer exists"):
        await store.async_add("into the void")


async def test_cap_belongs_to_the_bank(hass_stub):
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", title="janet", cap=30),
            "b2": make_bank("b2", bound_id="rid-2", title="household", cap=9000),
        }
    )
    janet = MemoryStore(hass_stub, entry, "b1")
    household = MemoryStore(hass_stub, entry, "b2")
    assert janet.max_chars == 30
    assert household.max_chars == 9000

    await janet.async_add("y" * 29)
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await janet.async_add("one more")
    # The other bank has its own budget.
    await household.async_add("z" * 29)


def test_bank_without_a_cap_gets_the_default():
    assert bank_max_chars(make_bank("b1")) == DEFAULT_MAX_CHARS
    assert bank_max_chars(make_bank("b1", cap=700)) == 700
    assert bank_max_chars(make_bank("b1", cap="nope")) == DEFAULT_MAX_CHARS


def test_render_shows_ids_for_addressing():
    assert render(
        [{ENTRY_ID: "m1", ENTRY_TEXT: "one"}, {ENTRY_ID: "m7", ENTRY_TEXT: "two"}]
    ) == "- [m1] one\n- [m7] two"


def test_check_cap_is_the_shared_enforcer():
    check_cap("fits", 10, "edit")
    with pytest.raises(MemoryStoreError, match="Memory is full") as exc:
        check_cap("longer than ten", 10, "edit")
    assert "after this edit" in str(exc.value)


async def test_upgrade_turns_flat_content_into_entries(hass_stub):
    bank = make_bank(
        "b1", data={CONF_BOUND_ID: "rid", LEGACY_CONTENT_FIELD: "first fact\nsecond fact"}
    )
    entry = FakeEntry(subentries={"b1": bank})
    upgrade_bank(hass_stub, entry, bank)

    memories = bank.data[CONF_MEMORIES]
    assert [memory[ENTRY_TEXT] for memory in memories] == ["first fact", "second fact"]
    assert [memory[ENTRY_ID] for memory in memories] == ["m1", "m2"]
    assert LEGACY_CONTENT_FIELD not in bank.data
    # The upgraded bank is usable through the normal store interface.
    store = MemoryStore(hass_stub, entry, "b1")
    assert store.find("m2")[ENTRY_TEXT] == "second fact"


async def test_upgrade_continues_ids_across_banks(hass_stub):
    first = make_bank("b1", data={CONF_BOUND_ID: "r1", LEGACY_CONTENT_FIELD: "a\nb"})
    second = make_bank(
        "b2", bound_id="r2", title="household", data={CONF_BOUND_ID: "r2", LEGACY_CONTENT_FIELD: "c"}
    )
    entry = FakeEntry(subentries={"b1": first, "b2": second})
    upgrade_bank(hass_stub, entry, first)
    upgrade_bank(hass_stub, entry, second)

    assert [m[ENTRY_ID] for m in first.data[CONF_MEMORIES]] == ["m1", "m2"]
    assert [m[ENTRY_ID] for m in second.data[CONF_MEMORIES]] == ["m3"]


async def test_upgrade_moves_the_retired_entry_cap_to_the_bank(hass_stub):
    bank = make_bank("b1", data={CONF_BOUND_ID: "r", CONF_MEMORIES: []})
    entry = FakeEntry(options={CONF_MAX_CHARS: 1234}, subentries={"b1": bank})
    upgrade_bank(hass_stub, entry, bank)
    assert bank.data[CONF_MAX_CHARS] == 1234
    # A bank that already chose a cap keeps it.
    other = make_bank("b2", bound_id="r2", title="two", cap=4000)
    entry.subentries["b2"] = other
    upgrade_bank(hass_stub, entry, other)
    assert other.data[CONF_MAX_CHARS] == 4000


async def test_upgrade_does_nothing_to_a_current_bank(hass_stub):
    bank = make_bank("b1", cap=300, data={CONF_BOUND_ID: "r", CONF_MEMORIES: []})
    entry = FakeEntry(subentries={"b1": bank})
    upgrade_bank(hass_stub, entry, bank)
    assert hass_stub.events == []
    assert bank.data == {CONF_BOUND_ID: "r", CONF_MAX_CHARS: 300, CONF_MEMORIES: []}


async def test_upgrade_drops_the_retired_entry_options(hass_stub):
    entry = FakeEntry(options={CONF_MAX_CHARS: 5000}, subentries={})
    upgrade_entry_options(hass_stub, entry)
    assert entry.options == {}
    # Idempotent: an entry with no options is left alone.
    upgrade_entry_options(hass_stub, entry)
