"""Tests for the split LLM API surface (prompt instance + write instance)."""

from types import SimpleNamespace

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
def prompt_api(hass_stub, store, entry):
    return MemoryAPI(
        hass=hass_stub,
        id="memory_janet",
        name="janet",
        store=store,
        entry=entry,
        provide_prompt=True,
        provide_tools=False,
    )


@pytest.fixture
def write_api(hass_stub, store, entry):
    return MemoryAPI(
        hass=hass_stub,
        id="memory_janet_write",
        name="janet",
        store=store,
        entry=entry,
        provide_prompt=False,
        provide_tools=True,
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


def test_display_names_are_clear(prompt_api, write_api):
    assert prompt_api.name == "Memory (janet)"
    assert write_api.name == "Memory write (janet)"


def test_agent_slug_derives_from_entity_id():
    assert agent_slug("conversation.janet") == "janet"
    assert agent_slug("conversation.foo") == "foo"


async def test_empty_memory_injects_nothing(prompt_api, llm_context):
    instance = await prompt_api.async_get_api_instance(llm_context)
    assert instance.api_prompt == ""


async def test_memory_is_injected_with_usage(prompt_api, store, llm_context):
    fact = "Tony prefers concise replies."
    await store.async_add(fact)
    instance = await prompt_api.async_get_api_instance(llm_context)
    assert fact in instance.api_prompt
    assert f"[Memory usage: {len(fact)}/5000 characters]" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_prompt_instance_has_no_tools(prompt_api, llm_context):
    instance = await prompt_api.async_get_api_instance(llm_context)
    assert instance.tools == []


async def test_write_instance_has_tools_but_no_prompt(write_api, store, llm_context):
    await store.async_add("something known")
    instance = await write_api.async_get_api_instance(llm_context)
    assert instance.api_prompt == ""
    names = {tool.name for tool in instance.tools}
    assert names == {"memory_add", "memory_replace", "memory_remove"}


async def test_instances_share_one_file(prompt_api, write_api, store, llm_context):
    result = await write_api.async_get_api_instance(llm_context)
    add_tool = next(t for t in result.tools if t.name == "memory_add")
    await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "wired fact"}),
        llm_context,
    )
    prompt_instance = await prompt_api.async_get_api_instance(llm_context)
    assert "wired fact" in prompt_instance.api_prompt


async def test_options_override_cap_and_sync_store(prompt_api, store, entry, llm_context):
    entry.options[CONF_MAX_CHARS] = 1200
    await prompt_api.async_get_api_instance(llm_context)
    assert store.max_chars == 1200
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("q" * 1300)
