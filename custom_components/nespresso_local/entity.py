"""Base entity modelled on Nespresso Smart v2026.12.2."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NespressoCoordinator


class NespressoEntity(CoordinatorEntity[NespressoCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NespressoCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.host)},
            name="Nespresso Smart (Local WiFi)",
            manufacturer="Nespresso",
            model="Vertuo (local WiFi prototype)",
        )
