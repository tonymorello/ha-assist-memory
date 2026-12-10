"""Assist Memory: per-agent long-term memory for Home Assistant assistants.

One config entry, one API instance ("Memory Management"), in the shape
ha-ai-memory used. At each turn the agent's identity comes from
``llm_context.platform`` and memory is served from that agent's own
character-capped file at ``<config>/memory/<agent>/MEMORY.md``: the file is
injected into the agent's system prompt by Home Assistant core and the write
tools mutate it. Agents that don't select the API are untouched.

Every scope gets a diagnostic usage sensor, and the ``clear`` service wipes
one scope's file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import llm

from .const import (
    CONF_MAX_CHARS,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    EVENT_MEMORY_UPDATED,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
    SERVICE_CLEAR,
)
from .llm_api import MemoryAPI
from .store import MemoryStore

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = ["sensor"]

UNKNOWN_AGENT = "unknown_agent"


class MemoryManager:
    """Serves per-agent memory stores, created lazily on first use."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._base_dir = Path(hass.config.config_dir) / MEMORY_DIR_NAME
        self._stores: dict[str, MemoryStore] = {}

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def max_chars(self) -> int:
        data = {**self._entry.data, **self._entry.options}
        try:
            return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    def store_for(self, platform: str | None, max_chars: int) -> MemoryStore:
        key = platform or UNKNOWN_AGENT
        store = self._stores.get(key)
        if store is None:
            path = self._base_dir / key / MEMORY_FILENAME
            store = MemoryStore(path, max_chars=max_chars)
            store.on_change = lambda: self._hass.bus.async_fire(
                EVENT_MEMORY_UPDATED, {"scope": key}
            )
            self._stores[key] = store
        store.max_chars = max_chars
        return store

    async def async_clear(self, scope: str) -> None:
        """Empty one scope's memory file (service handler)."""
        store = self.store_for(scope, self.max_chars())
        await store.async_clear()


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

    async def handle_clear(call: ServiceCall) -> None:
        await manager.async_clear(call.data["scope"])

    hass.services.async_register(DOMAIN, SERVICE_CLEAR, handle_clear)
    entry.async_on_unload(
        lambda: hass.services.async_unregister(DOMAIN, SERVICE_CLEAR)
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
