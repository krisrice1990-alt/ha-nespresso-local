"""Coordinator modelled on Nespresso Smart v2026.12.2.

Bluetooth is the transport, like Nespresso Smart. The coordinator owns
the BLE client: persistent mode reuses one client/link across polls and
explicit actions, non-persistent mode uses a fresh client per session
and disconnects it. Entries created by LAN/manual setup keep the LAN
probe, which is transport evidence only, never machine status.
Unknown stays unknown: transport reachable is kept distinct from an
authenticated, readable machine status, and a failed status read marks
the coordinator update failed instead of presenting as success.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import logging
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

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
    CONF_NAME,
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
        self.machine_name = entry_data.get(CONF_NAME) or ""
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
        # Observed brew count since the last recorded descaling
        # baseline. Exposed as unknown (see the property below)
        # until a baseline exists: counting from integration setup
        # would present install time as maintenance history.
        self._brews_since_descaling_count = 0
        self.last_descaling: float | None = None
        self._brew_baseline: str | None = None
        self._prev_data: NespressoMachineData | None = None
        # Latest attempt (including failures, for diagnostics and the
        # transport/auth/encryption diagnostic sensors) vs latest
        # readable status (self.data, kept by HA across a failed
        # update and marked stale via last_update_success=False).
        self.last_status_data: NespressoMachineData | None = None
        self.last_successful_data: NespressoMachineData | None = None
        self._store = None
        self._counters_loaded = False
        self._ble_client: NespressoBleClient | None = None
        self._active_clients: set = set()
        self._operation_tasks: set[asyncio.Task] = set()
        self._closed = False
        self._close_lock = asyncio.Lock()
        self._shutdown_done = False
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

    @property
    def closed(self) -> bool:
        return self._closed

    def _ensure_open(self) -> None:
        if self._closed:
            raise BleUnavailable("The entry has been unloaded")

    async def _tracked(self, awaitable):
        """Run one poll/action as tracked in-flight work for close()."""
        task = asyncio.current_task()
        if task is not None:
            self._operation_tasks.add(task)
        try:
            return await awaitable
        finally:
            if task is not None:
                self._operation_tasks.discard(task)

    async def async_close(self) -> None:
        """Unload cleanly: stop work, flush counters, drop the link.

        Idempotent and safe to call from unload/reload/options-change
        and after a failed setup. In-flight polls/actions are
        cancelled and awaited so nothing talks to the machine, counts
        a brew, or saves counters from a dead entry; the owned
        persistent client (and any active session client) is
        disconnected; counters/encryption memory are flushed now
        instead of relying on the delayed save a reload would race.
        """
        async with self._close_lock:
            if self._closed and self._ble_client is None \
                    and not self._active_clients:
                return
            self._closed = True
            current = asyncio.current_task()
            pending = [t for t in self._operation_tasks
                       if t is not current and not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if not self._shutdown_done:
                self._shutdown_done = True
                shutdown = getattr(super(), "async_shutdown", None)
                if shutdown is not None:
                    try:
                        await shutdown()
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Coordinator shutdown failed",
                                      exc_info=True)
            if self._store is not None and self._counters_loaded:
                try:
                    await self._store.async_save(self._counters_payload())
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Counter flush on close failed",
                                  exc_info=True)
            clients = list(self._active_clients)
            if self._ble_client is not None \
                    and self._ble_client not in clients:
                clients.append(self._ble_client)
            self._ble_client = None
            self._active_clients.clear()
            for client in clients:
                try:
                    await client.async_close()
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("BLE client close failed", exc_info=True)

    # HA's DataUpdateCoordinator shutdown hook is the same lifecycle.
    async def async_shutdown(self) -> None:
        await self.async_close()

    async def _async_update_data(self) -> NespressoMachineData:
        return await self._tracked(self._async_update_data_inner())

    async def _async_update_data_inner(self) -> NespressoMachineData:
        if self._closed:
            raise UpdateFailed("The entry has been unloaded")
        if self.address:
            data = await self._async_ble_update()
        else:
            status = await NespressoLocalClient(self.host).async_status()
            data = self._to_data(status)
            data.stale = self.last_successful_data is not None
            self.last_status_data = data
            # LAN is a port probe only: transport evidence, never a
            # readable machine status, so it cannot be a successful
            # coordinator update.
            raise UpdateFailed(
                "LAN probe only: no verified local Wi-Fi machine "
                "protocol, so machine status is not readable")
        self._note_update(data)
        return data

    # -- counters, triggers (modelled on Nespresso Smart) -------------
    @property
    def descaling_baseline_known(self) -> bool:
        """True once a descaling/reset has actually been recorded."""
        return self.last_descaling is not None

    @property
    def brews_since_descaling(self) -> int | None:
        # Unknown until a baseline is recorded: brews observed since
        # setup are not brews since the last descaling.
        if not self.descaling_baseline_known:
            return None
        return self._brews_since_descaling_count

    @property
    def days_since_descaling(self) -> int | None:
        if self.last_descaling is None:
            return None
        return max(0, int((time.time() - self.last_descaling) / 86400))

    @property
    def brews_until_descaling(self) -> int | None:
        return _brews_until(self.descaling_capsules,
                            self.brews_since_descaling)

    @property
    def days_until_descaling(self) -> int | None:
        return _days_until(self.descaling_days, self.days_since_descaling)

    def async_reset_descaling(self) -> None:
        self._ensure_open()
        self._brews_since_descaling_count = 0
        self.last_descaling = time.time()
        self._save_counters()
        self.async_update_listeners()

    async def async_load_counters(self) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(self.hass, 1, f"{DOMAIN}.{self.entry_id}.counters")
        stored = await self._store.async_load() or {}
        self.brew_total = int(stored.get("brew_total", 0))
        self._brews_since_descaling_count = int(
            stored.get("brews_since_descaling", 0))
        # A stored timestamp is kept as-is. Note: versions before
        # .17 seeded it at setup when absent, and a seeded value
        # cannot be told apart from a real recorded descaling, so
        # existing entries keep their baseline rather than having
        # user data silently deleted; reset_descaling re-baselines.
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
        self._counters_loaded = True
        # No last_descaling stays unknown. It is recorded only by
        # reset_descaling (after an actual descaling), never seeded
        # from setup/load time.

    def _counters_payload(self) -> dict:
        return {
            "brew_total": self.brew_total,
            "brews_since_descaling": self._brews_since_descaling_count,
            "last_descaling": self.last_descaling,
            "machine_state": self._brew_baseline,
            "needs_encryption": needs_encryption(self.address),
            "encryption_address": self.address,
        }

    def _save_counters(self) -> None:
        # Never write defaults over stored counters before load, and
        # never save from a dead entry (close flushes explicitly).
        if self._store is not None and self._counters_loaded \
                and not self._closed:
            self._store.async_delay_save(self._counters_payload, 15)

    def _note_encryption_learned(self) -> None:
        """Persist newly learned encryption need (no secrets)."""
        if self._store is not None and not self._encryption_saved:
            self._encryption_saved = True
            self._save_counters()

    def _note_update(self, data: NespressoMachineData) -> None:
        if self._closed:
            return
        state = data.machine_state
        if state and state not in ("unknown", "asleep", "standby"):
            if counts_as_brew(self._brew_baseline, state):
                self.brew_total += 1
                self._brews_since_descaling_count += 1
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
        self._ensure_open()
        try:
            async with self._ble_session() as client:
                status = await client.async_status()
        except BleUnavailable as err:
            if self._closed:
                raise UpdateFailed("The entry has been unloaded") from err
            # Warning once until it answers again: at debug level an
            # asleep / out-of-range / non-connectable-only machine
            # was indistinguishable from a silent success in the
            # default log, with every sensor unknown and no reason.
            if not self._warned_unavailable:
                self._warned_unavailable = True
                _LOGGER.warning(
                    "Coffee maker %s unavailable over Bluetooth (%s). "
                    "Wake it and keep it in range of a connectable "
                    "Bluetooth adapter or proxy; entities are "
                    "unavailable until it answers. This warning "
                    "repeats only after it has answered again.",
                    self.address, err,
                )
            else:
                _LOGGER.debug(
                    "Coffee maker unavailable over Bluetooth: %s", err
                )
            self._logged_reporting = False
            self.last_status_data = NespressoMachineData(
                host=self.host, reachable=False,
                transport_reachable=False, status_readable=False,
                stale=self.last_successful_data is not None,
                failure_reason="unavailable")
            raise UpdateFailed(
                f"Coffee maker unavailable over Bluetooth: {err}") from err
        if self._closed:
            raise UpdateFailed("The entry has been unloaded")
        self._warned_unavailable = False
        data = self._to_data(status)
        data.stale = not data.status_readable and \
            self.last_successful_data is not None
        self.last_status_data = data
        if getattr(status, "encryption_required", False):
            if not self._warned_encryption:
                self._warned_encryption = True
                if getattr(status, "encryption_inferred", False):
                    _LOGGER.warning(
                        "Protected Bluetooth reads from coffee maker "
                        "%s timed out or were refused without an "
                        "error code. An unencrypted link is a "
                        "possible cause; a dropped link, RF loss or "
                        "an unresponsive machine can look the same. "
                        "If it is powered on, awake and in range: "
                        "through an ESPHome proxy set 'active: true' "
                        "under bluetooth_proxy; on a local adapter "
                        "pair the machine once with bluetoothctl on "
                        "the Home Assistant host. Transport is "
                        "reachable but machine status is not "
                        "readable; do not treat this as a "
                        "pairing-key/token problem until encryption "
                        "is confirmed.",
                        self.address,
                    )
                else:
                    _LOGGER.warning(
                        "Coffee maker %s refuses protected reads "
                        "because the Bluetooth link is not "
                        "encrypted. Through an ESPHome proxy set "
                        "'active: true' under bluetooth_proxy; on a "
                        "local adapter pair the machine once with "
                        "bluetoothctl on the Home Assistant host. "
                        "Transport is reachable but machine status "
                        "is not readable; this is not a "
                        "pairing-key/token problem until the link "
                        "is encrypted.",
                        self.address,
                    )
        elif status.auth_required and not self._warned_auth:
            self._warned_auth = True
            _LOGGER.warning(
                "Coffee maker %s needs a valid auth token before it "
                "will report status. Transport is reachable but "
                "machine status is not readable. Check the pairing "
                "state in the log: if the Nespresso app paired it "
                "(temporary/final), use Reconfigure to paste the "
                "pairing key from your Nespresso account; if "
                "onboarding has not completed (none/undefined), "
                "keep it powered on, awake and close to the "
                "Bluetooth adapter or proxy and let onboarding "
                "keep trying.",
                self.address,
            )
        if not data.status_readable:
            self._logged_reporting = False
            reason = data.failure_reason or (
                "encryption_required" if data.encryption_required
                else "auth_required" if data.auth_required
                else "status_unreadable")
            data.failure_reason = reason
            raise UpdateFailed(
                "Coffee maker transport reachable but machine status "
                f"not readable ({reason})")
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
        if status.wifi_ip:
            lan = await NespressoLocalClient(status.wifi_ip).async_status()
            data.open_ports = lan.open_ports
        data.stale = False
        data.failure_reason = None
        self.last_status_data = data
        self.last_successful_data = data
        return data

    def _to_data(self, status) -> NespressoMachineData:
        return NespressoMachineData(
            host=self.host,
            reachable=status.reachable,
            transport_reachable=getattr(
                status, "transport_reachable", status.reachable),
            status_readable=getattr(status, "status_readable", False),
            stale=getattr(status, "stale", False),
            failure_reason=getattr(status, "failure_reason", None),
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
            encryption_required=getattr(
                status, "encryption_required", False),
            encryption_inferred=getattr(
                status, "encryption_inferred", False),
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


    # -- BLE client ownership (polling and explicit actions) ----------
    def _client(self) -> NespressoBleClient:
        """Return the coordinator-owned BLE client for a session.

        Polling, brew, settings (number/select/button) and services
        all go through here so every session gets the Home Assistant
        Bluetooth device provider and the persistent/send-TX options.
        Persistent mode reuses one client (and its link) until close;
        non-persistent mode builds a fresh client per session and the
        session wrapper disconnects it.
        """
        self._ensure_open()
        if not self.address:
            raise BleUnavailable("no Bluetooth address for this entry")
        if self.persistent and self._ble_client is not None:
            return self._ble_client
        client = NespressoBleClient(
            self.address, self.family,
            auth_token=self._auth_token, device_provider=self._ble_device,
            send_tx_level=self.send_tx_level,
            persistent=self.persistent,
            encryption_learned_callback=self._note_encryption_learned,
        )
        if self.persistent:
            self._ble_client = client
        return client

    @asynccontextmanager
    async def _ble_session(self):
        """One BLE session under the lock, with owned-client cleanup."""
        self._ensure_open()
        async with self._ble_lock:
            self._ensure_open()
            client = self._client()
            self._active_clients.add(client)
            try:
                yield client
            finally:
                self._active_clients.discard(client)
                if not self.persistent:
                    try:
                        await client.async_close()
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("BLE session close failed",
                                      exc_info=True)

    async def _refresh_after_action(self) -> None:
        if not self._closed:
            await self.async_request_refresh()

    # -- explicit user actions (button/select/number/service only) ------

    async def async_brew(self):
        """Brew with the selected type/temperature. Button press only."""
        async def run():
            async with self._ble_session() as client:
                return await client.async_brew(
                    self.brew_type, self.brew_temperature)
        result = await self._tracked(run())
        await self._refresh_after_action()
        return result

    async def async_set_water_hardness(self, level: int):
        async def run():
            async with self._ble_session() as client:
                return await client.async_set_water_hardness(level)
        readback = await self._tracked(run())
        await self._refresh_after_action()
        return readback

    async def async_set_caps_counter(self, value: int):
        async def run():
            async with self._ble_session() as client:
                return await client.async_set_caps_counter(value)
        readback = await self._tracked(run())
        await self._refresh_after_action()
        return readback

    async def async_write_raw(self, char_key: str, data: bytes) -> None:
        async def run():
            async with self._ble_session() as client:
                await client.async_write_raw(char_key, data)
        await self._tracked(run())
        await self._refresh_after_action()

    async def async_scan_wifi(self):
        async def run():
            async with self._ble_session() as client:
                return await client.async_scan_wifi()
        return await self._tracked(run())

    async def async_configure_wifi(self, market, ssid, password,
                                   security_type, connection_index=255):
        async def run():
            async with self._ble_session() as client:
                return await client.async_configure_wifi(
                    market, ssid, password, security_type,
                    connection_index)
        result = await self._tracked(run())
        await self._refresh_after_action()
        return result

    async def async_send_command(self, payload: bytes):
        async def run():
            async with self._ble_session() as client:
                return await client.async_send_command(payload)
        record = await self._tracked(run())
        self.last_command = record
        await self._refresh_after_action()
        return record
