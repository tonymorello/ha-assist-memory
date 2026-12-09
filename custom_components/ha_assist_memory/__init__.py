"""Assist Memory: per-agent long-term memory for Home Assistant assistants.

One config entry, one API instance ("Memory Management"), in the shape
ha-ai-memory used. At each turn the agent's identity comes from
``llm_context.platform`` and memory is served from that agent's own
character-capped file at ``<config>/memory/<agent>/MEMORY.md``: the file is
injected into the agent's system prompt by Home Assistant core and the write
tools mutate it. Agents that don't select the API are untouched.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from .const import (
    CONF_MAX_CHARS,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
)
from .llm_api import MemoryAPI
from .store import MemoryStore

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

UNKNOWN_AGENT = "unknown_agent"


class MemoryManager:
    """Serves per-agent memory stores, created lazily on first use."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._base_dir = Path(hass.config.config_dir) / MEMORY_DIR_NAME
        self._stores: dict[str, MemoryStore] = {}

    def store_for(self, platform: str | None, max_chars: int) -> MemoryStore:
        key = platform or UNKNOWN_AGENT
        store = self._stores.get(key)
        if store is None:
            path = self._base_dir / key / MEMORY_FILENAME
            store = MemoryStore(path, max_chars=max_chars)
            self._stores[key] = store
        store.max_chars = max_chars
        return store


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Register the single Memory Management API."""
    manager = MemoryManager(hass, entry)
    api = MemoryAPI(hass, manager, entry)
    unregister: Callable[[], None] = llm.async_register_api(hass, api)
    entry.async_on_unload(unregister)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Unload the config entry (unload hook unregisters the API)."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
