"""Tests for the LLM API surface (prompt injection + tool exposure)."""

from types import SimpleNamespace

import pytest

from ha_assist_memory.const import (
    CONF_EXPOSE_TOOLS,
    CONF_MAX_CHARS,
    CONF_NAME,
    CONF_SLUG,
)
from ha_assist_memory.llm_api import MemoryAPI
from ha_assist_memory.store import MemoryStore

from homeassistant.helpers import llm


class FakeEntry:
    def __init__(self, data, options=None):
        self.data = data
        self.options = options or {}


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "memory" / "MEMORY.md", max_chars=5000)


@pytest.fixture
def entry():
    return FakeEntry(
        data={
            CONF_NAME: "janet",
            CONF_SLUG: "janet",
            CONF_MAX_CHARS: 5000,
            CONF_EXPOSE_TOOLS: True,
        }
    )


@pytest.fixture
def api(hass_stub, store, entry):
    return MemoryAPI(
        hass=hass_stub,
        id=MemoryAPI.instance_id("janet"),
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


async def test_empty_memory_injects_nothing(api, llm_context):
    instance = await api.async_get_api_instance(llm_context)
    assert instance.api_prompt == ""


async def test_memory_is_injected_with_usage(api, store, llm_context):
    fact = "Tony prefers concise replies."
    await store.async_add(fact)
    instance = await api.async_get_api_instance(llm_context)
    assert fact in instance.api_prompt
    assert f"[Memory usage: {len(fact)}/5000 characters]" in instance.api_prompt
    assert "# Long-term memory" in instance.api_prompt


async def test_tools_present_when_enabled(api, llm_context):
    instance = await api.async_get_api_instance(llm_context)
    names = {tool.name for tool in instance.tools}
    assert names == {"memory_add", "memory_replace", "memory_remove"}


async def test_tools_absent_when_opt_in_off(api, entry, llm_context):
    entry.options[CONF_EXPOSE_TOOLS] = False
    instance = await api.async_get_api_instance(llm_context)
    assert instance.tools == []


async def test_options_override_cap_and_sync_store(api, store, entry, llm_context):
    entry.options[CONF_MAX_CHARS] = 1200
    instance = await api.async_get_api_instance(llm_context)
    assert store.max_chars == 1200
    # Cap flows through to the store: a 1300-char add now fails
    from ha_assist_memory.store import MemoryStoreError

    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("q" * 1300)
    assert instance  # instance built before the failing add


async def test_api_instance_id_is_predictable():
    assert MemoryAPI.instance_id("janet") == "memory_janet"
