"""Tests for the memory write tools."""

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory.memory_tools import memory_tools
from ha_assist_memory.store import MemoryStore

from homeassistant.helpers import llm


@pytest.fixture
def store(hass_stub):
    entry = FakeEntry(subentries={"b1": make_bank("b1")})
    return MemoryStore(hass_stub, entry, "b1", lambda: 100)


@pytest.fixture
def tools(store):
    return memory_tools(store)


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


async def test_memory_add_succeeds_and_reports_usage(tools, tool_input, llm_context, store):
    add = tools[0]
    result = await add.async_call(None, tool_input("memory_add", {"content": "house rule: lights off after 10"}), llm_context)
    assert result.error is False
    assert result.data["result"] == "ok"
    assert result.data["usage"].endswith("/100 characters")
    assert "house rule" in await store.async_read()


async def test_memory_add_over_cap_returns_error(tools, tool_input, llm_context, store):
    result = await tools[0].async_call(None, tool_input("memory_add", {"content": "x" * 120}), llm_context)
    assert result.error is True
    assert "Memory is full" in result.data["message"]


async def test_memory_replace_roundtrip(tools, tool_input, llm_context, store):
    await tools[0].async_call(None, tool_input("memory_add", {"content": "wake word is Janet"}), llm_context)
    result = await tools[1].async_call(
        None,
        tool_input("memory_replace", {"old_text": "Janet", "new_text": "Jarvis"}),
        llm_context,
    )
    assert result.error is False
    assert "Jarvis" in await store.async_read()


async def test_memory_remove_roundtrip(tools, tool_input, llm_context, store):
    await tools[0].async_call(None, tool_input("memory_add", {"content": "temp note"}), llm_context)
    result = await tools[2].async_call(None, tool_input("memory_remove", {"old_text": "temp note"}), llm_context)
    assert result.error is False
    assert await store.async_read() == ""


async def test_replace_missing_target_returns_tool_error(tools, tool_input, llm_context):
    result = await tools[1].async_call(
        None,
        tool_input("memory_replace", {"old_text": "nothing here", "new_text": "x"}),
        llm_context,
    )
    assert result.error is True
    assert "not found" in result.data["message"]
