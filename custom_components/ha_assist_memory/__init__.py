"""Assist Memory: memory banks for Home Assistant assistants.

One config entry, one API instance ("Memory Management"). Each memory bank
is a subentry: a name plus an assignment to a specific Assist agent. The
assignment stores the agent's immutable entity-registry id, so renaming the
agent, the bank, or switching integrations never breaks the link — and no
name-based resolution is involved anywhere.

At each turn the conversation entity is looked up in the entity registry;
its id selects the bank, whose file at ``<config>/memory/<bank>/MEMORY.md``
is injected into the agent's system prompt and mutated through the write
tools. Agents with no bank assigned are memoryless; agents that don't
select the API are untouched.

Every bank folder gets a diagnostic usage sensor, and the ``clear``/``set``
services manage files by folder name.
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
    DEFAULT_MAX_CHARS,
    DOMAIN,
    EVENT_MEMORY_UPDATED,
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
        self._base_dir = Path(hass.config.config_dir) / MEMORY_DIR_NAME
        self._stores: dict[str, MemoryStore] = {}
        self._bank_keys: set[str] = set()

    @staticmethod
    def live_bank_keys(entry: ConfigEntry) -> set[str]:
        """Storage keys still referenced by an existing bank."""
        return {
            subentry.data[CONF_STORAGE_KEY]
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_BANK
            and subentry.data.get(CONF_STORAGE_KEY)
        }

    async def sync_bank_deletions(self) -> None:
        """Delete folders of banks that no longer exist (update listener).

        Deleting a bank deletes its memory: folders no longer referenced by
        any bank are removed; a folder still shared by another bank stays.
        """
        live = self.live_bank_keys(self._entry)
        for scope in self._bank_keys - live:
            await self.async_delete_scope(scope)
        self._bank_keys = live

    async def async_delete_scope(self, scope: str) -> None:
        """Remove one scope's directory and its store, and notify sensors."""
        target = self._base_dir / scope

        def _remove() -> None:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)

        await self._hass.async_add_executor_job(_remove)
        self._stores.pop(scope, None)
        self._hass.bus.async_fire(EVENT_MEMORY_UPDATED, {"scope": scope, "deleted": True})

    async def async_setup_banks(self) -> None:
        self._bank_keys = self.live_bank_keys(self._entry)

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def max_chars(self) -> int:
        data = {**self._entry.data, **self._entry.options}
        try:
            return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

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

    def store_for_scope(self, scope: str, max_chars: int) -> MemoryStore:
        """The store for a bank folder (or a service-named scope)."""
        store = self._stores.get(scope)
        if store is None:
            path = self._base_dir / scope / MEMORY_FILENAME
            store = MemoryStore(path, max_chars=max_chars)
            store.on_change = lambda: self._hass.bus.async_fire(
                EVENT_MEMORY_UPDATED, {"scope": scope}
            )
            self._stores[scope] = store
        store.max_chars = max_chars
        return store

    def store_for_call(self, platform: str | None) -> MemoryStore | None:
        """The calling agent's bank store, or None when no bank matches."""
        bank = self.bank_for_call(platform)
        if bank is None:
            return None
        scope = bank.data.get(CONF_STORAGE_KEY) or "unnamed"
        return self.store_for_scope(scope, self.max_chars())

    def scope_for_entity(self, entity_id: str) -> str:
        """Storage folder for a service-selected memory bank entity."""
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
        scope = subentry.data.get(CONF_STORAGE_KEY)
        if not scope:
            raise ServiceValidationError("This memory bank has no storage folder")
        return scope

    async def handle_clear(self, call: ServiceCall) -> None:
        await self.async_clear(self.scope_for_entity(call.data["entity"]))

    async def handle_set(self, call: ServiceCall) -> None:
        try:
            await self.async_set(
                self.scope_for_entity(call.data["entity"]), call.data["content"]
            )
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err

    async def async_clear(self, scope: str) -> None:
        """Empty one scope's memory file (service handler)."""
        store = self.store_for_scope(scope, self.max_chars())
        await store.async_clear()

    async def async_set(self, scope: str, content: str) -> None:
        """Replace one scope's memory contents (service handler)."""
        store = self.store_for_scope(scope, self.max_chars())
        await store.async_set(content)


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


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Register the Memory Management API, sensors, and services."""
    manager = MemoryManager(hass, entry)
    api = MemoryAPI(hass, manager, entry)
    unregister: Callable[[], None] = llm.async_register_api(hass, api)
    entry.async_on_unload(unregister)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    # Deleting a bank deletes its memory folder (if no other bank shares it).
    await manager.async_setup_banks()

    async def async_on_entry_update(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        await manager.sync_bank_deletions()

    entry.async_on_unload(entry.add_update_listener(async_on_entry_update))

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
