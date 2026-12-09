"""Assist Memory: per-agent long-term memory for Home Assistant assistants.

One config entry. For every conversation agent the integration registers two
named API instances backed by the same character-capped file at
``<config>/memory/<agent>/MEMORY.md``: ``memory_<agent>`` injects the memory
into the agent's system prompt, and ``memory_<agent>_write`` exposes the
write tools. Each conversation agent selects what it wants, in its own LLM
API settings; the integration itself has no per-agent switches.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm

from .const import (
    API_ID_PREFIX,
    CONF_MAX_CHARS,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
)
from .llm_api import MemoryAPI, agent_slug
from .store import MemoryStore

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_WRITE_SUFFIX = "_write"


class MemoryManager:
    """Registers memory API instances for conversation agents."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._base_dir = Path(hass.config.config_dir) / MEMORY_DIR_NAME
        self._instances: dict[str, tuple[Callable[[], None], ...]] = {}
        self._bus_unsub: Callable[[], None] | None = None

    def _max_chars(self) -> int:
        data = {**self._entry.data, **self._entry.options}
        try:
            return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    def _register(self, entity_id: str, name: str) -> None:
        if entity_id in self._instances:
            return
        slug = agent_slug(entity_id)
        path = self._base_dir / slug / MEMORY_FILENAME
        store = MemoryStore(path, max_chars=self._max_chars())
        prompt_api = MemoryAPI(
            hass=self._hass,
            id=f"{API_ID_PREFIX}{slug}",
            name=name,
            store=store,
            entry=self._entry,
            provide_prompt=True,
            provide_tools=False,
        )
        write_api = MemoryAPI(
            hass=self._hass,
            id=f"{API_ID_PREFIX}{slug}{_WRITE_SUFFIX}",
            name=name,
            store=store,
            entry=self._entry,
            provide_prompt=False,
            provide_tools=True,
        )
        self._instances[entity_id] = (
            llm.async_register_api(self._hass, prompt_api),
            llm.async_register_api(self._hass, write_api),
        )

    def _unregister(self, entity_id: str) -> None:
        for unsub in self._instances.pop(entity_id, ()):
            unsub()

    @staticmethod
    def _agent_name(reg_entry: er.RegistryEntry) -> str:
        return reg_entry.name or reg_entry.original_name or reg_entry.entity_id

    def _on_registry_update(self, event: Event) -> None:
        data = event.data
        if data.get("domain") != "conversation":
            return
        action = data.get("action")
        registry = er.async_get(self._hass)
        if action == "added":
            reg_entry = registry.async_get(data["entity_id"])
            if reg_entry is not None:
                self._register(reg_entry.entity_id, self._agent_name(reg_entry))
        elif action == "removed":
            self._unregister(data["entity_id"])
        elif action == "renamed":
            self._unregister(data.get("old_entity_id", ""))
            reg_entry = registry.async_get(data["entity_id"])
            if reg_entry is not None:
                self._register(reg_entry.entity_id, self._agent_name(reg_entry))

    def async_start(self) -> None:
        registry = er.async_get(self._hass)
        for reg_entry in registry.entities.values():
            if reg_entry.domain == "conversation":
                self._register(
                    reg_entry.entity_id, self._agent_name(reg_entry)
                )
        self._bus_unsub = self._hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry_update
        )

    def async_stop(self) -> None:
        if self._bus_unsub is not None:
            self._bus_unsub()
            self._bus_unsub = None
        for entity_id in list(self._instances):
            self._unregister(entity_id)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Start the manager: register instances for all conversation agents."""
    manager = MemoryManager(hass, entry)
    manager.async_start()
    entry.async_on_unload(manager.async_stop)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Unload the config entry (manager stop hook unregisters everything)."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
