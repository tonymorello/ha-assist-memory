"""Assist Memory: memory banks for Home Assistant assistants.

One config entry, one API instance ("Memory Management"). Each memory bank
is a subentry: a name plus an assignment to a specific Assist agent. The
assignment stores the agent's immutable entity-registry id, so renaming the
agent, the bank, or switching integrations never breaks the link — and no
name-based resolution is involved anywhere.

The memory content itself lives IN the bank subentry: HA's config storage
is the record, part of the core config and of core backups. No flat files.

At each turn the conversation entity is looked up in the entity registry;
its id selects the bank, whose content is injected into the agent's system
prompt and mutated through the write tools. Agents with no bank assigned are
memoryless; agents that don't select the API are untouched.

Every bank is an entity showing usage of its character cap, and the
``clear``/``set`` services target bank entities directly.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

import voluptuous as vol
import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceValidationError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.selector import (
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONF_STORAGE_KEY,
    CONTENT_FIELD,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
    SERVICE_CLEAR,
    SERVICE_SET,
    SUBENTRY_TYPE_BANK,
)
from .llm_api import MemoryAPI
from .store import MemoryStore, MemoryStoreError

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = ["sensor"]


class MemoryManager:
    """Maps incoming calls to memory banks and serves their stores."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry

    def max_chars(self) -> int:
        data = {**self._entry.data, **self._entry.options}
        try:
            return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    def content_of(self, subentry_id: str) -> str:
        """Current memory content of a bank (for its entity)."""
        subentry = self._entry.subentries.get(subentry_id)
        if subentry is None:
            return ""
        return subentry.data.get(CONTENT_FIELD, "")

    def _registry_entry(self, entity_id: str):
        """Entity registry entry for an id, or None (stub hass in tests)."""
        try:
            return er.async_get(self._hass).async_get(entity_id)
        except Exception:  # pragma: no cover - stub hass in tests
            return None

    def bank_for_call(self, platform: str | None) -> ConfigSubentry | None:
        """The bank assigned to the calling agent, matched by registry id.

        ``platform`` carries the conversation entity id when the provider
        passes its identity (our local_openai_compatible fork does).
        Renaming the agent changes its entity id, never its registry id,
        so the bank follows it regardless.
        """
        if not platform or not platform.startswith("conversation."):
            return None
        reg_entry = self._registry_entry(platform)
        if reg_entry is None:
            return None
        for subentry in self._entry.subentries.values():
            if (
                subentry.subentry_type == SUBENTRY_TYPE_BANK
                and subentry.data.get(CONF_BOUND_ID) == reg_entry.id
            ):
                return subentry
        return None

    def store_for_call(self, platform: str | None) -> MemoryStore | None:
        """The calling agent's bank store, or None when no bank matches."""
        bank = self.bank_for_call(platform)
        if bank is None:
            return None
        return MemoryStore(
            self._hass, self._entry, bank.subentry_id, self.max_chars
        )

    def store_for_entity(self, entity_id: str) -> MemoryStore:
        """The store behind a service-selected memory bank entity."""
        reg_entry = self._registry_entry(entity_id)
        if (
            reg_entry is None
            or getattr(reg_entry, "platform", None) != DOMAIN
            or not getattr(reg_entry, "unique_id", None)
        ):
            raise ServiceValidationError("Unknown memory bank entity")
        prefix = f"{self._entry.entry_id}-"
        if not reg_entry.unique_id.startswith(prefix):
            raise ServiceValidationError("Unknown memory bank entity")
        subentry = self._entry.subentries.get(reg_entry.unique_id[len(prefix) :])
        if subentry is None or subentry.subentry_type != SUBENTRY_TYPE_BANK:
            raise ServiceValidationError("Unknown memory bank entity")
        return MemoryStore(
            self._hass, self._entry, subentry.subentry_id, self.max_chars
        )

    async def handle_clear(self, call: ServiceCall) -> None:
        await self.store_for_entity(call.data["entity"]).async_clear()

    async def handle_set(self, call: ServiceCall) -> None:
        try:
            await self.store_for_entity(call.data["entity"]).async_set(
                call.data["content"]
            )
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err


def bank_entity_selector() -> EntitySelector:
    """Services target the integration's own memory bank entities."""
    return EntitySelector(
        EntitySelectorConfig(
            filter=[
                EntityFilterSelectorConfig(
                    integration=DOMAIN, domain="sensor"
                )
            ]
        )
    )


async def migrate_legacy_files(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """One-time import: folder memory (pre-HA-storage design) into banks.

    Banks created before content-in-subentry carry a ``storage_key``. If a
    matching folder under ``<config>/memory`` exists, its MEMORY.md is
    imported into the subentry, the folder is removed, and the
    ``storage_key`` is dropped from the bank data.
    """
    base = Path(hass.config.config_dir) / MEMORY_DIR_NAME

    for subentry in list(entry.subentries.values()):
        if subentry.subentry_type != SUBENTRY_TYPE_BANK:
            continue
        key = subentry.data.get(CONF_STORAGE_KEY)
        if not key:
            continue
        folder = base / key

        def _read_and_remove() -> str:
            path = folder / MEMORY_FILENAME
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                text = ""
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
            return text

        text = await hass.async_add_executor_job(_read_and_remove)
        data = {k: v for k, v in subentry.data.items() if k != CONF_STORAGE_KEY}
        if text and not data.get(CONTENT_FIELD):
            data[CONTENT_FIELD] = text
        hass.config_entries.async_update_subentry(entry, subentry, data=data)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Import any folder memory, register the API, sensors, and services."""
    await migrate_legacy_files(hass, entry)

    manager = MemoryManager(hass, entry)
    api = MemoryAPI(hass, manager, entry)
    unregister: Callable[[], None] = llm.async_register_api(hass, api)
    entry.async_on_unload(unregister)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    # Services target memory bank entities directly.
    entity_selector = bank_entity_selector()
    hass.services.async_register(
        DOMAIN,
        SERVICE_CLEAR,
        manager.handle_clear,
        vol.Schema({vol.Required("entity"): entity_selector}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET,
        manager.handle_set,
        vol.Schema(
            {
                vol.Required("entity"): entity_selector,
                vol.Required("content"): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
            }
        ),
    )
    entry.async_on_unload(
        lambda: hass.services.async_unregister(DOMAIN, SERVICE_CLEAR)
    )
    entry.async_on_unload(
        lambda: hass.services.async_unregister(DOMAIN, SERVICE_SET)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Unload the config entry (unload hooks unregister API and service)."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
