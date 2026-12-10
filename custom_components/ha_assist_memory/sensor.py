"""Diagnostic sensors: per-scope memory usage.

One sensor per memory scope (agent). State is the percentage of the
character cap in use; attributes carry the exact numbers and the file path.
Sensors appear automatically when a scope gets its first write, and refresh
immediately on every mutation.
"""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    EVENT_MEMORY_UPDATED,
    MEMORY_FILENAME,
)


def _read_sync(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create sensors for existing scopes; new scopes appear on first write."""
    manager = hass.data[DOMAIN][entry.entry_id]
    base = manager.base_dir

    entities: dict[str, MemoryScopeSensor] = {}

    def existing_scopes() -> set[str]:
        if not base.exists():
            return set()
        return {
            candidate.name
            for candidate in base.iterdir()
            if candidate.is_dir() and (candidate / MEMORY_FILENAME).exists()
        }

    scopes = existing_scopes()

    # Sensors mirror scope directories exactly: drop entities (and their
    # service devices) left behind by renamed or removed scopes.
    ent_reg = er.async_get(hass)
    for ent in list(ent_reg.entities.values()):
        if ent.config_entry_id != entry.entry_id or ent.platform != DOMAIN:
            continue
        if not ent.unique_id or not ent.unique_id.startswith(
            f"{entry.entry_id}-"
        ):
            continue
        scope = ent.unique_id[len(entry.entry_id) + 1 :]
        if scope not in scopes:
            device_id = ent.device_id
            ent_reg.async_remove(ent.entity_id)
            if device_id:
                dev_reg = dr.async_get(hass)
                device = dev_reg.async_get(device_id)
                if device and not any(
                    e.device_id == device_id for e in ent_reg.entities.values()
                ):
                    dev_reg.async_remove_device(device_id)

    def add_scope(scope: str) -> None:
        if scope in entities:
            return
        sensor = MemoryScopeSensor(hass, manager, entry.entry_id, scope)
        entities[scope] = sensor
        async_add_entities([sensor])

    if base.exists():
        for candidate in base.iterdir():
            if candidate.is_dir() and (candidate / MEMORY_FILENAME).exists():
                add_scope(candidate.name)

    @callback
    def on_memory_updated(event) -> None:
        scope = event.data.get("scope")
        if not scope:
            return
        if event.data.get("deleted"):
            remove_scope(scope)
            return
        if scope not in entities:
            add_scope(scope)
            return
        sensor = entities[scope]
        hass.async_create_task(sensor.async_refresh_now())

    def remove_scope(scope: str) -> None:
        """Drop the sensor entity and its device when the folder is gone."""
        entities.pop(scope, None)
        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id(DOMAIN, "sensor", f"{entry.entry_id}-{scope}")
        if entity_id:
            ent_reg.async_remove(entity_id)
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get_device(identifiers={(DOMAIN, scope)})
        if device is not None:
            dev_reg.async_remove_device(device.id)

    unsub = hass.bus.async_listen(EVENT_MEMORY_UPDATED, on_memory_updated)
    entry.async_on_unload(unsub)


class MemoryScopeSensor(SensorEntity):
    """Percentage-of-cap usage for one memory scope."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:brain"
    _attr_has_entity_name = True

    def __init__(
        self, hass: HomeAssistant, manager, entry_id: str, scope: str
    ) -> None:
        self._hass = hass
        self._manager = manager
        self._scope = scope
        # Device carries the scope; entity name stays generic so the
        # friendly name reads "Assist Memory (janet) Memory usage".
        self._attr_name = "Memory usage"
        self._attr_unique_id = f"{entry_id}-{scope}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, scope)},
            "name": f"Assist Memory ({scope})",
            "manufacturer": "Assist Memory",
        }

    async def async_update(self) -> None:
        path = self._manager.base_dir / self._scope / MEMORY_FILENAME
        content = await self._hass.async_add_executor_job(_read_sync, path)
        cap = self._manager.max_chars()
        used = len(content)
        self._attr_native_value = min(100, round(used * 100 / cap)) if cap else 0
        self._attr_extra_state_attributes = {
            "scope": self._scope,
            "used_chars": used,
            "max_chars": cap,
            "entries": len(content.split("§")) if content else 0,
            "content": content,
        }

    async def async_refresh_now(self) -> None:
        """Update immediately after a write (event-driven)."""
        await self.async_update()
        self.async_write_ha_state()
