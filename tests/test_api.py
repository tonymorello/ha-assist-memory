"""Tests for the LLM API surface (single memory instance: prompt + tools)."""

import pytest

from ha_assist_memory.const import CONF_MAX_CHARS
from ha_assist_memory.llm_api import MemoryAPI, agent_slug
from ha_assist_memory.store import MemoryStore, MemoryStoreError

from homeassistant.helpers import llm


class FakeEntry:
    def __init__(self, data, options=None):
        self.data = data
        self.options = options or {}


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "memory" / "janet" / "MEMORY.md", max_chars=5000)


@pytest.fixture
def entry():
    return FakeEntry(data={CONF_MAX_CHARS: 5000})


@pytest.fixture
def api(hass_stub, store, entry):
    return MemoryAPI(
        hass=hass_stub,
        id="memory_janet",
        name="janet",
        store=store,
        entry=entry,
    )


@pytest.fixture
def llm_context():
    return llm.LLMContext(
        platform="test",
        context=None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


def test_display_name_is_agent_named(api):
    assert api.name == "Memory (janet)"


def test_agent_slug_derives_from_entity_id():
    assert agent_slug("conversation.janet") == "janet"
    assert agent_slug("conversation.foo") == "foo"


async def test_empty_memory_injects_nothing_but_offers_tools(api, llm_context):
    instance = await api.async_get_api_instance(llm_context)
    assert instance.api_prompt == ""
    names = {tool.name for tool in instance.tools}
    assert names == {"memory_add", "memory_replace", "memory_remove"}


async def test_memory_is_injected_with_usage(api, store, llm_context):
    fact = "Tony prefers concise replies."
    await store.async_add(fact)
    instance = await api.async_get_api_instance(llm_context)
    assert fact in instance.api_prompt
    assert f"[Memory usage: {len(fact)}/5000 characters]" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_tool_write_flows_into_next_injection(api, llm_context):
    instance = await api.async_get_api_instance(llm_context)
    add_tool = next(t for t in instance.tools if t.name == "memory_add")
    await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "wired fact"}),
        llm_context,
    )
    second = await api.async_get_api_instance(llm_context)
    assert "wired fact" in second.api_prompt


async def test_options_override_cap_and_sync_store(api, store, entry, llm_context):
    entry.options[CONF_MAX_CHARS] = 1200
    await api.async_get_api_instance(llm_context)
    assert store.max_chars == 1200
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("q" * 1300)
