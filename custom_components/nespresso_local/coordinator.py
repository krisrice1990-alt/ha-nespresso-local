"""Coordinator modelled on Nespresso Smart v2026.12.2.

Bluetooth is the transport, like Nespresso Smart: one BLE session per
poll, plus one per explicit brew/settings action. Entries created by
LAN/manual setup keep the LAN probe.
Unknown stays unknown: a sleeping or out-of-range machine reports
reachable=False with status fields None, never fake-healthy.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .ble_client import BleUnavailable, NespressoBleClient
from .client import NespressoLocalClient
from .const import (
    CONF_ADDRESS,
    CONF_AUTH_TOKEN,
    CONF_FAMILY,
    CONF_HOST,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .models import NespressoMachineData

_LOGGER = logging.getLogger(__name__)


class NespressoCoordinator(DataUpdateCoordinator[NespressoMachineData]):
    def __init__(self, hass: HomeAssistant, entry_data: dict) -> None:
        self.address = entry_data.get(CONF_ADDRESS)
        self.family = entry_data.get(CONF_FAMILY)
        self.host = entry_data.get(CONF_HOST) or self.address or ""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.host}",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self._auth_token = entry_data.get(CONF_AUTH_TOKEN)
        self._warned_auth = False
        # Brew choices set by the select entities, used by the brew button
        # (same arrangement as Nespresso Smart).
        self.brew_type = "espresso"
        self.brew_temperature = "medium"
        self._ble_lock = asyncio.Lock()  # one BLE session at a time

    def _ble_device(self):
        from homeassistant.components import bluetooth

        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    async def _async_update_data(self) -> NespressoMachineData:
        if self.address:
            async with self._ble_lock:
                return await self._async_ble_update()
        status = await NespressoLocalClient(self.host).async_status()
        return self._to_data(status)

    async def _async_ble_update(self) -> NespressoMachineData:
        client = NespressoBleClient(
            self.address,
            self.family,
            auth_token=self._auth_token,
            device_provider=self._ble_device,
        )
        try:
            status = await client.async_status()
        except BleUnavailable as err:
            _LOGGER.debug("Coffee maker unavailable over Bluetooth: %s", err)
            return NespressoMachineData(host=self.host, reachable=False)
        if status.auth_required and not self._warned_auth:
            self._warned_auth = True
            _LOGGER.warning(
                "Coffee maker %s needs a valid auth token before it will "
                "report status. Use Reconfigure to paste the pairing key from "
                "your Nespresso account, or factory reset the machine.",
                self.address,
            )
        data = self._to_data(status)
        if status.wifi_ip:
            lan = await NespressoLocalClient(status.wifi_ip).async_status()
            data.open_ports = lan.open_ports
        return data

    def _to_data(self, status) -> NespressoMachineData:
        return NespressoMachineData(
            host=self.host,
            reachable=status.reachable,
            open_ports=status.open_ports,
            machine_state=status.machine_state,
            error_present=status.error_present,
            firmware_version=status.firmware_version,
            hardware_version=status.hardware_version,
            connectivity_fw_version=status.connectivity_fw_version,
            serial_number=getattr(status, "serial_number", None),
            water_tank_empty=status.water_tank_empty,
            descaling_needed=status.descaling_needed,
            cleaning_needed=status.cleaning_needed,
            capsule_container_full=status.capsule_container_full,
            brewing_unit_closed=status.brewing_unit_closed,
            wifi_status=status.wifi_status,
            wifi_ssid=status.wifi_ssid,
            iot_market_name=status.iot_market_name,
            error_code=status.error_code,
            water_hardness=getattr(status, "water_hardness", None),
            caps_counter=getattr(status, "caps_counter", None),
            wifi_ip=getattr(status, "wifi_ip", None),
            auth_required=getattr(status, "auth_required", False),
        )


    # -- explicit user actions (button/select/number only) --------------
    def _client(self) -> NespressoBleClient:
        if not self.address:
            raise BleUnavailable("no Bluetooth address for this entry")
        return NespressoBleClient(
            self.address, self.family,
            auth_token=self._auth_token, device_provider=self._ble_device,
        )

    async def async_brew(self):
        """Brew with the selected type/temperature. Button press only."""
        async with self._ble_lock:
            result = await self._client().async_brew(
                self.brew_type, self.brew_temperature)
        await self.async_request_refresh()
        return result

    async def async_set_water_hardness(self, level: int):
        async with self._ble_lock:
            readback = await self._client().async_set_water_hardness(level)
        await self.async_request_refresh()
        return readback

    async def async_set_caps_counter(self, value: int):
        async with self._ble_lock:
            readback = await self._client().async_set_caps_counter(value)
        await self.async_request_refresh()
        return readback

    async def async_write_raw(self, char_key: str, data: bytes) -> None:
        async with self._ble_lock:
            await self._client().async_write_raw(char_key, data)
        await self.async_request_refresh()
