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
Every bank is an entity showing usage of its own cap, and the bank settings
dialog configures the bank itself. Its contents are read and written through
services that mirror the agent's tools — ``list``, ``add``, ``update``,
``remove`` — each naming the bank and, for a write to one entry, the entry's
id; ``set`` replaces a whole bank in one call.
"""

from __future__ import annotations

from typing import Callable

import voluptuous as vol
import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceValidationError,
    SupportsResponse,
)
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_BANK_ID,
    CONF_BOUND_ID,
    CONF_CONTENT,
    CONF_ENTRY_ID,
    CONF_MEMORIES,
    CONF_TEXT,
    DOMAIN,
    ENTRY_CREATED,
    ENTRY_ID,
    ENTRY_TEXT,
    ENTRY_UPDATED,
    SERVICE_ADD,
    SERVICE_LIST,
    SERVICE_REMOVE,
    SERVICE_SET,
    SERVICE_UPDATE,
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
            await self.store_for_bank(call.data[CONF_BANK_ID]).async_replace_all(
                call.data[CONF_CONTENT]
            )
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err

    def _target(self, call: ServiceCall) -> MemoryStore:
        """The named bank, with nothing else inferred."""
        return self.store_for_bank(call.data[CONF_BANK_ID])

    def _named_entry(self, call: ServiceCall) -> tuple[MemoryStore, dict]:
        """The named bank and the entry named inside it.

        The pair is checked rather than the id alone: naming the bank and
        getting it wrong should say so, not quietly edit a different bank's
        entry that happens to carry that id.
        """
        store = self._target(call)
        wanted = call.data[CONF_ENTRY_ID]
        found = store.find(wanted)
        if found is None:
            known = ", ".join(
                entry.get(ENTRY_ID, "?") for entry in store.entries()
            )
            raise ServiceValidationError(
                f"No memory entry with id '{wanted}' in bank '{store.title}'. "
                f"Known entries: {known or 'none'}."
            )
        return store, found

    @staticmethod
    def _written(store: MemoryStore, entry: dict) -> dict:
        """What a write reports back: the entry, and the bank's new headroom."""
        return {
            "bank": store.title,
            "id": entry.get(ENTRY_ID),
            "text": entry.get(ENTRY_TEXT),
            "used_chars": store.used(),
            "max_chars": store.max_chars,
        }

    async def handle_list(self, call: ServiceCall) -> dict:
        """Report a bank's entries, so ids can be read before being named."""
        store = self._target(call)
        return {
            "bank": store.title,
            "used_chars": store.used(),
            "max_chars": store.max_chars,
            "entries": [
                {
                    "id": entry.get(ENTRY_ID),
                    "text": entry.get(ENTRY_TEXT),
                    "created": entry.get(ENTRY_CREATED),
                    "updated": entry.get(ENTRY_UPDATED),
                }
                for entry in store.entries()
            ],
        }

    async def handle_add(self, call: ServiceCall) -> dict:
        store = self._target(call)
        try:
            entry = await store.async_add(call.data[CONF_CONTENT])
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err
        return self._written(store, entry)

    async def handle_update(self, call: ServiceCall) -> dict:
        store, existing = self._named_entry(call)
        try:
            entry = await store.async_update(
                existing.get(ENTRY_ID), call.data[CONF_TEXT]
            )
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err
        return self._written(store, entry)

    async def handle_remove(self, call: ServiceCall) -> dict:
        store, existing = self._named_entry(call)
        try:
            remaining = await store.async_remove(existing.get(ENTRY_ID))
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err
        return {
            "bank": store.title,
            "removed": existing.get(ENTRY_ID),
            "entries": len(remaining),
            "used_chars": store.used(),
            "max_chars": store.max_chars,
        }


def bank_options(entry: ConfigEntry) -> list[SelectOptionDict]:
    """Live list of the entry's memory banks for the service dropdown."""
    return [
        SelectOptionDict(value=subentry_id, label=subentry.title)
        for subentry_id, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_TYPE_BANK
    ]


def entry_options(entry: ConfigEntry) -> list[SelectOptionDict]:
    """Live list of the entry's memory entries, for the id dropdowns.

    An opaque id is not a choice a person can make, so the label names the
    bank and opens with the fact itself. ``custom_value`` stays enabled: an id
    typed from an automation or from ``list`` output is accepted even if this
    dropdown was built before that entry existed.
    """
    options: list[SelectOptionDict] = []
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_BANK:
            continue
        for memory in subentry.data.get(CONF_MEMORIES, []):
            text = " ".join(str(memory.get(ENTRY_TEXT) or "").split())[:48]
            options.append(
                SelectOptionDict(
                    value=memory.get(ENTRY_ID, ""),
                    label=f"{subentry.title}: {text}" if text else subentry.title,
                )
            )
    return options


def _bank_selector(entry: ConfigEntry) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(options=bank_options(entry)))


def _entry_selector(entry: ConfigEntry) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=entry_options(entry), custom_value=True)
    )


def _text_selector() -> TextSelector:
    return TextSelector(TextSelectorConfig(multiline=True))


def service_signature(entry: ConfigEntry) -> tuple:
    """What the service dropdowns currently offer, for change detection."""
    return (
        tuple((o["value"], o["label"]) for o in bank_options(entry)),
        tuple((o["value"], o["label"]) for o in entry_options(entry)),
    )


def register_services(
    hass: HomeAssistant, entry: ConfigEntry, manager: MemoryManager
) -> None:
    """Register the memory services with live dropdowns of banks and entries.

    Service dialogs have static schemas, so the only way a dropdown can show
    what exists now is to rebuild it when things change (see on_entry_change).
    """
    bank = _bank_selector(entry)
    memory = _entry_selector(entry)

    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST,
        manager.handle_list,
        vol.Schema({vol.Required(CONF_BANK_ID): bank}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADD,
        manager.handle_add,
        vol.Schema({vol.Required(CONF_BANK_ID): bank, vol.Required(CONF_CONTENT): _text_selector()}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE,
        manager.handle_update,
        vol.Schema(
            {
                vol.Required(CONF_BANK_ID): bank,
                vol.Required(CONF_ENTRY_ID): memory,
                vol.Required(CONF_TEXT): _text_selector(),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_REMOVE,
        manager.handle_remove,
        vol.Schema({vol.Required(CONF_BANK_ID): bank, vol.Required(CONF_ENTRY_ID): memory}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET,
        manager.handle_set,
        vol.Schema({vol.Required(CONF_BANK_ID): bank, vol.Required(CONF_CONTENT): _text_selector()}),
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

    # Services offer the existing banks and entries in dropdowns, kept live by
    # re-registering whenever either changes — including entries the agent
    # writes, so the human surface never falls behind the memory.
    register_services(hass, entry, manager)
    for name in (SERVICE_LIST, SERVICE_ADD, SERVICE_UPDATE, SERVICE_REMOVE, SERVICE_SET):
        entry.async_on_unload(lambda name=name: hass.services.async_remove(DOMAIN, name))

    signature = service_signature(entry)

    async def on_entry_change(hass: HomeAssistant, entry: ConfigEntry) -> None:
        nonlocal signature
        manager.prune_stores()
        current = service_signature(entry)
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
