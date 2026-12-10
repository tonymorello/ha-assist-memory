"""Tests for the memory write tools: named banks and id-addressed entries."""

import re

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory.memory_tools import memory_tools
from ha_assist_memory.store import MemoryStore

from homeassistant.helpers import llm


@pytest.fixture
def entry(hass_stub):
    return FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-j", "janet", cap=100),
            "b2": make_bank("b2", "rid-j", "household", cap=100),
        }
    )


@pytest.fixture
def stores(hass_stub, entry):
    """One agent holding two banks."""
    return [MemoryStore(hass_stub, entry, "b1"), MemoryStore(hass_stub, entry, "b2")]


@pytest.fixture
def tools(stores):
    return memory_tools(stores)


@pytest.fixture
def tool_input():
    def make(name, args):
        return llm.ToolInput(tool_name=name, tool_args=args)

    return make


@pytest.fixture
def llm_context():
    return llm.LLMContext(
        platform="test",
        context=None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


def tool(names, name):
    return next(t for t in names if t.name == name)


async def test_add_requires_a_bank_and_reports_the_new_id(
    tools, tool_input, llm_context, stores
):
    add = tool(tools, "memory_add")
    result = await add.async_call(
        None,
        tool_input(
            "memory_add", {"content": "house rule: lights off after 10", "bank": "janet"}
        ),
        llm_context,
    )
    assert result.error is False
    new_id = result.data["id"]
    assert re.fullmatch(r"[2-9a-z]{6}", new_id), new_id
    assert result.data["usage"] == "'janet': 1 entry, 31 of 100 characters used."
    assert stores[0].entries()[0]["text"] == "house rule: lights off after 10"
    assert stores[1].entries() == []


async def test_bank_name_is_matched_case_insensitively(
    tools, tool_input, llm_context, stores
):
    result = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "a fact", "bank": "HouseHold"}),
        llm_context,
    )
    assert result.error is False
    assert stores[1].entries()[0]["text"] == "a fact"


async def test_unknown_bank_names_the_ones_this_agent_has(
    tools, tool_input, llm_context
):
    result = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "a fact", "bank": "garden"}),
        llm_context,
    )
    assert result.error is True
    assert "No memory bank named 'garden'" in result.data["message"]
    assert "'janet'" in result.data["message"] and "'household'" in result.data["message"]


async def test_duplicate_bank_names_are_refused_not_guessed(
    hass_stub, tool_input, llm_context
):
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-j", "notes", cap=100),
            "b2": make_bank("b2", "rid-j", "Notes", cap=100),
        }
    )
    tools = memory_tools(
        [MemoryStore(hass_stub, entry, "b1"), MemoryStore(hass_stub, entry, "b2")]
    )
    result = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "a fact", "bank": "notes"}),
        llm_context,
    )
    assert result.error is True
    assert "rename" in result.data["message"]


async def test_add_over_cap_returns_the_consolidation_hint(
    tools, tool_input, llm_context
):
    result = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "x" * 120, "bank": "janet"}),
        llm_context,
    )
    assert result.error is True
    assert "Memory is full" in result.data["message"]


async def test_update_and_remove_find_the_right_bank(
    tools, tool_input, llm_context, stores
):
    personal = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "wake word is Janet", "bank": "janet"}),
        llm_context,
    )
    shared = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "bins go out Wednesday", "bank": "household"},),
        llm_context,
    )
    # The two banks share one id space, so these ids differ.
    assert personal.data["id"] != shared.data["id"]

    # The id alone is enough to find the entry in the second bank.
    updated = await tool(tools, "memory_update").async_call(
        None,
        tool_input(
            "memory_update",
            {"entry_id": shared.data["id"], "text": "bins go out Thursday"},
        ),
        llm_context,
    )
    assert updated.error is False
    assert stores[1].entries()[0]["text"] == "bins go out Thursday"
    assert stores[0].entries()[0]["text"] == "wake word is Janet"

    removed = await tool(tools, "memory_remove").async_call(
        None,
        tool_input("memory_remove", {"entry_id": personal.data["id"]}),
        llm_context,
    )
    assert removed.error is False
    assert stores[0].entries() == []
    # The other bank keeps its own entry, untouched by a write addressed to m1.
    assert len(stores[1].entries()) == 1


async def test_unknown_entry_id_lists_what_exists(tools, tool_input, llm_context, stores):
    known = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "a known fact", "bank": "janet"}),
        llm_context,
    )
    result = await tool(tools, "memory_update").async_call(
        None,
        tool_input("memory_update", {"entry_id": "zzzzzz", "text": "anything"}),
        llm_context,
    )
    assert result.error is True
    # The agent is told what exists rather than left to guess again.
    assert f"Known entries: {known.data['id']}" in result.data["message"]


async def test_no_bank_at_all_explains_itself(hass_stub, tool_input, llm_context):
    tools = memory_tools([])
    for name, args in (
        ("memory_add", {"content": "x", "bank": "janet"}),
        ("memory_update", {"entry_id": "m1", "text": "x"}),
        ("memory_remove", {"entry_id": "m1"}),
    ):
        result = await tool(tools, name).async_call(
            None, tool_input(name, args), llm_context
        )
        assert result.error is True
        assert "No memory bank is assigned" in result.data["message"]


# --- memory_search ---------------------------------------------------------

async def test_search_returns_ids_the_write_tools_accept(
    tools, tool_input, llm_context, stores
):
    await stores[0].async_add("The garage door code is 4 8 2 1")
    await stores[1].async_add("The gate code changes monthly")

    result = await tool(tools, "memory_search").async_call(
        None, tool_input("memory_search", {"query": "garage door"}), llm_context
    )
    assert result.error is False
    assert result.data["match_count"] == 1
    hit = result.data["entries"][0]
    assert hit["bank"] == "janet"
    assert hit["text"] == "The garage door code is 4 8 2 1"

    # The id it hands back is the id the other tools take.
    removed = await tool(tools, "memory_remove").async_call(
        None, tool_input("memory_remove", {"entry_id": hit["id"]}), llm_context
    )
    assert removed.error is False
    assert stores[0].entries() == []


async def test_search_can_be_scoped_to_one_bank(tools, tool_input, llm_context, stores):
    await stores[0].async_add("garage door code in janet")
    await stores[1].async_add("garage door code in household")

    result = await tool(tools, "memory_search").async_call(
        None,
        tool_input("memory_search", {"query": "garage door", "bank": "household"}),
        llm_context,
    )
    assert [e["bank"] for e in result.data["entries"]] == ["household"]


async def test_search_with_no_match_is_an_answer_not_an_error(
    tools, tool_input, llm_context, stores
):
    await stores[0].async_add("The wake word is Janet")
    result = await tool(tools, "memory_search").async_call(
        None, tool_input("memory_search", {"query": "subwoofer"}), llm_context
    )
    assert result.error is False
    assert result.data["match_count"] == 0
    assert "No memory entry matched" in result.data["message"]


async def test_search_names_the_banks_when_the_bank_argument_is_wrong(
    tools, tool_input, llm_context
):
    result = await tool(tools, "memory_search").async_call(
        None, tool_input("memory_search", {"query": "anything", "bank": "nobody"}), llm_context
    )
    assert result.error is True
    assert "No memory bank named" in result.data["message"]
    assert "'janet'" in result.data["message"] and "'household'" in result.data["message"]


def test_search_is_marked_read_only(tools):
    search = tool(tools, "memory_search")
    assert search.annotations.read_only is True
    assert search.annotations.destructive is False
    assert search.annotations.idempotent is True


async def test_a_knowledge_bank_is_written_to_and_searched_like_any_other(
    tools, tool_input, llm_context, stores, entry
):
    """Type is not a write restriction: knowledge banks accept facts, and the
    only difference is that they are read through search."""
    entry.subentries["b2"].data["bank_type"] = "knowledge"
    written = await tool(tools, "memory_add").async_call(
        None,
        tool_input("memory_add", {"content": "the mill's tonnage report is weekly", "bank": "household"}),
        llm_context,
    )
    assert written.error is False

    found = await tool(tools, "memory_search").async_call(
        None, tool_input("memory_search", {"query": "tonnage weekly"}), llm_context
    )
    assert [e["id"] for e in found.data["entries"]] == [written.data["id"]]


# --- memory_list -----------------------------------------------------------

async def test_list_returns_every_entry_of_one_bank(tools, tool_input, llm_context, stores):
    """A knowledge bank is invisible in the prompt, so this is how it is
    reviewed before being tidied."""
    first = await stores[0].async_add("The water filter is changed every six months")
    second = await stores[0].async_add("The spare keys are in the third drawer")

    result = await tool(tools, "memory_list").async_call(
        None, tool_input("memory_list", {"bank": "janet"}), llm_context
    )
    assert result.error is False
    assert result.data["entry_count"] == 2
    # Both numbers, named: entry_count is entries, usage is characters. A bare
    # count beside "86/5000 characters used" is how Janet reported "1 of 5000
    # characters" for a single entry.
    assert result.data["usage"].startswith("'janet': 2 entries, ")
    assert result.data["usage"].endswith(" of 100 characters used.")
    assert [entry["bank"] for entry in result.data["entries"]] == ["janet", "janet"]
    assert [entry["id"] for entry in result.data["entries"]] == [first["id"], second["id"]]
    assert [entry["text"] for entry in result.data["entries"]] == [
        "The water filter is changed every six months",
        "The spare keys are in the third drawer",
    ]


async def test_list_without_a_bank_covers_all_of_them(
    tools, tool_input, llm_context, stores
):
    await stores[0].async_add("in janet")
    await stores[1].async_add("in household")

    result = await tool(tools, "memory_list").async_call(
        None, tool_input("memory_list", {}), llm_context
    )
    assert [entry["bank"] for entry in result.data["entries"]] == [
        "janet",
        "household",
    ]
    assert result.data["entry_count"] == 2


async def test_list_is_read_only(tools):
    listed = tool(tools, "memory_list")
    assert listed.annotations.read_only is True
    assert listed.annotations.destructive is False


async def test_list_names_the_banks_when_the_bank_argument_is_wrong(
    tools, tool_input, llm_context
):
    result = await tool(tools, "memory_list").async_call(
        None, tool_input("memory_list", {"bank": "nobody"}), llm_context
    )
    assert result.error is True
    assert "No memory bank named" in result.data["message"]


# --- memory_move -----------------------------------------------------------

async def test_move_keeps_the_id_and_empties_the_source(
    tools, tool_input, llm_context, stores
):
    written = await stores[0].async_add("The gate code changes monthly")

    result = await tool(tools, "memory_move").async_call(
        None,
        tool_input("memory_move", {"entry_id": written["id"], "bank": "household"}),
        llm_context,
    )
    assert result.error is False
    assert set(result.data) == {"result", "id", "from", "to", "usage"}
    assert result.data["result"] == "moved"
    assert result.data["id"] == written["id"]
    assert result.data["from"] == "janet"
    assert result.data["to"] == "household"
    assert "'household'" in result.data["usage"]
    assert stores[0].entries() == []
    assert stores[1].entries()[0]["id"] == written["id"]


async def test_move_to_the_bank_it_is_already_in_is_refused(
    tools, tool_input, llm_context, stores
):
    written = await stores[0].async_add("Already where it belongs")
    result = await tool(tools, "memory_move").async_call(
        None,
        tool_input("memory_move", {"entry_id": written["id"], "bank": "janet"}),
        llm_context,
    )
    assert result.error is True
    assert "already in" in result.data["message"]
    assert stores[0].entries()[0]["id"] == written["id"]


async def test_move_of_an_unknown_id_lists_what_is_known(
    tools, tool_input, llm_context, stores
):
    result = await tool(tools, "memory_move").async_call(
        None, tool_input("memory_move", {"entry_id": "zzzzzz", "bank": "household"}),
        llm_context,
    )
    assert result.error is True
    assert "No memory entry with id 'zzzzzz'" in result.data["message"]


async def test_move_respects_the_destination_and_leaves_the_source_whole(
    tools, tool_input, llm_context, stores
):
    await stores[1].async_add("z" * 95)
    written = await stores[0].async_add("far too long for the destination bank")

    result = await tool(tools, "memory_move").async_call(
        None,
        tool_input("memory_move", {"entry_id": written["id"], "bank": "household"}),
        llm_context,
    )
    assert result.error is True
    assert "Memory is full" in result.data["message"]
    # The fact stays where it was: a failed move is not a lost fact.
    assert stores[0].entries()[0]["id"] == written["id"]
    assert len(stores[1].entries()) == 1


async def test_listing_an_empty_bank_counts_entries_not_characters(
    tools, tool_input, llm_context, stores
):
    """An empty bank must read as empty, not as "0 of 5000 characters used" with
    a lone number next to it: Janet reported a one-entry bank as "1 of 5000
    characters used" because the entry count and the character count were both
    bare numbers."""
    result = await tool(tools, "memory_list").async_call(
        None, tool_input("memory_list", {"bank": "household"}), llm_context
    )
    assert result.error is False
    assert result.data["entry_count"] == 0
    assert result.data["usage"] == "'household': 0 entries, 0 of 100 characters used."
