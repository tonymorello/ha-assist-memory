"""Assist Memory: per-agent long-term memory for Home Assistant assistants.

Each config entry owns one character-capped ``MEMORY.md`` file and registers
it as an ``llm.API``. Agents that select the API instance receive the memory
in their system prompt on every turn and, when tool exposure is enabled, the
memory write tools.
"""

from __future__ import annotations

from pathlib import Path

import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import llm
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_MAX_CHARS,
    CONF_SLUG,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    MEMORY_DIR_NAME,
    MEMORY_FILENAME,
)
from .llm_api import MemoryAPI
from .store import MemoryStore

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_TYPE_DATA = dict[str, MemoryAPI]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (config entries only)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Register the memory API for one agent-scoped entry."""
    slug = entry.data[CONF_SLUG]
    path = (
        Path(hass.config.config_dir)
        / MEMORY_DIR_NAME
        / slug
        / MEMORY_FILENAME
    )
    settings = {**entry.data, **entry.options}
    try:
        initial_max = int(settings.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        initial_max = DEFAULT_MAX_CHARS
    store = MemoryStore(path, max_chars=initial_max)
    api = MemoryAPI(hass=hass, id=MemoryAPI.instance_id(slug), name=entry.data["name"], store=store, entry=entry)

    unregister = llm.async_register_api(hass, api)
    entry.async_on_unload(unregister)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = api
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Unload a config entry (the API is unregistered by the entry unload hook)."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
