"""Sensors modelled on Nespresso Smart v2026.12.2 (same keys).

Values stay unknown until a verified LAN protocol fills them.
"""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import NespressoEntity


@dataclass(frozen=True, kw_only=True)
class NespressoSensorDescription(SensorEntityDescription):
    pass


SENSOR_DESCRIPTIONS: tuple[NespressoSensorDescription, ...] = (
    NespressoSensorDescription(key="machine_state", translation_key="machine_state", name="Machine state"),
    NespressoSensorDescription(key="firmware_version", translation_key="firmware_version", name="Firmware version"),
    NespressoSensorDescription(key="hardware_version", translation_key="hardware_version", name="Hardware version"),
    NespressoSensorDescription(key="connectivity_fw_version", translation_key="connectivity_fw_version", name="Connectivity firmware"),
    NespressoSensorDescription(key="error_code", translation_key="error_code", name="Error code"),
    NespressoSensorDescription(key="wifi_status", translation_key="wifi_status", name="Wi-Fi status"),
    NespressoSensorDescription(key="wifi_ssid", translation_key="wifi_ssid", name="Wi-Fi SSID"),
    NespressoSensorDescription(key="iot_market_name", translation_key="iot_market_name", name="IoT market"),
    NespressoSensorDescription(key="open_ports", translation_key="open_ports", name="Open LAN ports"),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(NespressoSensor(coordinator, entry, d) for d in SENSOR_DESCRIPTIONS)


class NespressoSensor(NespressoEntity, SensorEntity):
    def __init__(self, coordinator, entry, description: NespressoSensorDescription) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def native_value(self):
        data = self.coordinator.data
        if data is None:
            return None
        if self.entity_description.key == "open_ports":
            return ",".join(str(p) for p in data.open_ports) or "none"
        return getattr(data, self.entity_description.key, None)
