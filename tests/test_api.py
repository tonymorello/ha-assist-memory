"""Tests for the Memory Management API: banks bound by registry id, several
banks merged into one prompt, each with its own cap."""

import dataclasses
from types import SimpleNamespace

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory import MemoryManager, bank_options, entry_options
from ha_assist_memory.const import CONF_MAX_CHARS, CONF_MEMORIES
from ha_assist_memory.llm_api import MemoryAPI

from homeassistant.helpers import llm


@pytest.fixture
def entry():
    return FakeEntry(
        subentries={
            # Janet deliberately holds two banks: a personal one and a shared one.
            "b1": make_bank("b1", "rid-janet", "janet", cap=5000),
            "b2": make_bank("b2", "rid-janet", "household", cap=400),
            "b3": make_bank("b3", "rid-sylph", "sylph", cap=5000),
        },
    )


@pytest.fixture
def manager(hass_stub, entry):
    mgr = MemoryManager(hass_stub, entry)
    # Janet's entity id changes freely; her registry id never does.
    registry = {
        "conversation.janet_conversation_agent": SimpleNamespace(id="rid-janet"),
        "conversation.janet_renamed_after_ui_edit": SimpleNamespace(id="rid-janet"),
        "conversation.sylph_agent": SimpleNamespace(id="rid-sylph"),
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


def llm_context(platform="conversation.janet_conversation_agent", agent_id=None):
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


def tool(tools, name):
    return next(t for t in tools if t.name == name)


def test_api_identity(api):
    assert api.id == "memory"
    assert api.name == "Memory Management"


def test_call_resolves_every_assigned_bank(manager):
    stores = manager.stores_for_call("conversation.janet_conversation_agent")
    assert [store.bank_id for store in stores] == ["b1", "b2"]


def test_agent_rename_never_breaks_the_banks(manager):
    stores = manager.stores_for_call("conversation.janet_renamed_after_ui_edit")
    assert [store.bank_id for store in stores] == ["b1", "b2"]


def test_unbound_agents_have_no_memory(manager):
    assert manager.stores_for_call("conversation.some_other_agent") == []
    assert manager.stores_for_call("local_openai_compatible") == []
    assert manager.stores_for_call(None) == []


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
    # integration domain, but agent_id still names her entity, so her banks
    # (registry ids) keep serving her.
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "janet remembers this"
    )
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "janet remembers this" in instance.api_prompt


@NO_AGENT_ID
async def test_agent_id_wins_over_platform(api, manager):
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "janet private"
    )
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
    janet = manager.stores_for_call("conversation.janet_conversation_agent")
    again = manager.stores_for_call("conversation.janet_renamed_after_ui_edit")
    assert [store.bank_id for store in again] == [store.bank_id for store in janet]
    assert all(a is b for a, b in zip(again, janet))
    assert manager.store_for_bank("b1") is janet[0]


def test_prune_stores_drops_deleted_bank(manager):
    manager.stores_for_call("conversation.janet_conversation_agent")
    manager.stores_for_call("conversation.sylph_agent")
    manager._entry.subentries.pop("b1")
    manager.prune_stores()
    assert "b1" not in manager._stores
    assert "b3" in manager._stores


async def test_no_bank_gets_no_prompt_and_explains_tools(api):
    instance = await api.async_get_api_instance(llm_context("conversation.unbound"))
    assert instance.api_prompt == ""
    result = await tool(instance.tools, "memory_add").async_call(
        None,
        llm.ToolInput(tool_name="memory_add", tool_args={"content": "x", "bank": "janet"}),
        llm_context("conversation.unbound"),
    )
    assert result.error is True
    assert "No memory bank is assigned" in result.data["message"]


async def test_assigned_banks_are_injected_as_labelled_sections(api, manager):
    janet, household = manager.stores_for_call("conversation.janet_conversation_agent")
    personal = await janet.async_add("Tony prefers concise replies.")
    shared = await household.async_add("Recycling goes out on Tuesday.")

    instance = await api.async_get_api_instance(llm_context())
    prompt = instance.api_prompt
    assert "# Long-term memory" in prompt
    # Each bank is named and addressed by id, so writes can be precise.
    assert "## Bank: janet" in prompt
    assert f"- [{personal['id']}] Tony prefers concise replies." in prompt
    assert "## Bank: household" in prompt
    assert f"- [{shared['id']}] Recycling goes out on Tuesday." in prompt
    assert "[Usage: 29/5000 characters]" in prompt
    assert f"[Usage: {len(shared['text'])}/400 characters]" in prompt


async def test_banks_of_other_agents_do_not_bleed_over(api, manager):
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "janet knows this"
    )
    instance = await api.async_get_api_instance(llm_context("conversation.sylph_agent"))
    assert "janet knows this" not in instance.api_prompt


async def test_tool_write_flows_into_next_injection(api):
    instance = await api.async_get_api_instance(llm_context())
    added = await tool(instance.tools, "memory_add").async_call(
        None,
        llm.ToolInput(
            tool_name="memory_add", tool_args={"content": "wired fact", "bank": "janet"}
        ),
        llm_context(),
    )
    second = await api.async_get_api_instance(llm_context())
    assert f"- [{added.data['id']}] wired fact" in second.api_prompt


async def test_each_bank_keeps_its_own_cap(api, manager, entry):
    janet, household = manager.stores_for_call("conversation.janet_conversation_agent")
    assert janet.max_chars == 5000
    assert household.max_chars == 400

    await household.async_add("z" * 395)
    with pytest.raises(Exception, match="Memory is full"):
        await household.async_add("one more fact")
    # Janet's larger budget is unaffected by her other bank.
    await janet.async_add("x" * 400)


async def test_empty_banks_are_named_and_explained(api):
    # Banks that exist but hold nothing still need to introduce themselves,
    # or the write tools arrive with no context for why they exist.
    instance = await api.async_get_api_instance(llm_context())
    assert "# Long-term memory" in instance.api_prompt
    assert "janet" in instance.api_prompt and "household" in instance.api_prompt
    assert "empty" in instance.api_prompt
    assert "memory_add" in instance.api_prompt


async def test_a_bank_with_content_does_not_claim_to_be_empty(api, manager):
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "something known"
    )
    instance = await api.async_get_api_instance(llm_context())
    assert "are empty" not in instance.api_prompt


def test_store_for_bank_resolves(manager):
    assert manager.store_for_bank("b1").bank_id == "b1"


def test_store_for_bank_rejects_unknown(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        manager.store_for_bank("nope")


def test_bank_options_lists_live_banks(manager):
    options = bank_options(manager._entry)
    assert {o["value"]: o["label"] for o in options} == {
        "b1": "janet",
        "b2": "household",
        "b3": "sylph",
    }


async def test_set_service_writes_entries_to_the_named_bank(manager, entry):
    await manager.handle_set(
        SimpleNamespace(data={"memory_bank_id": "b3", "content": "one fact\nsecond fact"})
    )
    memories = entry.subentries["b3"].data[CONF_MEMORIES]
    assert [memory["text"] for memory in memories] == ["one fact", "second fact"]


async def test_set_service_respects_the_bank_cap(manager, entry):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Memory is full"):
        await manager.handle_set(
            SimpleNamespace(data={"memory_bank_id": "b2", "content": "y" * 500})
        )


async def test_service_rejects_unknown_bank(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank"):
        await manager.handle_set(SimpleNamespace(data={"memory_bank_id": "nope", "content": "x"}))


async def test_deleting_a_bank_deletes_its_memory(manager, entry):
    janet, household = manager.stores_for_call("conversation.janet_conversation_agent")
    await janet.async_add("fact to forget")
    await household.async_add("still here")
    # UI delete removes the subentry; its memories go with it.
    entry.subentries.pop("b1")
    assert [store.bank_id for store in manager.stores_for_call("conversation.janet_conversation_agent")] == ["b2"]
    instance = await api_of(manager).async_get_api_instance(llm_context())
    assert "fact to forget" not in instance.api_prompt
    assert "still here" in instance.api_prompt


def api_of(manager):
    return MemoryAPI(None, manager)
