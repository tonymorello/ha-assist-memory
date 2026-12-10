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

import re
from pathlib import Path
from typing import Callable

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.util import slugify

from .const import (
    CONF_MAX_CHARS,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    EVENT_MEMORY_UPDATED,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
    SERVICE_CLEAR,
    SERVICE_SET,
)
from .llm_api import MemoryAPI
from .store import MemoryStore, MemoryStoreError

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = ["sensor"]

UNKNOWN_AGENT = "unknown_agent"

# Titles carry provider boilerplate (subentry flows name agents
# "<Name> Conversation Agent"); the scope is the NAME, so the boilerplate
# suffix is stripped before slugifying. "Janet Conversation Agent" -> janet.
_BOILERPLATE_SUFFIX = re.compile(r"[\s_-]*conversation[\s_-]+agent[\s_-]*$", re.IGNORECASE)


def scope_name_from(name: str) -> str:
    """The agent's identity name: title minus provider boilerplate, slugified."""
    return slugify(_BOILERPLATE_SUFFIX.sub("", name).strip())


class MemoryManager:
    """Serves per-agent memory stores, created lazily on first use."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._base_dir = Path(hass.config.config_dir) / MEMORY_DIR_NAME
        self._stores: dict[str, MemoryStore] = {}
        self._scope_cache: dict[str, str] = {}

    def invalidate_scope_cache(self) -> None:
        """Drop cached name resolutions (agent renames/registry changes)."""
        self._scope_cache.clear()

    def _scope_key(self, platform: str | None) -> str:
        """Scope name for a call. Conversation entities scope by NAME.

        Resolution order for ``conversation.<entity_id>``: the entity's
        custom name override, else the name of its device (for subentry
        entities, the subentry title = the agent's visible name), else the
        entity id tail. Renaming the agent renames its scope; changing the
        integration does not.
        """
        if not platform:
            return UNKNOWN_AGENT
        cached = self._scope_cache.get(platform)
        if cached is not None:
            return cached
        key = platform
        if platform.startswith("conversation."):
            try:
                reg_entry = er.async_get(self._hass).async_get(platform)
            except Exception:  # pragma: no cover - stub hass in tests
                reg_entry = None
            name = None
            if reg_entry is not None:
                name = reg_entry.name
                if not name and reg_entry.device_id:
                    try:
                        device = dr.async_get(self._hass).async_get(
                            reg_entry.device_id
                        )
                    except Exception:  # pragma: no cover - stub hass
                        device = None
                    if device is not None:
                        name = device.name_by_user or device.name
            key = scope_name_from(name or platform.partition(".")[2]) or UNKNOWN_AGENT
        self._scope_cache[platform] = key
        return key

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
        key = self._scope_key(platform)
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

    async def async_set(self, scope: str, content: str) -> None:
        """Replace one scope's memory contents (service handler)."""
        store = self.store_for(scope, self.max_chars())
        await store.async_set(content)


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

    async def handle_set(call: ServiceCall) -> None:
        try:
            await manager.async_set(call.data["scope"], call.data["content"])
        except MemoryStoreError as err:
            raise ServiceValidationError(str(err)) from err

    hass.services.async_register(DOMAIN, SERVICE_CLEAR, handle_clear)
    hass.services.async_register(DOMAIN, SERVICE_SET, handle_set)
    entry.async_on_unload(
        lambda: hass.services.async_unregister(DOMAIN, SERVICE_CLEAR)
    )
    entry.async_on_unload(
        lambda: hass.services.async_unregister(DOMAIN, SERVICE_SET)
    )

    def on_registry_update(event) -> None:
        if event.data.get("domain") == "conversation":
            manager.invalidate_scope_cache()

    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, on_registry_update
        )
    )
    # Subentry/agent renames change device names → scope must re-resolve.
    entry.async_on_unload(
        hass.bus.async_listen(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            lambda event: manager.invalidate_scope_cache(),
        )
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
