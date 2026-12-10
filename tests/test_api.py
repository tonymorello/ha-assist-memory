"""Tests for the single Memory Management API (per-platform scoping)."""

from types import SimpleNamespace

import pytest

from ha_assist_memory.const import CONF_MAX_CHARS
from ha_assist_memory.llm_api import MemoryAPI
from ha_assist_memory.store import MemoryStoreError

from homeassistant.helpers import llm


class FakeEntry:
    def __init__(self, data, options=None):
        self.data = data
        self.options = options or {}


@pytest.fixture
def hass_config(tmp_path):
    return SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        bus=SimpleNamespace(async_fire=lambda *args: None),
    )


@pytest.fixture
def entry():
    return FakeEntry(data={CONF_MAX_CHARS: 5000})


@pytest.fixture
def manager(hass_config, entry):
    from ha_assist_memory import MemoryManager

    return MemoryManager(hass_config, entry)


@pytest.fixture
def api(hass_config, manager, entry):
    return MemoryAPI(hass_config, manager, entry)


def llm_context(platform="local_openai_compatible"):
    return llm.LLMContext(
        platform=platform,
        context=None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


def test_api_identity(api):
    assert api.id == "memory"
    assert api.name == "Memory Management"


def test_store_is_created_per_platform_keyed_by_name(manager, tmp_path):
    store = manager.store_for("janet_voice", 5000)
    assert store.path == tmp_path / "memory" / "janet_voice" / "MEMORY.md"
    # same platform returns the same store object
    assert manager.store_for("janet_voice", 5000) is store


def test_conversation_entities_scope_by_entity_tail_without_registry(manager, tmp_path):
    # Stub hass has no entity registry: fallback is the entity id tail.
    store = manager.store_for("conversation.janet_agent", 5000)
    assert store.path == tmp_path / "memory" / "janet_agent" / "MEMORY.md"


def test_conversation_tail_boilerplate_is_stripped(manager, tmp_path):
    # "conversation.janet_conversation_agent" is the agent, period.
    store = manager.store_for("conversation.janet_conversation_agent", 5000)
    assert store.path == tmp_path / "memory" / "janet" / "MEMORY.md"


def test_scope_name_strips_provider_boilerplate_from_titles():
    from ha_assist_memory import scope_name_from

    assert scope_name_from("Janet Conversation Agent") == "janet"
    assert scope_name_from("Sylph conversation agent") == "sylph"
    assert scope_name_from("janet_conversation_agent") == "janet"
    assert scope_name_from("Janet") == "janet"
    # Only the trailing boilerplate phrase is stripped, never mid-title.
    assert scope_name_from("Janet Conversation Agent Override") == (
        "janet_conversation_agent_override"
    )


def test_unknown_platform_gets_its_own_store(manager):
    store = manager.store_for(None, 5000)
    assert store.path.parent.name == "unknown_agent"


async def test_empty_memory_injects_nothing_but_offers_tools(api):
    instance = await api.async_get_api_instance(llm_context())
    assert instance.api_prompt == ""
    names = {tool.name for tool in instance.tools}
    assert names == {"memory_add", "memory_replace", "memory_remove"}


async def test_memory_is_injected_with_usage(api, manager):
    fact = "Tony prefers concise replies."
    store = manager.store_for("local_openai_compatible", 5000)
    await store.async_add(fact)
    instance = await api.async_get_api_instance(llm_context())
    assert fact in instance.api_prompt
    assert f"[Memory usage: {len(fact)}/5000 characters]" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_platforms_do_not_bleed_over(api, manager):
    store_a = manager.store_for("local_openai_compatible", 5000)
    await store_a.async_add("janet knows this")
    instance_b = await api.async_get_api_instance(llm_context("hermes_conversation"))
    assert instance_b.api_prompt == ""


async def test_tool_write_flows_into_next_injection(api):
    instance = await api.async_get_api_instance(llm_context())
    add_tool = next(t for t in instance.tools if t.name == "memory_add")
    await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "wired fact"}),
        llm_context(),
    )
    second = await api.async_get_api_instance(llm_context())
    assert "wired fact" in second.api_prompt


async def test_options_override_cap_and_sync_store(api, manager, entry):
    entry.options[CONF_MAX_CHARS] = 1200
    await api.async_get_api_instance(llm_context())
    store = manager.store_for("local_openai_compatible", 1200)
    assert store.max_chars == 1200
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("q" * 1300)


async def test_clear_empties_scope(api, manager):
    instance = await api.async_get_api_instance(llm_context())
    add_tool = next(t for t in instance.tools if t.name == "memory_add")
    await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "durable fact"}),
        llm_context(),
    )
    await manager.async_clear("local_openai_compatible")
    second = await api.async_get_api_instance(llm_context())
    assert second.api_prompt == ""
