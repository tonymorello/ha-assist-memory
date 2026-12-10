"""Assist Memory: memory banks for Home Assistant assistants.

One config entry, one API instance ("Memory Management"). Each memory bank
is a subentry: a name plus an assignment to a specific Assist agent. The
assignment stores the agent's immutable entity-registry id, so renaming the
agent, the bank, or switching integrations never breaks the link — and no
name-based resolution is involved anywhere.

The memory content itself lives IN the bank subentry: HA's config storage
is the record, part of the core config and of core backups. No flat files.

At each turn the calling agent is identified by its conversation entity
(core fills ``llm_context.agent_id``), looked up in the entity registry, and
every bank bound to that registry id is merged into the agent's system prompt
under one header. Agents with no bank assigned are memoryless; agents that
don't select the API are untouched.

Memories are structured entries with stable ids, and each bank has its own
character cap; a write that would overflow it fails instead of truncating.
Every bank is an entity showing usage of its own cap; the ``set`` service
offers the banks in a dropdown, and the bank settings dialog configures the
bank itself (its memory is written through the service or the agent's tools).
"""

from __future__ import annotations

from typing import Callable

import voluptuous as vol
import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceValidationError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_BOUND_ID,
    DOMAIN,
    SERVICE_SET,
    SUBENTRY_TYPE_BANK,
)
from .llm_api import MemoryAPI
from .store import (
    MemoryStore,
    MemoryStoreError,
    upgrade_bank,
    upgrade_entry_options,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = ["sensor"]


class MemoryManager:
    """Maps incoming calls to memory banks and serves their stores.

    A bank is bound to an agent by its **entity-registry id**, never by the
    entity id: entity ids change on renames and re-integrations, registry ids
    never do. The caller is identified by ``llm_context.agent_id``, which core
    fills with the conversation agent entity handling the request regardless of
    which integration provides it; ``llm_context.platform`` is used only as a
    fallback for providers that pass their identity there instead (our
    local_openai_compatible fork).

    Each bank has ONE store, created on first use and reused, so the store's
    lock actually serialises concurrent writes to that bank.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._stores: dict[str, MemoryStore] = {}

    def _registry_entry(self, entity_id: str):
        """Entity registry entry for an id, or None.

        Only the failure a stub hass produces during tests is absorbed: a real
        registry error must propagate instead of quietly making an agent
        memoryless.
        """
        try:
            return er.async_get(self._hass).async_get(entity_id)
        except (AttributeError, KeyError):  # pragma: no cover - stub hass
            return None

    @staticmethod
    def caller_identity(llm_context: llm.LLMContext) -> str | None:
        """The conversation agent entity making this call, or None.

        ``agent_id`` is the field core fills for every request (from HA
        2026.12), so a bank follows its agent across conversation
        integrations. Older builds carry only ``platform``, which is the
        integration domain in core and the entity id in our
        local_openai_compatible fork, so it serves as a fallback.
        """
        agent_id = getattr(llm_context, "agent_id", None)
        if agent_id:
            return agent_id
        platform = llm_context.platform or ""
        return platform if platform.startswith("conversation.") else None

    def banks_for_call(self, call_agent_id: str | None) -> list[ConfigSubentry]:
        """Every bank assigned to a conversation agent entity, by registry id.

        An agent may hold more than one bank — deliberately, for example a
        personal bank and a household one. They are merged into one prompt
        rather than shadowing each other, and writes name a bank explicitly.
        """
        if not call_agent_id:
            return []
        reg_entry = self._registry_entry(call_agent_id)
        if reg_entry is None:
            return []
        return [
            subentry
            for subentry in self._entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_BANK
            and subentry.data.get(CONF_BOUND_ID) == reg_entry.id
        ]

    def stores_for_call(self, call_agent_id: str | None) -> list[MemoryStore]:
        """The calling agent's bank stores, in creation order."""
        return [self._store_for(bank) for bank in self.banks_for_call(call_agent_id)]

    def stores_for_context(self, llm_context: llm.LLMContext) -> list[MemoryStore]:
        """The calling agent's stores, resolved from the LLM context."""
        return self.stores_for_call(self.caller_identity(llm_context))

    def _store_for(self, subentry: ConfigSubentry) -> MemoryStore:
        """One store per bank, reused so its lock serialises that bank's writes."""
        store = self._stores.get(subentry.subentry_id)
        if store is None:
            store = MemoryStore(self._hass, self._entry, subentry.subentry_id)
            self._stores[subentry.subentry_id] = store
        return store

    def prune_stores(self) -> None:
        """Drop cached stores of banks that no longer exist."""
        for subentry_id in list(self._stores):
            if subentry_id not in self._entry.subentries:
                self._stores.pop(subentry_id)

    def store_for_bank(self, subentry_id: str) -> MemoryStore:
        """The store behind a service-selected memory bank."""
        subentry = self._entry.subentries.get(subentry_id)
        if subentry is None or subentry.subentry_type != SUBENTRY_TYPE_BANK:
            raise ServiceValidationError(f"Unknown memory bank '{subentry_id}'.")
        return self._store_for(subentry)

    async def handle_set(self, call: ServiceCall) -> None:
        try:
            await self.store_for_bank(call.data["bank"]).async_replace_all(
                call.data["content"]
            )
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err


def bank_options(entry: ConfigEntry) -> list[SelectOptionDict]:
    """Live list of the entry's memory banks for the service dropdown."""
    return [
        SelectOptionDict(value=subentry_id, label=subentry.title)
        for subentry_id, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_TYPE_BANK
    ]


def register_services(hass: HomeAssistant, entry: ConfigEntry, manager: MemoryManager) -> None:
    """Register ``set`` with a dropdown of the currently existing banks."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET,
        manager.handle_set,
        vol.Schema(
            {
                vol.Required("bank"): SelectSelector(
                    SelectSelectorConfig(options=bank_options(entry))
                ),
                vol.Required("content"): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
            }
        ),
    )


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Register the API, sensors, and services for this entry."""
    # Banks written before memories were structured, and before each bank had
    # a cap of its own, are upgraded once here — before anything reads them.
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_BANK:
            upgrade_bank(hass, entry, subentry)
    upgrade_entry_options(hass, entry)

    manager = MemoryManager(hass, entry)
    api = MemoryAPI(hass, manager)
    unregister: Callable[[], None] = llm.async_register_api(hass, api)
    entry.async_on_unload(unregister)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    # Services expose the currently existing banks as a dropdown, kept
    # live by re-registering whenever the bank set or titles change.
    register_services(hass, entry, manager)
    entry.async_on_unload(
        lambda: hass.services.async_remove(DOMAIN, SERVICE_SET)
    )

    signature = tuple((o["value"], o["label"]) for o in bank_options(entry))

    async def on_entry_change(hass: HomeAssistant, entry: ConfigEntry) -> None:
        nonlocal signature
        manager.prune_stores()
        current = tuple(
            (o["value"], o["label"]) for o in bank_options(entry)
        )
        if current != signature:
            signature = current
            register_services(hass, entry, manager)

    entry.async_on_unload(entry.add_update_listener(on_entry_change))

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
