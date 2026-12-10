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
    assert result.data["usage"] == "31/100 characters used in 'janet'."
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
