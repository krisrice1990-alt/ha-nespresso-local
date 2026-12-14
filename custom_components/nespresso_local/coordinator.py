"""Coordinator modelled on Nespresso Smart v2026.12.2, LAN transport."""
from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import NespressoLocalClient
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .models import NespressoMachineData

_LOGGER = logging.getLogger(__name__)


class NespressoCoordinator(DataUpdateCoordinator[NespressoMachineData]):
    def __init__(self, hass: HomeAssistant, host: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{host}",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.host = host
        self.client = NespressoLocalClient(host)

    async def _async_update_data(self) -> NespressoMachineData:
        status = await self.client.async_status()
        return NespressoMachineData(
            host=self.host,
            reachable=status.reachable,
            open_ports=status.open_ports,
            machine_state=status.machine_state,
            error_present=status.error_present,
            firmware_version=status.firmware_version,
            hardware_version=status.hardware_version,
            connectivity_fw_version=status.connectivity_fw_version,
            water_tank_empty=status.water_tank_empty,
            descaling_needed=status.descaling_needed,
            cleaning_needed=status.cleaning_needed,
            capsule_container_full=status.capsule_container_full,
            brewing_unit_closed=status.brewing_unit_closed,
            wifi_status=status.wifi_status,
            wifi_ssid=status.wifi_ssid,
            iot_market_name=status.iot_market_name,
            error_code=status.error_code,
        )
