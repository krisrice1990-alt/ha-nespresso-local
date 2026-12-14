"""Config flow: automatic LAN discovery, manual host as fallback."""
from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST as HA_CONF_HOST
from homeassistant.helpers import selector

from .client import DiscoveredMachine, async_discover
from .const import DOMAIN

# Nespresso BLE service UUIDs (Barista / Venus Vertuo Next / VMini),
# modelled on Nespresso Smart v2026.12.2.
BLE_SERVICE_UUIDS = {
    "65241910-0253-11e7-93ae-92361f002671",
    "06aa1910-f22a-11e3-9daa-0002a5d5c51b",
    "96600100-526e-4676-a11a-af1eb848165b",
}
# Read-only Wi-Fi current-setting characteristics per family.
WIFI_CURRENT_CHARS = (
    "06aa3a29-f22a-11e3-9daa-0002a5d5c51b",  # Venus
    "e0f00202-5c88-455f-98ba-cfe7db1a7d1d",  # VMini
)


class NespressoLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._found: list[DiscoveredMachine] = []

    async def _create(self, host: str):
        await self.async_set_unique_id(f"{DOMAIN}_{host}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Nespresso ({host})", data={HA_CONF_HOST: host}
        )

    async def async_step_user(self, user_input=None):
        """Find the coffee maker: Bluetooth first, then LAN. No IP entry."""
        bt_host = await self._bluetooth_find()
        if bt_host:
            return await self._create(bt_host)
        self._found = await async_discover()
        likely = [d for d in self._found if d.likely]
        if len(likely) == 1:
            return await self._create(likely[0].host)
        if self._found:
            return await self.async_step_pick()
        return await self.async_step_manual()

    async def async_step_pick(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST]
            if host == "__manual__":
                return await self.async_step_manual()
            return await self._create(host)
        options = [
            selector.SelectOptionDict(value=d.host, label=d.label)
            for d in self._found
        ]
        options.append(
            selector.SelectOptionDict(
                value="__manual__", label="Not listed — enter IP manually"
            )
        )
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {vol.Required(HA_CONF_HOST): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, mode=selector.SelectSelectorMode.LIST
                    )
                )}
            ),
            errors=errors,
        )

    async def async_step_manual(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST].strip()
            if not host:
                errors["base"] = "host_required"
            else:
                return await self._create(host)
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(HA_CONF_HOST): str}),
            errors=errors,
        )

    async def async_step_dhcp(self, discovery_info):
        """Router announced a Nespresso-like hostname."""
        return await self._create(discovery_info.ip)

    async def async_step_zeroconf(self, discovery_info):
        host = discovery_info.host
        return await self._create(host)


    async def _bluetooth_find(self) -> str | None:
        """Find the machine over Bluetooth and read its Wi-Fi IP.

        Only Nespresso BLE services match, so no other device is shown.
        Read-only: connects, reads the Wi-Fi current-setting
        characteristic, disconnects. Sends no machine commands.
        """
        try:
            from homeassistant.components import bluetooth
        except ImportError:
            return None
        # Wait for an advertisement: the machine only advertises while
        # awake, and a single instant check misses it. connectable=False
        # so Bluetooth proxies count too (same as Nespresso Smart).
        import asyncio

        for _ in range(30):
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=False
            ):
                uuids = {u.lower() for u in (info.service_uuids or [])}
                name = (info.name or "").lower()
                if not (uuids & BLE_SERVICE_UUIDS) and not any(
                    h in name for h in ("nespresso", "vertuo")
                ):
                    continue
                ip = await self._ble_read_wifi_ip(info.device)
                if ip:
                    return ip
                return info.address
            await asyncio.sleep(1)
        return None

    async def _ble_read_wifi_ip(self, device) -> str | None:
        import re

        try:
            from bleak import BleakClient
        except ImportError:
            return None
        try:
            async with BleakClient(device, timeout=15) as client:
                for char in WIFI_CURRENT_CHARS:
                    try:
                        raw = await client.read_gatt_char(char)
                    except Exception:  # noqa: BLE001 - try next family
                        continue
                    match = re.search(
                        rb"\b(?:\d{1,3}\.){3}\d{1,3}\b", bytes(raw)
                    )
                    if match:
                        return match.group().decode()
        except Exception:  # noqa: BLE001 - discovery must not crash setup
            return None
        return None

    async def async_step_bluetooth(self, discovery_info):
        """Home Assistant spotted the coffee maker over Bluetooth."""
        ip = await self._ble_read_wifi_ip(discovery_info.device)
        return await self._create(ip or discovery_info.address)
