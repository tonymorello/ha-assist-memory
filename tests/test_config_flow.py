"""Tests for the memory-bank config flow plumbing."""

from types import SimpleNamespace

from conftest import FakeEntry, make_bank
from ha_assist_memory import config_flow
from ha_assist_memory.const import (
    CONF_AGENT_ENTITY_ID,
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONTENT_FIELD,
    ENTRY_SEPARATOR,
    SUBENTRY_TYPE_BANK,
)
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.helpers.selector import EntitySelector


def test_subentry_type_is_registered():
    from ha_assist_memory import config_flow

    handlers = config_flow.AssistMemoryConfigFlow.async_get_supported_subentry_types(
        None
    )
    assert handlers == {"memory_bank": config_flow.MemoryBankSubentryFlow}


def test_bank_schema_uses_real_selector_objects():
    # Bare dicts are not serializable by HA's schema serializer: they cause
    # "Config flow could not be loaded: 500" in the UI.
    from ha_assist_memory import config_flow

    values = list(config_flow._BANK_SCHEMA.schema.values())
    assert any(isinstance(v, EntitySelector) for v in values)
    assert str in values or any(v is str for v in values)


def test_strings_declare_entry_type_and_initiate_flow():
    # The UI labels the add-button from entry_type/initiate_flow, not title.
    import json
    from pathlib import Path

    pkg = Path(__file__).parent.parent / "custom_components/ha_assist_memory"
    strings = json.load(open(pkg / "strings.json", encoding="utf-8"))
    bank = strings["config_subentries"]["memory_bank"]
    assert bank["entry_type"] == "Memory bank"
    assert bank["initiate_flow"]["user"] == "Add memory bank"
    translations = json.load(open(pkg / "translations/en.json", encoding="utf-8"))
    assert translations["config_subentries"] == strings["config_subentries"]


def test_strings_declare_the_cap_error():
    # The memory dialog reports an over-cap edit through this key.
    import json
    from pathlib import Path

    pkg = Path(__file__).parent.parent / "custom_components/ha_assist_memory"
    for name in ("strings.json", "translations/en.json"):
        errors = json.load(open(pkg / name, encoding="utf-8"))["config_subentries"][
            "memory_bank"
        ]["error"]
        assert "memory_over_cap" in errors


class StubOptionsFlow(config_flow.AssistMemoryOptionsFlow):
    """Options flow with the HA plumbing replaced by captures."""

    def __init__(self, entry):
        self._entry = entry
        self.created = None
        self.suggested = None

    @property
    def config_entry(self):
        return self._entry

    def async_show_form(self, *, step_id=None, data_schema=None, **kwargs):
        return {"type": "form", "step_id": step_id}

    def async_create_entry(self, *, title="", data=None, **kwargs):
        self.created = data
        return {"type": "create_entry", "data": data}

    def add_suggested_values_to_schema(self, schema, suggested_values):
        self.suggested = suggested_values
        return schema


def test_options_flow_is_constructed_without_arguments():
    # Regression: passing the entry to OptionsFlow() raises TypeError, and the
    # UI shows "Config flow could not be loaded: 500". HA resolves the entry
    # through the flow handler instead.
    entry = FakeEntry(options={CONF_MAX_CHARS: 1200})
    flow = config_flow.AssistMemoryConfigFlow.async_get_options_flow(entry)
    assert isinstance(flow, config_flow.AssistMemoryOptionsFlow)

    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda eid: entry if eid == "entry-1" else None
        )
    )
    flow.handler = "entry-1"
    assert flow.config_entry is entry


async def test_options_flow_saves_the_cap_as_entry_options():
    # HA has no async_save_options: an options flow finishes with
    # create_entry, whose data becomes the entry's options.
    entry = FakeEntry(options={CONF_MAX_CHARS: 1200})
    flow = StubOptionsFlow(entry)

    result = await flow.async_step_init({CONF_MAX_CHARS: 1800})
    assert result["type"] == "create_entry"
    assert flow.created == {CONF_MAX_CHARS: 1800}

    await flow.async_step_init(None)
    assert flow.suggested == {CONF_MAX_CHARS: 1200}


def _live_bank_flow(entry, subentry, writes):
    """The real subentry flow, with only hass plumbing stubbed.

    A stub that mirrors the implementation's assumptions — a helper handing
    back the entry, say — hides API mistakes instead of catching them, so
    this drives HA's real accessors: ``_get_entry``,
    ``_get_reconfigure_subentry`` and ``async_update_and_abort``.
    """
    flow = config_flow.MemoryBankSubentryFlow()
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda eid: entry,
            async_update_subentry=lambda **kwargs: writes.append(kwargs) or True,
            async_schedule_reload=lambda entry_id: None,
        )
    )
    flow.handler = (entry.entry_id, SUBENTRY_TYPE_BANK)
    # `source` is a read-only property that reads the flow context.
    flow.context = {
        "source": SOURCE_RECONFIGURE,
        "subentry_id": subentry.subentry_id,
    }
    flow._rebind = ("rid-new", "conversation.janet_conversation_agent")
    return flow


def _stub_agent_lookup():
    """Replace only the entity-registry lookup _resolve() performs."""
    real = config_flow.er.async_get
    config_flow.er.async_get = lambda hass: SimpleNamespace(
        async_get=lambda eid: (
            SimpleNamespace(id="rid-x") if eid == "conversation.x" else None
        )
    )
    return real


async def test_memory_dialog_prefills_from_the_subentry():
    entry = FakeEntry(
        options={CONF_MAX_CHARS: 200},
        subentries={"b1": make_bank("b1", data={CONF_BOUND_ID: "r", CONTENT_FIELD: "existing fact"})},
    )
    flow = _live_bank_flow(entry, entry.subentries["b1"], [])
    shown = await flow.async_step_memory(None)
    assert shown["step_id"] == "memory"


async def test_memory_dialog_writes_normalized_content_under_cap():
    entry = FakeEntry(
        options={CONF_MAX_CHARS: 200}, subentries={"b1": make_bank("b1")}
    )
    writes = []
    flow = _live_bank_flow(entry, entry.subentries["b1"], writes)

    result = await flow.async_step_memory({"content": "one fact\nsecond fact"})
    assert result["type"] == "abort"
    assert writes[-1]["data"] == {
        CONF_BOUND_ID: "rid-new",
        CONF_AGENT_ENTITY_ID: "conversation.janet_conversation_agent",
        CONTENT_FIELD: f"one fact{ENTRY_SEPARATOR}second fact",
    }


async def test_memory_dialog_rejects_an_over_cap_edit_without_writing():
    entry = FakeEntry(
        options={CONF_MAX_CHARS: 20},
        subentries={"b1": make_bank("b1", data={CONF_BOUND_ID: "r", CONTENT_FIELD: "short"})},
    )
    writes = []
    flow = _live_bank_flow(entry, entry.subentries["b1"], writes)

    result = await flow.async_step_memory({"content": "z" * 40})
    assert result["step_id"] == "memory"
    assert result["errors"] == {"base": "memory_over_cap"}
    assert writes == []


async def test_reconfigure_hands_over_to_the_memory_step():
    entry = FakeEntry(
        options={CONF_MAX_CHARS: 200}, subentries={"b1": make_bank("b1")}
    )
    writes = []
    flow = _live_bank_flow(entry, entry.subentries["b1"], writes)
    real = _stub_agent_lookup()
    try:
        nxt = await flow.async_step_reconfigure(
            {"bank_name": "Renamed", "agent": "conversation.x"}
        )
    finally:
        config_flow.er.async_get = real
    assert nxt["step_id"] == "memory"
