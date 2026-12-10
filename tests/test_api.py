"""Tests for the Memory Management API (banks bound by registry id,
content stored in the subentry itself)."""

import dataclasses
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
from ha_assist_memory.store import MemoryStoreError, UnboundStore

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
def api(hass_stub, manager):
    return MemoryAPI(hass_stub, manager)


HAS_AGENT_ID = "agent_id" in {f.name for f in dataclasses.fields(llm.LLMContext)}
NO_AGENT_ID = pytest.mark.skipif(
    not HAS_AGENT_ID, reason="LLMContext.agent_id exists from Home Assistant 2026.12"
)


def llm_context(
    platform="conversation.janet_conversation_agent", agent_id=None
):
    kwargs = {
        "platform": platform,
        "context": None,
        "language": "en",
        "assistant": "conversation",
        "device_id": None,
    }
    if HAS_AGENT_ID:
        kwargs["agent_id"] = agent_id
    return llm.LLMContext(**kwargs)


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


@NO_AGENT_ID
def test_caller_identity_prefers_agent_id():
    ctx = llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    assert (
        MemoryManager.caller_identity(ctx) == "conversation.janet_conversation_agent"
    )


def test_core_platform_is_not_an_identity():
    # Core passes the integration domain as platform: that is not an identity,
    # so a caller without agent_id gets no memory rather than a guess.
    assert MemoryManager.caller_identity(llm_context("litellm")) is None


@NO_AGENT_ID
async def test_memory_follows_the_agent_across_integrations(api, manager):
    # Janet moved to a core conversation integration: platform is now the
    # integration domain, but agent_id still names her entity, so the bank
    # (registry id) keeps serving her.
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("janet remembers this")
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "janet remembers this" in instance.api_prompt


@NO_AGENT_ID
async def test_agent_id_wins_over_platform(api, manager):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("janet private")
    instance = await api.async_get_api_instance(
        llm_context(
            "conversation.janet_conversation_agent",
            agent_id="conversation.sylph_agent",
        )
    )
    assert "janet private" not in instance.api_prompt


def test_one_store_per_bank(manager):
    # The store's lock only serialises writes if the same bank gets the same
    # store across turns and service calls.
    janet = manager.store_for_call("conversation.janet_conversation_agent")
    assert manager.store_for_call("conversation.janet_renamed_after_ui_edit") is janet
    assert manager.store_for_bank("b1") is janet


def test_prune_stores_drops_deleted_bank(manager):
    manager.store_for_call("conversation.janet_conversation_agent")
    manager.store_for_call("conversation.sylph_agent")
    manager._entry.subentries.pop("b1")
    manager.prune_stores()
    assert "b1" not in manager._stores
    assert "b2" in manager._stores


async def test_no_bank_gets_no_prompt_and_explains_tools(api):
    instance = await api.async_get_api_instance(llm_context("conversation.unbound"))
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
    assert "janet knows this" not in instance.api_prompt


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
    await manager.store_for_call(
        "conversation.janet_conversation_agent"
    ).async_clear()
    second = await api.async_get_api_instance(llm_context())
    assert "durable fact" not in second.api_prompt


async def test_empty_bank_explains_the_memory_tools(api):
    # A bank that exists but holds nothing still needs to introduce itself,
    # or the write tools arrive with no context for why they exist.
    instance = await api.async_get_api_instance(llm_context())
    assert "memory bank is empty" in instance.api_prompt
    assert "memory_add" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_unbound_agent_gets_no_prompt_at_all(api):
    instance = await api.async_get_api_instance(llm_context("conversation.nobody"))
    assert instance.api_prompt == ""


async def test_unbound_store_is_a_complete_store():
    # The write tools read max_chars on success, so the stand-in must carry
    # the whole store interface rather than only the methods it overrides.
    store = UnboundStore()
    assert store.bank_id is None
    assert store.max_chars == 0
    assert await store.async_read() == ""
    for op in (
        store.async_add("x"),
        store.async_replace("a", "b"),
        store.async_remove("a"),
        store.async_set("x"),
    ):
        with pytest.raises(MemoryStoreError, match="No memory bank is assigned"):
            await op


async def test_usage_line_uses_the_assigned_bank_cap(api, manager, entry):
    entry.options[CONF_MAX_CHARS] = 1500
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("a fact")
    instance = await api.async_get_api_instance(llm_context())
    assert "/1500 characters]" in instance.api_prompt


async def test_deleting_a_bank_deletes_its_memory(manager):
    await manager.store_for_call("conversation.sylph_agent").async_add("sylph fact")
    await manager.store_for_call("conversation.janet_conversation_agent").async_add(
        "fact to forget"
    )
    # UI delete removes the subentry; the content goes with it.
    manager._entry.subentries.pop("b1")
    assert manager.store_for_call("conversation.janet_conversation_agent") is None
    assert manager.store_for_call("conversation.sylph_agent").bank_id == "b2"


def test_bank_options_lists_live_banks(manager):
    from ha_assist_memory import bank_options

    options = bank_options(manager._entry)
    assert {o["value"]: o["label"] for o in options} == {
        "b1": "janet",
        "b2": "sylph",
    }


def test_store_for_bank_resolves(manager):
    assert manager.store_for_bank("b1").bank_id == "b1"


def test_store_for_bank_rejects_unknown(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        manager.store_for_bank("nope")


async def test_set_service_targets_bank_entity(manager, entry):
    await manager.handle_set(
        SimpleNamespace(data={"bank": "b2", "content": "one fact\nsecond fact"})
    )
    content = entry.subentries["b2"].data[CONTENT_FIELD]
    assert "one fact" in content and "second fact" in content


async def test_service_rejects_unknown_bank(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        await manager.handle_set(
            SimpleNamespace(data={"bank": "nope", "content": "x"})
        )
