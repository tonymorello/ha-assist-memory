"""Tests for the memory-bank config flow plumbing."""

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
