"""Tests for the Memory Management API (banks bound by registry id,
content stored in the subentry itself)."""

from types import SimpleNamespace

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory import MemoryManager
from ha_assist_memory.const import (
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONTENT_FIELD,
)
from ha_assist_memory.llm_api import MemoryAPI
from ha_assist_memory.store import MemoryStoreError

from homeassistant.helpers import llm


@pytest.fixture
def entry():
    return FakeEntry(
        data={CONF_MAX_CHARS: 5000},
        subentries={
            "b1": make_bank("b1", "rid-janet", "janet"),
            "b2": make_bank("b2", "rid-sylph", "sylph"),
        },
    )


@pytest.fixture
def manager(hass_stub, entry):
    mgr = MemoryManager(hass_stub, entry)
    # Janet entity id changes freely; her registry id never does. Bank
    # entities resolve the same way services will resolve them.
    registry = {
        "conversation.janet_conversation_agent": SimpleNamespace(id="rid-janet"),
        "conversation.janet_renamed_after_ui_edit": SimpleNamespace(id="rid-janet"),
        "conversation.sylph_agent": SimpleNamespace(id="rid-sylph"),
        "sensor.janet_memory": SimpleNamespace(
            platform="ha_assist_memory", unique_id="entry-1-b1"
        ),
        "sensor.sylph_memory": SimpleNamespace(
            platform="ha_assist_memory", unique_id="entry-1-b2"
        ),
    }
    mgr._registry_entry = registry.get
    return mgr


@pytest.fixture
def api(hass_stub, manager, entry):
    return MemoryAPI(hass_stub, manager, entry)


def llm_context(platform="conversation.janet_conversation_agent"):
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


def test_call_resolves_to_assigned_bank(manager):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    assert store.bank_id == "b1"


def test_agent_rename_never_breaks_the_bank(manager):
    # Same registry id under a new entity id: same bank, same content.
    store = manager.store_for_call("conversation.janet_renamed_after_ui_edit")
    assert store.bank_id == "b1"


def test_unbound_agents_have_no_memory(manager):
    assert manager.store_for_call("conversation.some_other_agent") is None
    assert manager.store_for_call("local_openai_compatible") is None
    assert manager.store_for_call(None) is None


async def test_no_bank_gets_no_prompt_and_explains_tools(api):
    instance = await api.async_get_api_instance(llm_context("conversation.unbound"))
    assert instance.api_prompt == ""
    add_tool = next(t for t in instance.tools if t.name == "memory_add")
    result = await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "x"}),
        llm_context("conversation.unbound"),
    )
    assert result.error is True
    assert "No memory bank is assigned" in result.data["message"]


async def test_bank_memory_is_injected_with_usage(api, manager):
    fact = "Tony prefers concise replies."
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add(fact)
    instance = await api.async_get_api_instance(llm_context())
    assert fact in instance.api_prompt
    assert f"[Memory usage: {len(fact)}/5000 characters]" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_banks_do_not_bleed_over(api, manager):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("janet knows this")
    instance = await api.async_get_api_instance(llm_context("conversation.sylph_agent"))
    assert instance.api_prompt == ""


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
    store = manager.store_for_call("conversation.janet_conversation_agent")
    assert store.max_chars == 1200
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("q" * 1300)


async def test_clear_empties_bank(api, manager):
    instance = await api.async_get_api_instance(llm_context())
    add_tool = next(t for t in instance.tools if t.name == "memory_add")
    await add_tool.async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "durable fact"}),
        llm_context(),
    )
    await manager.handle_clear(
        SimpleNamespace(data={"entity": "sensor.janet_memory"})
    )
    second = await api.async_get_api_instance(llm_context())
    assert second.api_prompt == ""


async def test_deleting_a_bank_deletes_its_memory(manager):
    await manager.store_for_call("conversation.sylph_agent").async_add("sylph fact")
    await manager.store_for_call("conversation.janet_conversation_agent").async_add(
        "fact to forget"
    )
    # UI delete removes the subentry; the content goes with it.
    manager._entry.subentries.pop("b1")
    assert manager.store_for_call("conversation.janet_conversation_agent") is None
    assert manager.store_for_call("conversation.sylph_agent").bank_id == "b2"


def test_store_for_entity_resolves_bank(manager):
    assert manager.store_for_entity("sensor.janet_memory").bank_id == "b1"
    assert manager.store_for_entity("sensor.sylph_memory").bank_id == "b2"


def test_store_for_entity_rejects_foreign_entity(manager):
    from homeassistant.core import ServiceValidationError

    for bad in ("sensor.someone_elses", "conversation.janet_renamed_after_ui_edit"):
        with pytest.raises(ServiceValidationError, match="Unknown memory bank entity"):
            manager.store_for_entity(bad)


async def test_clear_service_targets_bank_entity(manager, entry):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("x")
    await manager.handle_clear(SimpleNamespace(data={"entity": "sensor.janet_memory"}))
    assert entry.subentries["b1"].data.get(CONTENT_FIELD, "") == ""


async def test_set_service_targets_bank_entity(manager, entry):
    await manager.handle_set(
        SimpleNamespace(
            data={"entity": "sensor.sylph_memory", "content": "one fact\nsecond fact"}
        )
    )
    content = entry.subentries["b2"].data[CONTENT_FIELD]
    assert "one fact" in content and "second fact" in content


async def test_service_rejects_unknown_bank_entity(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank entity"):
        await manager.handle_clear(SimpleNamespace(data={"entity": "sensor.nope"}))
