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
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .ble_client import (
    BleUnavailable,
    NespressoBleClient,
    needs_encryption,
    remember_encryption,
)
from .client import NespressoLocalClient
from .const import (
    CONF_ADDRESS,
    CONF_AUTH_TOKEN,
    CONF_DESCALING_CAPSULES,
    CONF_DESCALING_DAYS,
    CONF_FAMILY,
    CONF_FORCE_BREW_BUTTON,
    CONF_HOST,
    CONF_PERSISTENT_CONNECTION,
    CONF_SCAN_INTERVAL,
    CONF_SEND_TX_LEVEL,
    DEFAULT_DESCALING_CAPSULES,
    DEFAULT_DESCALING_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .models import (
    NespressoMachineData,
    brews_until_descaling as _brews_until,
    counts_as_brew,
    days_until_descaling as _days_until,
    machine_triggers,
)

_LOGGER = logging.getLogger(__name__)


class NespressoCoordinator(DataUpdateCoordinator[NespressoMachineData]):
    def __init__(self, hass: HomeAssistant, entry_data: dict,
                 options: dict | None = None, entry_id: str = "") -> None:
        options = options or {}
        self.address = entry_data.get(CONF_ADDRESS)
        self.family = entry_data.get(CONF_FAMILY)
        self.host = entry_data.get(CONF_HOST) or self.address or ""
        self.entry_id = entry_id
        self.persistent = bool(options.get(CONF_PERSISTENT_CONNECTION, False))
        self.send_tx_level = bool(options.get(CONF_SEND_TX_LEVEL, True))
        self.force_brew_button = bool(options.get(CONF_FORCE_BREW_BUTTON, False))
        self.descaling_capsules = int(options.get(
            CONF_DESCALING_CAPSULES, DEFAULT_DESCALING_CAPSULES))
        self.descaling_days = int(options.get(
            CONF_DESCALING_DAYS, DEFAULT_DESCALING_DAYS))
        scan = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.host}",
            update_interval=timedelta(seconds=max(10, min(600, scan))),
        )
        # Brew/descaling counters, counted from state transitions and
        # persisted like Nespresso Smart (its counters live on the
        # coordinator, not the machine).
        self.brew_total = 0
        self.brews_since_descaling = 0
        self.last_descaling: float | None = None
        self._brew_baseline: str | None = None
        self._prev_data: NespressoMachineData | None = None
        self._store = None
        self._ble_client: NespressoBleClient | None = None
        self._auth_token = entry_data.get(CONF_AUTH_TOKEN)
        self._warned_auth = False
        self._warned_encryption = False
        self._encryption_saved = False
        self._warned_unavailable = False
        self._logged_reporting = False
        # Brew choices set by the select entities, used by the brew button
        # (same arrangement as Nespresso Smart).
        self.brew_type = "espresso"
        self.brew_temperature = "medium"
        self.last_command = None
        self._ble_lock = asyncio.Lock()  # one BLE session at a time

    def _ble_device(self):
        from homeassistant.components import bluetooth

        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    async def _async_update_data(self) -> NespressoMachineData:
        if self.address:
            async with self._ble_lock:
                data = await self._async_ble_update()
        else:
            status = await NespressoLocalClient(self.host).async_status()
            data = self._to_data(status)
        self._note_update(data)
        return data

    # -- counters, triggers (modelled on Nespresso Smart) -------------
    @property
    def days_since_descaling(self) -> int | None:
        if self.last_descaling is None:
            return None
        return max(0, int((time.time() - self.last_descaling) / 86400))

    @property
    def brews_until_descaling(self) -> int:
        return _brews_until(self.descaling_capsules, self.brews_since_descaling)

    @property
    def days_until_descaling(self) -> int | None:
        return _days_until(self.descaling_days, self.days_since_descaling)

    def async_reset_descaling(self) -> None:
        self.brews_since_descaling = 0
        self.last_descaling = time.time()
        self._save_counters()
        self.async_update_listeners()

    async def async_load_counters(self) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(self.hass, 1, f"{DOMAIN}.{self.entry_id}.counters")
        stored = await self._store.async_load() or {}
        self.brew_total = int(stored.get("brew_total", 0))
        self.brews_since_descaling = int(stored.get("brews_since_descaling", 0))
        self.last_descaling = stored.get("last_descaling")
        self._brew_baseline = stored.get("machine_state")
        # Encryption memory persists with the counters, like
        # Nespresso Smart, so a restart pairs pre-emptively instead
        # of relearning from a refused/timed-out plain-link read.
        # Address-checked: a different machine under this entry
        # must not inherit the old machine's flag.
        if stored.get("needs_encryption") and stored.get(
                "encryption_address") in (None, self.address):
            remember_encryption(self.address)
            self._encryption_saved = True
        if self.last_descaling is None:
            self.last_descaling = time.time()
            self._save_counters()

    def _save_counters(self) -> None:
        if self._store is not None:
            self._store.async_delay_save(lambda: {
                "brew_total": self.brew_total,
                "brews_since_descaling": self.brews_since_descaling,
                "last_descaling": self.last_descaling,
                "machine_state": self._brew_baseline,
                "needs_encryption": needs_encryption(self.address),
                "encryption_address": self.address,
            }, 15)

    def _note_encryption_learned(self) -> None:
        """Persist newly learned encryption need (no secrets)."""
        if self._store is not None and not self._encryption_saved:
            self._encryption_saved = True
            self._save_counters()

    def _note_update(self, data: NespressoMachineData) -> None:
        state = data.machine_state
        if state and state not in ("unknown", "asleep", "standby"):
            if counts_as_brew(self._brew_baseline, state):
                self.brew_total += 1
                self.brews_since_descaling += 1
                _LOGGER.debug("Brew counted for %s: total=%s", self.host,
                              self.brew_total)
            if state != self._brew_baseline:
                self._brew_baseline = state
                self._save_counters()
        for trigger in machine_triggers(self._prev_data, data):
            self.hass.bus.async_fire(f"{DOMAIN}_state_change", {
                "device_id": self.device_id, "type": trigger})
        if data.machine_state:
            self._prev_data = data

    @property
    def device_id(self) -> str | None:
        from homeassistant.helpers import device_registry as dr

        device = dr.async_get(self.hass).async_get_device(
            identifiers={(DOMAIN, self.host)})
        return device.id if device else None

    async def _async_ble_update(self) -> NespressoMachineData:
        client = self._client()
        try:
            status = await client.async_status()
        except BleUnavailable as err:
            # Warning once until it answers again: at debug level an
            # asleep / out-of-range / non-connectable-only machine
            # was indistinguishable from a silent success in the
            # default log, with every sensor unknown and no reason.
            if not self._warned_unavailable:
                self._warned_unavailable = True
                _LOGGER.warning(
                    "Coffee maker %s unavailable over Bluetooth (%s). "
                    "Wake it and keep it in range of a connectable "
                    "Bluetooth adapter or proxy; sensors stay "
                    "unknown until it answers. This warning repeats "
                    "only after it has answered again.",
                    self.address, err,
                )
            else:
                _LOGGER.debug(
                    "Coffee maker unavailable over Bluetooth: %s", err
                )
            self._logged_reporting = False
            return NespressoMachineData(host=self.host, reachable=False)
        self._warned_unavailable = False
        if getattr(status, "encryption_required", False):
            if not self._warned_encryption:
                self._warned_encryption = True
                _LOGGER.warning(
                    "Coffee maker %s refuses protected reads because "
                    "the Bluetooth link is not encrypted. Through an "
                    "ESPHome proxy set 'active: true' under "
                    "bluetooth_proxy; on a local adapter pair the "
                    "machine once with bluetoothctl on the Home "
                    "Assistant host. This is not a pairing-key/token "
                    "problem until the link is encrypted.",
                    self.address,
                )
        elif status.auth_required and not self._warned_auth:
            self._warned_auth = True
            _LOGGER.warning(
                "Coffee maker %s needs a valid auth token before it will "
                "report status. Use Reconfigure to paste the pairing key from "
                "your Nespresso account, or factory reset the machine.",
                self.address,
            )
        if status.machine_state and not status.auth_required:
            self._warned_auth = False
            self._warned_encryption = False
            if not self._logged_reporting:
                self._logged_reporting = True
                _LOGGER.info(
                    "Coffee maker %s is reporting: state=%s "
                    "firmware=%s wifi=%s",
                    self.address, status.machine_state,
                    status.firmware_version, status.wifi_status,
                )
        elif status.auth_required:
            self._logged_reporting = False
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
            error_list_code=getattr(status, "error_list_code", None),
            profile_version=getattr(status, "profile_version", None),
            bootloader_version=getattr(status, "bootloader_version", None),
            bluetooth_version=getattr(status, "bluetooth_version", None),
            recipe_db_version=getattr(status, "recipe_db_version", None),
            recipe_count=getattr(status, "recipe_count", None),
            milk_unit_state=getattr(status, "milk_unit_state", None),
            milk_frother_running=getattr(status, "milk_frother_running", None),
            led_signaling=getattr(status, "led_signaling", None),
            induction_heating=getattr(status, "induction_heating", None),
            shadow_data=getattr(status, "shadow_data", None),
            fota_status=getattr(status, "fota_status", None),
            fota_progress=getattr(status, "fota_progress", None),
            error_code_text=getattr(status, "error_code_text", None),
        )


    # -- BLE client factory (polling and explicit actions) -------------
    def _client(self) -> NespressoBleClient:
        """Build a BLE client the same way for polls and actions.

        Polling, brew, settings (number/select/button) and services
        must all go through here so every session gets the Home
        Assistant Bluetooth device provider; without it
        NespressoBleClient._connect() can only raise
        "not seen by Bluetooth".
        """
        if not self.address:
            raise BleUnavailable("no Bluetooth address for this entry")
        return NespressoBleClient(
            self.address, self.family,
            auth_token=self._auth_token, device_provider=self._ble_device,
            encryption_learned_callback=self._note_encryption_learned,
        )

    # -- explicit user actions (button/select/number/service only) ------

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

    async def async_scan_wifi(self):
        async with self._ble_lock:
            return await self._client().async_scan_wifi()

    async def async_configure_wifi(self, market, ssid, password,
                                   security_type, connection_index=255):
        async with self._ble_lock:
            result = await self._client().async_configure_wifi(
                market, ssid, password, security_type, connection_index)
        await self.async_request_refresh()
        return result

    async def async_send_command(self, payload: bytes):
        async with self._ble_lock:
            record = await self._client().async_send_command(payload)
        self.last_command = record
        await self.async_request_refresh()
        return record
