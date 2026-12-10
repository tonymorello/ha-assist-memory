"""Memory bank entities: one entity per bank.

A bank subentry creates its entity immediately (no first write required).
State is the percentage of the character cap in use; attributes carry the
exact numbers and the full content. The device carries the bank title, so
renaming a bank renames the device while the entity id stays stable. The
``clear``/``set`` services target these entities.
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
    CONF_STORAGE_KEY,
    DOMAIN,
    EVENT_MEMORY_UPDATED,
    MEMORY_FILENAME,
    SUBENTRY_TYPE_BANK,
)


def _read_sync(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def bank_subentries(entry: ConfigEntry) -> dict:
    return {
        subentry_id: subentry
        for subentry_id, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_TYPE_BANK
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one entity per memory bank; keep them in sync with subentries."""
    manager = hass.data[DOMAIN][entry.entry_id]
    entities: dict[str, MemoryBankEntity] = {}

    # Drop stale entities/devices from the earlier folder-keyed design.
    cleanup_legacy(hass, entry)

    def add_bank(subentry_id: str, title: str, scope: str) -> None:
        if subentry_id in entities:
            return
        entity = MemoryBankEntity(
            hass, manager, entry.entry_id, subentry_id, title, scope
        )
        entities[subentry_id] = entity
        async_add_entities([entity])

    for subentry_id, subentry in bank_subentries(entry).items():
        add_bank(
            subentry_id,
            subentry.title,
            subentry.data.get(CONF_STORAGE_KEY) or "unnamed",
        )

    async def on_entry_update(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Banks added/renamed/removed in the UI: reconcile entities."""
        current = bank_subentries(config_entry)
        for subentry_id, subentry in current.items():
            scope = subentry.data.get(CONF_STORAGE_KEY) or "unnamed"
            if subentry_id in entities:
                entities[subentry_id].async_update_bank(subentry.title, scope)
            else:
                add_bank(subentry_id, subentry.title, scope)
        for subentry_id in list(entities):
            if subentry_id not in current:
                remove_bank(subentry_id)

    def remove_bank(subentry_id: str) -> None:
        entities.pop(subentry_id, None)
        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}-{subentry_id}"
        )
        if entity_id:
            ent_reg.async_remove(entity_id)
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get_device(identifiers={(DOMAIN, subentry_id)})
        if device is not None:
            dev_reg.async_remove_device(device.id)

    entry.async_on_unload(entry.add_update_listener(on_entry_update))

    @callback
    def on_memory_updated(event) -> None:
        scope = event.data.get("scope")
        if not scope:
            return
        for entity in entities.values():
            if entity.scope == scope:
                hass.async_create_task(entity.async_refresh_now())

    entry.async_on_unload(hass.bus.async_listen(EVENT_MEMORY_UPDATED, on_memory_updated))


def cleanup_legacy(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove entities/devices keyed by scope name (pre-bank design)."""
    valid_unique_ids = {
        f"{entry.entry_id}-{subentry_id}" for subentry_id in bank_subentries(entry)
    }
    valid_subentry_ids = set(bank_subentries(entry))
    ent_reg = er.async_get(hass)
    for ent in list(ent_reg.entities.values()):
        if ent.config_entry_id != entry.entry_id or ent.platform != DOMAIN:
            continue
        if (
            ent.unique_id
            and ent.unique_id.startswith(f"{entry.entry_id}-")
            and ent.unique_id not in valid_unique_ids
        ):
            ent_reg.async_remove(ent.entity_id)
    dev_reg = dr.async_get(hass)
    for device in list(dev_reg.devices.values()):
        for domain, identifier in device.identifiers:
            if domain == DOMAIN and identifier not in valid_subentry_ids:
                dev_reg.async_remove_device(device.id)


class MemoryBankEntity(SensorEntity):
    """One memory bank: usage percentage plus full content attributes."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:brain"
    _attr_has_entity_name = True
    _attr_name = "Memory"

    def __init__(
        self,
        hass: HomeAssistant,
        manager,
        entry_id: str,
        subentry_id: str,
        title: str,
        scope: str,
    ) -> None:
        self._hass = hass
        self._manager = manager
        self._subentry_id = subentry_id
        self._title = title
        self.scope = scope
        self._attr_unique_id = f"{entry_id}-{subentry_id}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, subentry_id)},
            "name": title,
            "manufacturer": "Assist Memory",
        }

    def async_update_bank(self, title: str, scope: str) -> None:
        """Bank renamed or re-foldered: rename the device, keep the entity."""
        if title != self._title:
            self._title = title
            dev_reg = dr.async_get(self._hass)
            device = dev_reg.async_get_device(
                identifiers={(DOMAIN, self._subentry_id)}
            )
            if device is not None:
                dev_reg.async_update_device(device.id, name=title)
        self.scope = scope

    async def async_update(self) -> None:
        path = self._manager.base_dir / self.scope / MEMORY_FILENAME
        content = await self._hass.async_add_executor_job(_read_sync, path)
        cap = self._manager.max_chars()
        used = len(content)
        self._attr_native_value = min(100, round(used * 100 / cap)) if cap else 0
        self._attr_extra_state_attributes = {
            "bank": self._subentry_id,
            "scope": self.scope,
            "used_chars": used,
            "max_chars": cap,
            "entries": len(content.split("§")) if content else 0,
            "content": content,
        }

    async def async_refresh_now(self) -> None:
        """Update immediately after a write (event-driven)."""
        await self.async_update()
        self.async_write_ha_state()
