"""Tests for the memory-bank config flow: per-bank settings, type, name uniqueness."""

import json

import pytest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from conftest import FakeEntry, make_bank
from ha_assist_memory import config_flow
from ha_assist_memory.const import (
    BANK_TYPE_KNOWLEDGE,
    BANK_TYPE_OPERATIONAL,
    CONF_AGENT_ENTITY_ID,
    CONF_BANK_TYPE,
    CONF_BOUND_ID,
    CONF_DESCRIPTION,
    MAX_BANK_DESCRIPTION,
    CONF_MAX_CHARS,
    DEFAULT_MAX_CHARS,
    SUBENTRY_TYPE_BANK,
)
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.helpers import config_validation as cv
from probatio.codecs.fields import to_field_list
from homeassistant.helpers.selector import EntitySelector

PKG = Path(__file__).parent.parent / "custom_components/ha_assist_memory"


def strings():
    with open(PKG / "strings.json", encoding="utf-8") as handle:
        return json.load(handle)


def test_subentry_type_is_registered():
    handlers = config_flow.AssistMemoryConfigFlow.async_get_supported_subentry_types(
        None
    )
    assert handlers == {"memory_bank": config_flow.MemoryBankSubentryFlow}


def test_bank_schema_uses_real_selector_objects():
    # Bare dicts are not serializable by HA's schema serializer: they cause
    # "Config flow could not be loaded: 500" in the UI.
    values = list(config_flow._BANK_SCHEMA.schema.values())
    assert any(isinstance(v, EntitySelector) for v in values)
    assert CONF_MAX_CHARS in config_flow._BANK_SCHEMA.schema
    # The type is a choice with labels, not a bare two-value dropdown: a form
    # that says "knowledge" without saying what it does cannot be answered.
    type_field = config_flow._BANK_SCHEMA.schema[CONF_BANK_TYPE]
    options = type_field.config["options"]
    assert [o["value"] for o in options] == [
        BANK_TYPE_OPERATIONAL,
        BANK_TYPE_KNOWLEDGE,
    ]
    assert all(o["label"] for o in options)


def test_the_entry_itself_has_no_options_flow():
    # Every setting belongs to a bank. Home Assistant's base handler raises
    # UnknownHandler, which is what removes the Configure dialog; we must not
    # reintroduce one, or the cap would have a second, entry-level home.
    import homeassistant.data_entry_flow as daf

    assert "async_get_options_flow" not in vars(config_flow.AssistMemoryConfigFlow)
    with pytest.raises(daf.UnknownHandler):
        config_flow.AssistMemoryConfigFlow.async_get_options_flow(None)
    assert "options" not in strings()


def test_strings_declare_entry_type_and_initiate_flow():
    bank = strings()["config_subentries"]["memory_bank"]
    assert bank["entry_type"] == "Memory bank"
    assert bank["initiate_flow"]["user"] == "Add memory bank"
    with open(PKG / "translations/en.json", encoding="utf-8") as handle:
        translations = json.load(handle)
    assert translations["config_subentries"]["memory_bank"] == bank


def test_strings_declare_the_bank_errors():
    errors = strings()["config_subentries"]["memory_bank"]["error"]
    assert "unknown_agent" in errors
    assert "bank_name_taken" in errors
    # Both files must agree or the UI falls back to raw error keys.
    with open(PKG / "translations/en.json", encoding="utf-8") as handle:
        assert json.load(handle)["config_subentries"]["memory_bank"]["error"] == errors


def _flow(entry, *, source, subentry=None, writes: list):
    """The real subentry flow, with only hass plumbing stubbed.

    A stub that mirrors the implementation's assumptions hides API mistakes
    instead of catching them, so this drives HA's real accessors:
    ``_get_entry``, ``_get_reconfigure_subentry``, ``async_create_entry`` and
    ``async_update_and_abort``.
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
    flow.context = {"source": source}
    if subentry is not None:
        flow.context["subentry_id"] = subentry.subentry_id
    return flow


@contextmanager
def stubbed_agent_registry():
    """Replace only the entity-registry lookup _resolve() performs."""
    real = config_flow.er.async_get
    config_flow.er.async_get = lambda hass: SimpleNamespace(
        async_get=lambda eid: (
            SimpleNamespace(id="rid-x") if eid == "conversation.x" else None
        )
    )
    try:
        yield
    finally:
        config_flow.er.async_get = real


async def test_add_creates_a_bank_with_its_own_cap():
    entry = FakeEntry(subentries={})
    flow = _flow(entry, source=SOURCE_USER, writes=[])
    with stubbed_agent_registry():
        result = await flow.async_step_user(
            {
                "bank_name": "Janet",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_OPERATIONAL,
                CONF_MAX_CHARS: 2000,
            }
        )
    assert result["type"] == "create_entry"
    assert result["title"] == "Janet"
    assert result["data"] == {
        CONF_BOUND_ID: "rid-x",
        CONF_AGENT_ENTITY_ID: "conversation.x",
        CONF_BANK_TYPE: BANK_TYPE_OPERATIONAL,
        CONF_MAX_CHARS: 2000,
        CONF_DESCRIPTION: "",
    }


def field_default(schema, name):
    """A field's default; voluptuous stores it on the Required key, possibly
    as a factory, so a callable default is evaluated."""
    for key in schema.schema:
        if getattr(key, "schema", None) == name:
            default = getattr(key, "default", None)
            return default() if callable(default) else default
    raise AssertionError(f"{name} is not in the form")


async def test_add_form_defaults_to_the_default_cap():
    entry = FakeEntry(subentries={})
    flow = _flow(entry, source=SOURCE_USER, writes=[])
    shown = await flow.async_step_user(None)
    assert field_default(shown["data_schema"], CONF_MAX_CHARS) == DEFAULT_MAX_CHARS
    # Injected by default: the behavior every bank had before types existed.
    assert field_default(shown["data_schema"], CONF_BANK_TYPE) == BANK_TYPE_OPERATIONAL


async def test_add_rejects_a_duplicate_bank_name_without_creating():
    entry = FakeEntry(subentries={"b1": make_bank("b1", "r1", "Janet")})
    writes = []
    flow = _flow(entry, source=SOURCE_USER, writes=writes)
    with stubbed_agent_registry():
        result = await flow.async_step_user(
            {
                "bank_name": "janet",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_OPERATIONAL,
                CONF_MAX_CHARS: 1000,
            }
        )
    assert result["errors"] == {"base": "bank_name_taken"}
    assert writes == []


async def test_add_rejects_an_unknown_agent():
    entry = FakeEntry(subentries={})
    flow = _flow(entry, source=SOURCE_USER, writes=[])
    with stubbed_agent_registry():
        result = await flow.async_step_user(
            {
                "bank_name": "New",
                "agent": "conversation.gone",
                CONF_BANK_TYPE: BANK_TYPE_KNOWLEDGE,
                CONF_MAX_CHARS: 1000,
            }
        )
    assert result["errors"] == {"base": "unknown_agent"}


def suggested_value(schema, name):
    """A field's prefilled value. HA does not change a schema's default when
    it suggests a value; probatio markers carry the suggestion inside their
    ``description`` mapping rather than as an attribute."""
    for key in schema.schema:
        if getattr(key, "schema", None) == name:
            description = getattr(key, "description", None) or {}
            if "suggested_value" not in description:
                raise AssertionError(f"{name} has no prefill")
            return description["suggested_value"]
    raise AssertionError(f"{name} is not in the form")


async def test_reconfigure_prefills_the_bank_and_its_cap():
    bank = make_bank("b1", "rid-old", "Janet", cap=777)
    entry = FakeEntry(subentries={"b1": bank})
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=[])
    shown = await flow.async_step_reconfigure(None)
    assert shown["step_id"] == "reconfigure"
    assert suggested_value(shown["data_schema"], CONF_MAX_CHARS) == 777
    assert suggested_value(shown["data_schema"], "bank_name") == "Janet"
    # A bank created before types existed shows as operational, not blank.
    assert suggested_value(shown["data_schema"], CONF_BANK_TYPE) == BANK_TYPE_OPERATIONAL


async def test_reconfigure_prefills_the_type_a_knowledge_bank_has():
    bank = make_bank("b1", "rid-old", "Household", cap=777, bank_type=BANK_TYPE_KNOWLEDGE)
    entry = FakeEntry(subentries={"b1": bank})
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=[])
    shown = await flow.async_step_reconfigure(None)
    assert suggested_value(shown["data_schema"], CONF_BANK_TYPE) == BANK_TYPE_KNOWLEDGE


async def test_reconfigure_renames_reassigns_and_recaps():
    bank = make_bank("b1", "rid-old", "Janet", cap=777)
    entry = FakeEntry(subentries={"b1": bank})
    writes = []
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=writes)
    with stubbed_agent_registry():
        result = await flow.async_step_reconfigure(
            {
                "bank_name": "Janet private",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_KNOWLEDGE,
                CONF_MAX_CHARS: 1500,
            }
        )
    assert result["type"] == "abort"
    # HA merges data_updates into the subentry data before writing, so this is
    # the state the bank ends up in: old keys kept, the three settings replaced.
    assert writes[-1]["title"] == "Janet private"
    assert writes[-1]["data"] == {
        CONF_BOUND_ID: "rid-x",
        CONF_AGENT_ENTITY_ID: "conversation.x",
        CONF_BANK_TYPE: BANK_TYPE_KNOWLEDGE,
        CONF_MAX_CHARS: 1500,
        CONF_DESCRIPTION: "",
    }


async def test_reconfigure_allows_keeping_its_own_name():
    bank = make_bank("b1", "rid-old", "Janet", cap=777)
    entry = FakeEntry(subentries={"b1": bank})
    writes = []
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=writes)
    with stubbed_agent_registry():
        result = await flow.async_step_reconfigure(
            {
                "bank_name": "Janet",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_OPERATIONAL,
                CONF_MAX_CHARS: 900,
            }
        )
    assert result["type"] == "abort"


async def test_reconfigure_rejects_a_name_another_bank_has():
    entry = FakeEntry(
        subentries={
            "b1": make_bank("b1", "rid-old", "Janet", cap=777),
            "b2": make_bank("b2", "rid-2", "Household", cap=500),
        }
    )
    writes = []
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=entry.subentries["b1"], writes=writes)
    with stubbed_agent_registry():
        result = await flow.async_step_reconfigure(
            {
                "bank_name": "household",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_OPERATIONAL,
                CONF_MAX_CHARS: 900,
            }
        )
    assert result["errors"] == {"base": "bank_name_taken"}
    assert writes == []


def test_the_bank_form_serializes_into_form_fields():
    """Home Assistant hands the frontend a serialized form (probatio's field
    codec). Anything it cannot serialize fails the request with a 500 and the UI
    says "Config flow could not be loaded" — which is exactly what a validator
    chain on the description field did, so the field is plain text and the limit
    is checked in the step instead."""
    fields = to_field_list(
        config_flow._BANK_SCHEMA, custom_serializer=cv.custom_serializer
    )
    assert [field["name"] for field in fields] == [
        "bank_name",
        "agent",
        CONF_BANK_TYPE,
        CONF_MAX_CHARS,
        CONF_DESCRIPTION,
    ]
    described = [f for f in fields if f["name"] == CONF_DESCRIPTION][0]
    assert described["required"] is False
    assert described["optional"] is True


def test_the_description_is_labelled_and_explained():
    steps = strings()["config_subentries"]["memory_bank"]["step"]
    for step_id in ("user", "reconfigure"):
        assert steps[step_id]["data"][CONF_DESCRIPTION]
        assert steps[step_id]["data_descriptions"][CONF_DESCRIPTION]
    assert strings()["config_subentries"]["memory_bank"]["error"]["description_too_long"]


async def test_add_stores_what_belongs_in_the_bank():
    entry = FakeEntry(subentries={})
    created = []
    flow = _flow(entry, source=SOURCE_USER, writes=created)
    with stubbed_agent_registry():
        result = await flow.async_step_user(
            {
                "bank_name": "Household",
                "agent": "conversation.x",
                CONF_BANK_TYPE: BANK_TYPE_KNOWLEDGE,
                CONF_MAX_CHARS: 1500,
                CONF_DESCRIPTION: "  How the household is run  ",
            }
        )
    assert result["data"][CONF_DESCRIPTION] == "How the household is run"


async def test_reconfigure_prefills_the_description_it_already_has():
    bank = make_bank("b1", "rid-old", "Household", description="How the household is run")
    entry = FakeEntry(subentries={"b1": bank})
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=[])
    shown = await flow.async_step_reconfigure(None)
    assert suggested_value(shown["data_schema"], CONF_DESCRIPTION) == (
        "How the household is run"
    )


def _bank_input(description):
    return {
        "bank_name": "Household",
        "agent": "conversation.x",
        CONF_BANK_TYPE: BANK_TYPE_KNOWLEDGE,
        CONF_MAX_CHARS: 1500,
        CONF_DESCRIPTION: description,
    }


async def test_add_refuses_a_description_over_the_limit():
    """The cap is enforced where the form can say so: the note is shown on every
    prompt, so it is refused rather than silently clipped."""
    entry = FakeEntry(subentries={})
    flow = _flow(entry, source=SOURCE_USER, writes=[])
    shown = await flow.async_step_user(_bank_input("a" * (MAX_BANK_DESCRIPTION + 1)))
    assert shown["errors"]["base"] == "description_too_long"
    # What was typed stays in the form; only the note is refused.
    assert suggested_value(shown["data_schema"], "bank_name") == "Household"


async def test_a_description_exactly_at_the_limit_is_stored():
    entry = FakeEntry(subentries={})
    created = []
    flow = _flow(entry, source=SOURCE_USER, writes=created)
    with stubbed_agent_registry():
        result = await flow.async_step_user(_bank_input("a" * MAX_BANK_DESCRIPTION))
    assert result["type"] == "create_entry"
    assert len(result["data"][CONF_DESCRIPTION]) == MAX_BANK_DESCRIPTION


async def test_reconfigure_refuses_a_description_over_the_limit():
    bank = make_bank("b1", "rid-old", "Household", description="How it runs")
    entry = FakeEntry(subentries={"b1": bank})
    writes = []
    flow = _flow(entry, source=SOURCE_RECONFIGURE, subentry=bank, writes=writes)
    shown = await flow.async_step_reconfigure(
        _bank_input("a" * (MAX_BANK_DESCRIPTION + 1))
    )
    assert shown["errors"]["base"] == "description_too_long"
    assert writes == []
