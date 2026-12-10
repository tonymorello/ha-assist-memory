"""Tests for the memory store: structured entries, per-bank caps, upgrades."""

import re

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
    bank_description,
    bank_max_chars,
    check_cap,
    move_entry,
    new_ids,
    render,
    upgrade_bank,
    upgrade_entry_options,
)


def assert_valid_id(value: str) -> None:
    """An id is a short random token from an alphabet with no look-alikes."""
    assert re.fullmatch(r"[2-9a-z]{6}", value), value
    assert not any(c in value for c in "01oil")


async def test_empty_bank_has_no_entries(store):
    assert store.entries() == []
    assert store.rendered() == ""


async def test_add_returns_a_structured_entry(store, bank):
    entry = await store.async_add("User prefers concise answers.")
    assert_valid_id(entry[ENTRY_ID])
    assert entry[ENTRY_TEXT] == "User prefers concise answers."
    assert entry[ENTRY_CREATED] == entry[ENTRY_UPDATED]
    assert bank.data[CONF_MEMORIES] == [entry]


async def test_add_strips_and_rejects_empty(store):
    entry = await store.async_add("  padded fact  ")
    assert entry[ENTRY_TEXT] == "padded fact"
    with pytest.raises(MemoryStoreError):
        await store.async_add("   ")


async def test_ids_are_random_and_distinct(store):
    first = await store.async_add("one")
    second = await store.async_add("two")
    assert_valid_id(first[ENTRY_ID])
    assert_valid_id(second[ENTRY_ID])
    assert first[ENTRY_ID] != second[ENTRY_ID]


async def test_rendering_labels_entries_by_id(store):
    first = await store.async_add("one")
    second = await store.async_add("two")
    # Insertion order is the display order; the id is only an address.
    assert store.rendered() == (
        f"- [{first[ENTRY_ID]}] one\n- [{second[ENTRY_ID]}] two"
    )


async def test_ids_are_unique_across_banks_of_one_entry(hass_stub):
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", cap=200),
            "b2": make_bank("b2", bound_id="rid-2", title="household", cap=200),
        }
    )
    janet = MemoryStore(hass_stub, entry, "b1")
    household = MemoryStore(hass_stub, entry, "b2")

    first = (await janet.async_add("for janet"))[ENTRY_ID]
    second = (await household.async_add("for the household"))[ENTRY_ID]
    assert_valid_id(first)
    assert_valid_id(second)
    assert len({first, second}) == 2

    # A removed id is gone: nothing new can take it, so a stale reference in an
    # old conversation never silently points at a different fact.
    await janet.async_remove(first)
    replacement = (await janet.async_add("a different fact"))[ENTRY_ID]
    assert_valid_id(replacement)
    assert replacement not in {first, second}


async def test_add_respects_the_bank_cap(store, bank):
    await store.async_add("x" * 150)
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("y" * 60)
    # Failed write left the bank untouched
    assert len(store.entries()) == 1


async def test_update_keeps_id_and_bumps_timestamp(store):
    created = await store.async_add("Janet wakes on the word Janet")
    updated = await store.async_update(
        created[ENTRY_ID], "Janet wakes on a trained wake word"
    )
    assert updated[ENTRY_ID] == created[ENTRY_ID]
    assert updated[ENTRY_CREATED] == created[ENTRY_CREATED]
    assert updated[ENTRY_TEXT] == "Janet wakes on a trained wake word"
    assert store.entries()[0][ENTRY_TEXT] == updated[ENTRY_TEXT]


async def test_update_unknown_id_raises(store):
    with pytest.raises(MemoryStoreError, match="No memory entry with id 'zzzzzz'"):
        await store.async_update("zzzzzz", "anything")


async def test_update_rejects_empty_text(store):
    known = await store.async_add("fact")
    with pytest.raises(MemoryStoreError, match="must not be empty"):
        await store.async_update(known[ENTRY_ID], "  ")


async def test_update_respects_the_bank_cap(store):
    known = await store.async_add("short")
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_update(known[ENTRY_ID], "z" * 250)
    assert store.entries()[0][ENTRY_TEXT] == "short"


async def test_removes_by_id(store):
    keep = await store.async_add("keep me")
    drop = await store.async_add("drop me")
    kept = await store.async_remove(drop[ENTRY_ID])
    assert [entry[ENTRY_TEXT] for entry in kept] == ["keep me"]
    assert store.rendered() == f"- [{keep[ENTRY_ID]}] keep me"


async def test_remove_unknown_id_raises(store):
    await store.async_add("fact")
    with pytest.raises(MemoryStoreError, match="No memory entry with id 'zzzzzz'"):
        await store.async_remove("zzzzzz")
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
    # A rewrite allocates fresh ids; nothing is numbered or reused.
    assert len({entry[ENTRY_ID] for entry in memories}) == 3
    for entry in memories:
        assert_valid_id(entry[ENTRY_ID])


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
        [
            {ENTRY_ID: "7f3k9q", ENTRY_TEXT: "one"},
            {ENTRY_ID: "kq2x4v", ENTRY_TEXT: "two"},
        ]
    ) == "- [7f3k9q] one\n- [kq2x4v] two"


def test_new_ids_never_repeat_within_one_draw():
    """A batch drawn before any of it is stored must not repeat itself."""
    from conftest import FakeEntry

    entry = FakeEntry(subentries={"b1": make_bank("b1")})
    ids = new_ids(entry, 50)
    assert len(set(ids)) == 50
    assert all(re.fullmatch(r"[2-9a-z]{6}", i) for i in ids)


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
    assert len({memory[ENTRY_ID] for memory in memories}) == 2
    for memory in memories:
        assert_valid_id(memory[ENTRY_ID])
    assert LEGACY_CONTENT_FIELD not in bank.data
    # The upgraded bank is usable through the normal store interface.
    store = MemoryStore(hass_stub, entry, "b1")
    second = memories[1][ENTRY_ID]
    assert store.find(second)[ENTRY_TEXT] == "second fact"


async def test_upgrade_allocates_distinct_ids_across_banks(hass_stub):
    first = make_bank("b1", data={CONF_BOUND_ID: "r1", LEGACY_CONTENT_FIELD: "a\nb"})
    second = make_bank(
        "b2", bound_id="r2", title="household", data={CONF_BOUND_ID: "r2", LEGACY_CONTENT_FIELD: "c"}
    )
    entry = FakeEntry(subentries={"b1": first, "b2": second})
    upgrade_bank(hass_stub, entry, first)
    upgrade_bank(hass_stub, entry, second)

    # Two banks upgraded in the same entry must not hand out the same id twice:
    # the second reads storage that already holds the first.
    upgraded = [m[ENTRY_ID] for m in first.data[CONF_MEMORIES]] + [
        m[ENTRY_ID] for m in second.data[CONF_MEMORIES]
    ]
    assert len(upgraded) == 3
    assert len(set(upgraded)) == 3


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


# --- bank types and keyword search -----------------------------------------

import asyncio

from ha_assist_memory.const import (
    BANK_TYPE_KNOWLEDGE,
    BANK_TYPE_OPERATIONAL,
    SEARCH_RESULT_LIMIT,
)
from ha_assist_memory.store import bank_type as read_bank_type, search_stores, search_tokens


def test_a_bank_written_before_types_existed_is_operational(bank):
    assert read_bank_type(bank) == BANK_TYPE_OPERATIONAL


def test_an_unreadable_type_falls_back_to_the_behavior_it_has(bank):
    bank.data["bank_type"] = "whatever"
    assert read_bank_type(bank) == BANK_TYPE_OPERATIONAL


def test_the_store_reports_its_bank_type(hass_stub, entry):
    entry.subentries["b1"].data["bank_type"] = BANK_TYPE_KNOWLEDGE
    assert MemoryStore(hass_stub, entry, "b1").bank_type == BANK_TYPE_KNOWLEDGE


def test_type_does_not_change_the_entries_or_the_cap(hass_stub, entry):
    """Retyping is a view change; storage and limits are the same code."""
    entry.subentries["b1"].data["bank_type"] = BANK_TYPE_KNOWLEDGE
    store = MemoryStore(hass_stub, entry, "b1")

    async def write():
        return await store.async_add("A fact kept for lookup")

    written = asyncio.run(write())
    assert store.entries() == [written]
    assert store.rendered() == f"- [{written['id']}] A fact kept for lookup"
    assert store.max_chars == 200


def test_query_words_are_words_and_short_ones_are_dropped():
    assert search_tokens("Garage Door Code") == ["garage", "door", "code"]
    assert search_tokens("nightstands, plural!") == ["nightstands", "plural"]
    assert search_tokens("a b it ok") == ["it", "ok"]
    assert search_tokens("!! ??") == []
    assert search_tokens("garage garage door") == ["garage", "door"]


def test_search_needs_an_actual_word_to_be_useful(store):
    async def write():
        return await store.async_add("The garage door code is 4 8 2 1")

    written = asyncio.run(write())
    assert search_stores([store], "a b c") == []
    assert [hit["id"] for hit in search_stores([store], "CODE")] == [written["id"]]
    assert search_stores([store], "") == []


def test_search_stops_at_a_few_results(hass_stub, entry):
    entry.subentries["b1"].data["bank_type"] = BANK_TYPE_KNOWLEDGE
    store = MemoryStore(hass_stub, entry, "b1")

    async def write():
        for index in range(8):
            await store.async_add(f"paper mill note number {index}")

    asyncio.run(write())
    hits = search_stores([store], "paper mill", limit=SEARCH_RESULT_LIMIT)
    assert len(hits) == SEARCH_RESULT_LIMIT
    assert all(hit["matches"] >= 2 for hit in hits)
    assert [hit["matches"] for hit in hits] == sorted(
        (hit["matches"] for hit in hits), reverse=True
    )


def test_search_results_carry_the_bank_they_came_from(hass_stub, entry):
    entry.subentries["b1"].title = "janet"
    entry.subentries["b1"].data["bank_type"] = BANK_TYPE_KNOWLEDGE
    entry.subentries["b2"] = make_bank("b2", "rid-2", "household", cap=200)
    janet = MemoryStore(hass_stub, entry, "b1")
    household = MemoryStore(hass_stub, entry, "b2")

    async def write():
        await janet.async_add("gate code rotates monthly")
        await household.async_add("gate code is at the shed")

    asyncio.run(write())
    hits = search_stores([janet, household], "gate code")
    assert [(hit["bank"], hit["matches"]) for hit in hits] == [("janet", 2), ("household", 2)]


# --- moving an entry between banks ------------------------------------------

@pytest.fixture
def pair(hass_stub):
    """Two banks of one config entry, which is what a move needs."""
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-j", "janet", cap=200),
            "b2": make_bank("b2", "rid-j", "household", cap=200),
        }
    )
    return [MemoryStore(hass_stub, entry, "b1"), MemoryStore(hass_stub, entry, "b2")]


async def test_move_carries_the_id_and_empties_the_source(pair):
    source, destination = pair
    written = await source.async_add("The garage door code is 4 8 2 1")

    from_bank, moved = await move_entry(pair, written[ENTRY_ID], destination)
    assert from_bank == "janet"
    assert moved[ENTRY_ID] == written[ENTRY_ID]
    assert moved[ENTRY_TEXT] == "The garage door code is 4 8 2 1"
    assert source.entries() == []
    assert [memory[ENTRY_ID] for memory in destination.entries()] == [written[ENTRY_ID]]


async def test_move_keeps_the_creation_date_and_marks_the_move(pair):
    source, destination = pair
    written = await source.async_add("A fact with history")
    _from, moved = await move_entry(pair, written[ENTRY_ID], destination)
    assert moved[ENTRY_CREATED] == written[ENTRY_CREATED]
    assert moved[ENTRY_UPDATED] != written[ENTRY_UPDATED]


async def test_a_move_never_leaves_the_id_in_two_banks(pair):
    source, destination = pair
    written = await source.async_add("Move me once")
    await move_entry(pair, written[ENTRY_ID], destination)
    assert sum(len(store.entries()) for store in pair) == 1


async def test_a_move_into_a_full_bank_leaves_the_fact_where_it_was(pair):
    source, destination = pair
    await destination.async_add("z" * 195)
    written = await source.async_add("one fact too many for the destination")

    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await move_entry(pair, written[ENTRY_ID], destination)
    assert [memory[ENTRY_ID] for memory in source.entries()] == [written[ENTRY_ID]]
    assert len(destination.entries()) == 1


async def test_moving_an_entry_that_is_already_there_is_refused(pair):
    source, _destination = pair
    written = await source.async_add("Only in janet")
    with pytest.raises(MemoryStoreError, match="already in 'janet'"):
        await move_entry([source], written[ENTRY_ID], source)


async def test_moving_an_unknown_id_is_refused(pair):
    with pytest.raises(MemoryStoreError, match="No memory entry with id"):
        await move_entry(pair, "zzzzzz", pair[1])


async def test_a_move_reports_both_banks_to_the_event_bus(pair, hass_stub):
    source, destination = pair
    await source.async_add("A fact that travels")
    hass_stub.events.clear()
    await move_entry(pair, source.entries()[0][ENTRY_ID], destination)
    # The event carries bank ids, not titles: consumers track banks by id.
    banks = {
        event[1]["bank"] for event in hass_stub.events if event[0] == EVENT_MEMORY_UPDATED
    }
    assert banks == {"b1", "b2"}


def test_a_bank_with_no_description_reads_as_an_empty_one():
    assert bank_description(make_bank("b1")) == ""


def test_a_description_is_flattened_to_one_line():
    """It is shown inline in a prompt, so paragraphs typed into the dialog must
    not arrive as a block of text."""
    bank = make_bank("b1", description="  Household run\n  and its  members  ")
    assert bank_description(bank) == "Household run and its members"
