"""The README documents the integration, so it has to agree with the code.

These assertions read the documentation as data: the tool and service tables, the
sensor attributes, the dialog labels, the limits, and the example prompt. A change
to an argument name, a service field, a cap, or the prompt text fails here until
the README is updated with it — a published integration that documents a tool the
code does not have is worse than one that documents nothing.
"""

import json
import re
from pathlib import Path

import yaml

from conftest import FakeEntry, make_bank
from ha_assist_memory import MemoryManager, const
from ha_assist_memory.llm_api import MemoryAPI
from ha_assist_memory.memory_tools import memory_tools
from homeassistant.helpers import llm

PKG = Path(__file__).resolve().parents[1] / "custom_components/ha_assist_memory"
README = (PKG.parent.parent / "README.md").read_text()
FLAT = " ".join(README.split())


def documented_args(name: str) -> set[str]:
    """The argument cells of a documentation table row for a tool or service."""
    row = next((line for line in README.split("\n") if line.startswith(f"| `{name}`")), None)
    assert row is not None, f"{name} is not documented in a table"
    cells = row.split("|")
    assert len(cells) > 2, f"{name} row is malformed"
    return set(re.findall(r"`([a-z_]+)`", cells[2]))


def test_every_tool_is_documented_with_the_arguments_it_takes():
    actual = {tool.name: {str(key) for key in tool.parameters.schema} for tool in memory_tools([])}
    assert actual, "no tools registered"
    for name, arguments in actual.items():
        assert documented_args(name) == arguments, f"README disagrees with {name}"


def test_every_service_is_documented_with_the_fields_it_declares():
    services = yaml.safe_load((PKG / "services.yaml").read_text())
    assert services
    for name, spec in services.items():
        fields = set(spec["fields"])
        assert documented_args(name) == fields, f"README disagrees with {name}"
        cell = next(
            line for line in README.split("\n") if line.startswith(f"| `{name}`")
        ).split("|")[2]
        for field, field_spec in spec["fields"].items():
            optional = "optional" if not field_spec.get("required") else ""
            assert (f"optional `{field}`" in cell) == bool(optional), (
                f"{name}.{field} optionality is documented wrongly"
            )


def test_documented_sensor_attributes_exist():
    source = (PKG / "sensor.py").read_text()
    declared = set(
        re.findall(
            r'^\s+"([a-z_]+)":', source[source.index("_attr_extra_state_attributes = {") :], re.M
        )
    )
    for attribute in ("used_chars", "max_chars", "bank_type", "description", "entries", "content"):
        assert attribute in declared, f"README documents an attribute that is not published"
        assert attribute in FLAT


def test_documented_labels_are_the_labels_the_ui_shows():
    strings = json.loads((PKG / "strings.json").read_text())
    fields = strings["config_subentries"]["memory_bank"]["step"]["user"]["data"]
    assert fields
    for label in fields.values():
        assert label in FLAT, f"setup steps do not name '{label}'"


def test_documented_limits_are_the_limits_in_the_code():
    manifest = json.loads((PKG / "manifest.json").read_text())
    assert manifest["min_ha_version"].startswith("2026.12") and "2026.12" in FLAT
    assert str(const.DEFAULT_MAX_CHARS) in FLAT
    assert str(const.MAX_BANK_DESCRIPTION) in FLAT
    assert str(const.SEARCH_RESULT_LIMIT) == "5" and "caps results at five" in FLAT
    assert const.SEARCH_TOKEN_MIN == 2 and "shorter than two characters" in FLAT
    store = (PKG / "store.py").read_text()
    assert "_ID_LENGTH = 6" in store and "six-character" in FLAT
    assert '_ID_ALPHABET = "234567abcdefghjkmnpqrstuvwxyz"' in store
    assert "look-alike characters" in FLAT


async def test_the_example_prompt_is_what_the_code_renders(hass_stub):
    """The example in the README is real output; keeping it honest is the point
    of showing it at all."""
    entry = FakeEntry(
        subentries={
            "b1": make_bank(
                "b1", "rid-j", "Notebook", cap=5000,
                description="Tony's own preferences and how to work with him",
            ),
            "b2": make_bank(
                "b2", "rid-j", "Household", cap=4000,
                bank_type=const.BANK_TYPE_KNOWLEDGE,
                description="How the household is run and its members",
            ),
        }
    )
    manager = MemoryManager(hass_stub, entry)
    manager._registry_entry = {"conversation.janet": _RegistryId("rid-j")}.get
    for text in (
        "Tony prefers short answers over explanations.",
        "Il dubbio sceglie sempre per il no.",
    ):
        await manager.store_for_bank("b1").async_add(text)
    for text in ("The recycling goes out on Tuesday.", "The garage door code is 4 8 2 1."):
        await manager.store_for_bank("b2").async_add(text)
    instance = await MemoryAPI(hass_stub, manager).async_get_api_instance(
        llm.LLMContext(
            platform="homeassistant",
            context=None,
            language="en",
            assistant="conversation",
            device_id=None,
            agent_id="conversation.janet",
        )
    )
    prompt = " ".join(instance.api_prompt.split())

    block = README.split("```text")[1].split("```")[0]
    assert block.strip(), "no example prompt in the README"
    for line in block.split("\n"):
        flat = " ".join(line.split())
        if not flat:
            continue
        fact = re.match(r"^- \[[0-9a-z]{6}\] (.*)$", flat)
        # Ids are drawn per run, so an entry line is compared by its text.
        probe = fact.group(1) if fact else flat
        words = probe.split()
        if len(words) > 10:
            assert " ".join(words[:8]) in prompt and " ".join(words[-8:]) in prompt, line
        else:
            assert probe in prompt, line
    assert f"[Usage: {manager.store_for_bank('b1').used()}/5000 characters]" in README


class _RegistryId:
    def __init__(self, identifier):
        self.id = identifier
