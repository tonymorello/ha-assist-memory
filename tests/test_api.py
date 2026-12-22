"""Tests for the Memory Management API: banks bound by registry id, several
banks merged into one prompt, each with its own cap."""

import dataclasses
from types import SimpleNamespace

import pytest

from conftest import FakeEntry, make_bank
from ha_assist_memory import MemoryManager, bank_options, entry_options
from ha_assist_memory.const import (
    BANK_TYPE_KNOWLEDGE,
    CONF_AGENT_ENTITY_ID,
    CONF_BOUND_ID,
    CONF_DESCRIPTION,
    CONF_MAX_CHARS,
    CONF_MEMORIES,
)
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
    # Janet's entity id changes freely; her registry id survives renames but
    # NOT a re-registration — delete and re-add mints a new id. The dialog
    # keeps both fields synced; the entity-id match covers re-registration.
    registry = {
        "conversation.janet_conversation_agent": SimpleNamespace(
            id="rid-janet", entity_id="conversation.janet_conversation_agent"
        ),
        "conversation.janet_renamed_after_ui_edit": SimpleNamespace(
            id="rid-janet", entity_id="conversation.janet_renamed_after_ui_edit"
        ),
        "conversation.sylph_agent": SimpleNamespace(
            id="rid-sylph", entity_id="conversation.sylph_agent"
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


def test_a_re_registered_agent_keeps_banks_bound_by_entity_id(hass_stub):
    """The entity was deleted and re-added, minting a new registry id.

    The bank still names the id from its old registration — the exact
    state real storage fell into on 2026-12-19, when the fork moved
    conversation entities to subentry registration and Janet reported
    having no memory bank although one was selected. The entity id the
    dialog stored alongside it still names the same live agent.
    """
    entry = FakeEntry(
        subentries={
            "b1": make_bank(
                "b1",
                data={
                    CONF_BOUND_ID: "rid-old-registration",
                    CONF_AGENT_ENTITY_ID: "conversation.janet_conversation_agent",
                },
            ),
        },
    )
    mgr = MemoryManager(hass_stub, entry)

    def registry(entity_id):
        if entity_id == "conversation.janet_conversation_agent":
            return SimpleNamespace(id="rid-newly-minted", entity_id=entity_id)
        return None

    mgr._registry_entry = registry
    banks = mgr.banks_for_call("conversation.janet_conversation_agent")
    assert [bank.subentry_id for bank in banks] == ["b1"]


def test_entity_id_match_does_not_leak_to_other_agents(manager):
    # A bank whose entity_id names Janet is never served to another agent,
    # even when that agent resolves cleanly under its own registry id.
    assert manager.stores_for_call("conversation.sylph_agent") != [
        *manager.stores_for_call("conversation.janet_conversation_agent")
    ]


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


# --- bank types: what is injected, and what is only searchable -------------

from ha_assist_memory.const import BANK_TYPE_KNOWLEDGE, BANK_TYPE_OPERATIONAL


def typed(entry, subentry_id, value):
    """Re-type a bank the way a settings change would."""
    entry.subentries[subentry_id].data["bank_type"] = value


@NO_AGENT_ID
async def test_knowledge_entries_stay_out_of_the_prompt_but_are_named(api, manager, entry):
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    await manager.stores_for_call("conversation.janet_conversation_agent")[1].async_add(
        "The paper mill shift schedule rotates on Fridays"
    )
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )

    assert "The paper mill shift schedule rotates on Fridays" not in instance.api_prompt
    # Naming the bank is the point: an agent that does not know it exists
    # will not search it.
    assert '- "household" (1 entry)' in instance.api_prompt
    assert "memory_search" in instance.api_prompt


@NO_AGENT_ID
async def test_operational_banks_are_still_injected(api, manager, entry):
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "janet keeps this in every turn"
    )
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "janet keeps this in every turn" in instance.api_prompt
    assert "## Bank: janet" in instance.api_prompt


@NO_AGENT_ID
async def test_retyping_a_bank_moves_its_entries_out_of_the_prompt(api, manager, entry):
    """Type is a view, not a rewrite: the same entry, no longer shown."""
    store = manager.stores_for_call("conversation.janet_conversation_agent")[0]
    written = await store.async_add("A fact that was operational")

    first = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "A fact that was operational" in first.api_prompt

    typed(entry, "b1", BANK_TYPE_KNOWLEDGE)
    second = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "A fact that was operational" not in second.api_prompt
    assert '- "janet" (1 entry)' in second.api_prompt
    assert store.entries()[0]["id"] == written["id"]


@NO_AGENT_ID
async def test_a_knowledge_only_agent_is_told_what_to_search(api, manager, entry):
    typed(entry, "b1", BANK_TYPE_KNOWLEDGE)
    await manager.stores_for_call("conversation.janet_conversation_agent")[0].async_add(
        "Only kept for lookup"
    )
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "Only kept for lookup" not in instance.api_prompt
    # The knowledge bank contributes no section of its own; its other banks
    # still get theirs, which is what the type is meant to change.
    assert "## Bank: janet" not in instance.api_prompt
    assert '- "janet" (1 entry)' in instance.api_prompt
    # The tools still work: knowledge is editable by id, as anything else is.
    assert "memory_search" in {t.name for t in instance.tools}


@NO_AGENT_ID
async def test_all_banks_empty_still_explains_the_tools(api, manager, entry):
    typed(entry, "b1", BANK_TYPE_KNOWLEDGE)
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "janet" in instance.api_prompt and "household" in instance.api_prompt
    assert "memory_add" in instance.api_prompt


@NO_AGENT_ID
async def test_an_empty_knowledge_bank_is_offered_as_a_place_to_write(api, entry):
    """An agent that cannot see a bank will never write to it, so an empty
    knowledge bank is named as an empty one rather than left out."""
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert '- "household" (empty)' in instance.api_prompt
    # The invitation to write is stated once, in the header, for every empty
    # bank rather than rewritten per line.
    assert "a bank marked empty is yours to fill" in instance.api_prompt


@NO_AGENT_ID
async def test_an_empty_operational_bank_is_listed_next_to_a_filled_one(
    api, manager, entry
):
    """Per-bank, not per-agent: the filled bank is not marked empty, and the
    empty one is still introduced as somewhere to write."""
    janet = manager.stores_for_call("conversation.janet_conversation_agent")[0]
    await janet.async_add("a fact janet holds")
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    prompt = instance.api_prompt
    assert "## Bank: janet (empty)" not in prompt
    assert "## Bank: household (empty)" in prompt
    assert "write facts here with memory_add" in prompt


@NO_AGENT_ID
async def test_the_prompt_tells_the_agent_how_to_review_a_knowledge_bank(
    api, manager, entry
):
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    await manager.stores_for_call("conversation.janet_conversation_agent")[1].async_add(
        "something kept only for lookup"
    )
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    # Tool usage appears once for the whole list, not once per bank.
    assert instance.api_prompt.count("memory_list(") == 1
    assert instance.api_prompt.count("memory_search(") == 1
    assert '- "household" (1 entry)' in instance.api_prompt


@NO_AGENT_ID
async def test_moving_an_entry_into_an_operational_bank_puts_it_in_the_prompt(
    api, manager, entry
):
    """Promotion is a move, not a setting: the same id shows up in the prompt
    once it lands in an operational bank."""
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    household = manager.stores_for_call("conversation.janet_conversation_agent")[1]
    written = await household.async_add("The water filter is changed every six months")

    before = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert "The water filter is changed every six months" not in before.api_prompt

    moved = await tool(before.tools, "memory_move").async_call(
        None,
        llm.ToolInput(
            tool_name="memory_move",
            tool_args={"entry_id": written["id"], "bank": "janet"},
        ),
        llm_context("litellm", agent_id="conversation.janet_conversation_agent"),
    )
    assert moved.error is False
    assert moved.data["from"] == "household"
    assert moved.data["to"] == "janet"

    after = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert (
        f"- [{written['id']}] The water filter is changed every six months"
        in after.api_prompt
    )
    assert household.entries() == []


@NO_AGENT_ID
async def test_the_agent_is_offered_the_read_and_move_tools(api, manager):
    instance = await api.async_get_api_instance(
        llm_context("litellm", agent_id="conversation.janet_conversation_agent")
    )
    assert {t.name for t in instance.tools} == {
        "memory_add",
        "memory_update",
        "memory_remove",
        "memory_search",
        "memory_list",
        "memory_move",
    }


@NO_AGENT_ID
async def test_a_bank_description_is_shown_with_the_bank(api, manager, entry):
    """The owner's note about what a bank is for is the only thing that tells
    an agent where a fact goes, so it appears inside the bank's own section."""
    entry.subentries["b1"].data[CONF_DESCRIPTION] = (
        "How the household is run and its members"
    )
    await manager.store_for_bank("b1").async_add("The recycling goes out on Tuesday")
    instance = await api.async_get_api_instance(
        llm_context(agent_id="conversation.janet_conversation_agent")
    )
    assert (
        "## Bank: janet\nWhat belongs here: How the household is run and its members\n"
        in instance.api_prompt
    )


@NO_AGENT_ID
async def test_a_knowledge_bank_description_is_named_with_it(api, entry):
    """A knowledge bank is never shown, so its description is the only way an
    agent can tell it apart from the other banks it is being pointed at."""
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    entry.subentries["b2"].data[CONF_DESCRIPTION] = "Errands, bins, and who does what"
    instance = await api.async_get_api_instance(
        llm_context(agent_id="conversation.janet_conversation_agent")
    )
    assert '- "household" (empty) — Errands, bins, and who does what' in instance.api_prompt


@NO_AGENT_ID
async def test_a_filled_knowledge_bank_keeps_its_description_with_the_count(
    api, manager, entry
):
    typed(entry, "b2", BANK_TYPE_KNOWLEDGE)
    entry.subentries["b2"].data[CONF_DESCRIPTION] = "Errands, bins, and who does what"
    await manager.store_for_bank("b2").async_add("The recycling goes out on Tuesday")
    instance = await api.async_get_api_instance(
        llm_context(agent_id="conversation.janet_conversation_agent")
    )
    assert '- "household" (1 entry) — Errands, bins, and who does what' in instance.api_prompt


@NO_AGENT_ID
async def test_a_bank_without_a_description_adds_no_padding(api, manager, entry):
    janet = manager.stores_for_call("conversation.janet_conversation_agent")
    for store in janet:
        await store.async_add("a fact each")
    instance = await api.async_get_api_instance(
        llm_context(agent_id="conversation.janet_conversation_agent")
    )
    assert "What belongs here" not in instance.api_prompt


@NO_AGENT_ID
async def test_the_routing_note_is_stated_once_and_only_when_it_matters(
    api, manager, entry
):
    """Nothing without a reason: filled and undescribed banks get no advice about
    choosing between them. One description is enough to make the advice true."""
    janet = manager.stores_for_call("conversation.janet_conversation_agent")
    for store in janet:
        await store.async_add("a fact each")
    plain = (
        await api.async_get_api_instance(
            llm_context(agent_id="conversation.janet_conversation_agent")
        )
    ).api_prompt
    assert plain.count("not the nearest bank") == 0

    entry.subentries["b2"].data[CONF_DESCRIPTION] = "Errands and bins"
    described = (
        await api.async_get_api_instance(
            llm_context(agent_id="conversation.janet_conversation_agent")
        )
    ).api_prompt
    assert described.count("not the nearest bank") == 1


@NO_AGENT_ID
async def test_an_empty_bank_still_says_what_it_is_for(api, entry):
    """An empty bank with a purpose is the clearest case of all: the agent
    knows both that it is empty and what belongs in it."""
    entry.subentries["b2"].data[CONF_DESCRIPTION] = "Errands, bins, and who does what"
    instance = await api.async_get_api_instance(
        llm_context(agent_id="conversation.janet_conversation_agent")
    )
    assert (
        "## Bank: household (empty)\nWhat belongs here: Errands, bins, and who does what"
        in instance.api_prompt
    )
