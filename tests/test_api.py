"""Tests for the Memory Management API (memory banks bound by registry id)."""

from types import SimpleNamespace

import pytest

from ha_assist_memory import MemoryManager
from ha_assist_memory.config_flow import storage_key_from
from ha_assist_memory.const import (
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONF_STORAGE_KEY,
    SUBENTRY_TYPE_BANK,
)
from ha_assist_memory.llm_api import MemoryAPI
from ha_assist_memory.store import MemoryStoreError

from homeassistant.helpers import llm


class FakeEntry:
    entry_id = "entry-1"

    def __init__(self, data, options=None, subentries=None):
        self.data = data
        self.options = options or {}
        self.subentries = subentries or {}


def bank(subentry_id, bound_id, storage_key):
    return SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_BANK,
        title=storage_key,
        data={CONF_BOUND_ID: bound_id, CONF_STORAGE_KEY: storage_key},
    )


@pytest.fixture
def hass_config(tmp_path):
    events = []

    def fire(name, payload=None):
        events.append((name, payload))

    fire.events = events

    async def executor_job(job, *args):
        return job(*args)

    return SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        bus=SimpleNamespace(async_fire=fire),
        async_add_executor_job=executor_job,
    )


@pytest.fixture
def events(hass_config):
    return hass_config.bus.async_fire.events


@pytest.fixture
def entry():
    return FakeEntry(
        data={CONF_MAX_CHARS: 5000},
        subentries={
            "b1": bank("b1", "rid-janet", "janet"),
            "b2": bank("b2", "rid-sylph", "sylph"),
        },
    )


@pytest.fixture
def manager(hass_config, entry):
    mgr = MemoryManager(hass_config, entry)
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
def api(hass_config, manager, entry):
    return MemoryAPI(hass_config, manager, entry)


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


def test_storage_key_from_bank_name():
    assert storage_key_from("Janet") == "janet"
    assert storage_key_from("My Bank") == "my_bank"
    assert storage_key_from("  ") == "unnamed"


def test_call_resolves_to_assigned_bank(manager, tmp_path):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    assert store.path == tmp_path / "memory" / "janet" / "MEMORY.md"
    assert manager.store_for_call("conversation.janet_conversation_agent") is store


def test_agent_rename_never_breaks_the_bank(manager, tmp_path):
    # Same registry id under a new entity id: same bank, same file.
    store = manager.store_for_call("conversation.janet_renamed_after_ui_edit")
    assert store.path == tmp_path / "memory" / "janet" / "MEMORY.md"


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
    await manager.async_clear("janet")
    second = await api.async_get_api_instance(llm_context())
    assert second.api_prompt == ""


async def test_deleting_a_bank_deletes_its_folder(manager, tmp_path, events):
    await manager.store_for_call("conversation.sylph_agent").async_add("sylph fact")
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("fact to forget")
    await manager.async_setup_banks()
    assert (tmp_path / "memory" / "janet").is_dir()

    # UI delete removes the subentry; the entry update listener syncs.
    manager._entry.subentries.pop("b1")
    await manager.sync_bank_deletions()

    assert not (tmp_path / "memory" / "janet").exists()
    assert (tmp_path / "memory" / "sylph").exists()
    assert manager.store_for_call("conversation.janet_conversation_agent") is None
    assert ("ha_assist_memory_updated", {"scope": "janet", "deleted": True}) in events


async def test_shared_folder_survives_other_bank(manager, tmp_path):
    # Two banks on one folder: deleting one leaves the data for the other.
    manager._entry.subentries["b3"] = bank("b3", "rid-janet-clone", "janet")
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("shared fact")
    await manager.async_setup_banks()
    manager._entry.subentries.pop("b1")
    await manager.sync_bank_deletions()
    assert (tmp_path / "memory" / "janet").is_dir()


def test_scope_for_entity_resolves_bank(manager):
    assert manager.scope_for_entity("sensor.janet_memory") == "janet"
    assert manager.scope_for_entity("sensor.sylph_memory") == "sylph"


def test_scope_for_entity_rejects_foreign_entity(manager):
    from homeassistant.core import ServiceValidationError

    for bad in ("sensor.someone_elses", "conversation.janet_renamed_after_ui_edit"):
        with pytest.raises(ServiceValidationError, match="Unknown memory bank entity"):
            manager.scope_for_entity(bad)


async def test_clear_service_targets_bank_entity(manager):
    store = manager.store_for_call("conversation.janet_conversation_agent")
    await store.async_add("x")
    await manager.handle_clear(SimpleNamespace(data={"entity": "sensor.janet_memory"}))
    assert await store.async_read() == ""


async def test_set_service_targets_bank_entity(manager):
    await manager.handle_set(
        SimpleNamespace(
            data={"entity": "sensor.sylph_memory", "content": "one fact\nsecond fact"}
        )
    )
    store = manager.store_for_call("conversation.sylph_agent")
    content = await store.async_read()
    assert "one fact" in content and "second fact" in content


async def test_service_rejects_unknown_bank_entity(manager):
    from homeassistant.core import ServiceValidationError

    with pytest.raises(ServiceValidationError, match="Unknown memory bank entity"):
        await manager.handle_clear(SimpleNamespace(data={"entity": "sensor.nope"}))
