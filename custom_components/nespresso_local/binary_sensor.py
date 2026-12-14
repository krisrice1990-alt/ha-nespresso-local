"""Binary sensors modelled on Nespresso Smart v2026.12.2 (same keys)."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import NespressoEntity


@dataclass(frozen=True, kw_only=True)
class NespressoBinarySensorDescription(BinarySensorEntityDescription):
    invert: bool = False


BINARY_SENSOR_DESCRIPTIONS: tuple[NespressoBinarySensorDescription, ...] = (
    NespressoBinarySensorDescription(key="reachable", translation_key="reachable", name="Reachable on LAN", device_class=BinarySensorDeviceClass.CONNECTIVITY),
    NespressoBinarySensorDescription(key="error_present", translation_key="error_present", name="Error", device_class=BinarySensorDeviceClass.PROBLEM),
    NespressoBinarySensorDescription(key="water_tank_empty", translation_key="water_tank_empty", name="Water tank empty"),
    NespressoBinarySensorDescription(key="descaling_needed", translation_key="descaling_needed", name="Descaling needed"),
    NespressoBinarySensorDescription(key="cleaning_needed", translation_key="cleaning_needed", name="Cleaning needed"),
    NespressoBinarySensorDescription(key="capsule_container_full", translation_key="capsule_container_full", name="Capsule container full"),
    NespressoBinarySensorDescription(key="brewing_unit_closed", translation_key="brewing_unit_open", name="Brewing unit open", invert=True),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(NespressoBinarySensor(coordinator, entry, d) for d in BINARY_SENSOR_DESCRIPTIONS)


class NespressoBinarySensor(NespressoEntity, BinarySensorEntity):
    entity_description: NespressoBinarySensorDescription

    def __init__(self, coordinator, entry, description) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        value = getattr(data, self.entity_description.key, None)
        if value is None:
            return None
        return not value if self.entity_description.invert else value
