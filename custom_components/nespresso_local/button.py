"""Buttons modelled on Nespresso Smart: brew (Venus), FOTA check (VMini).

Brew fires only on an explicit press — never automatically, never at
startup. There is no documented stop/cancel command, so none is offered.
Honest limit (ble-protocol.md): the brew frame is the Expert capture
Nespresso Smart sends; only an Expert is known to brew with it, and a
Vertuo Next on fw 17.3 acknowledged it and stayed idle. The button is
offered so it can be tried on a real machine; the
machine's answer (or silence) is logged and shown, never faked.
"""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .ble_client import FAMILY_VERTUO_NEXT, FAMILY_VMINI, BleAuthError, BleUnavailable
from .const import DOMAIN
from .entity import NespressoEntity, supports_brewing

_LOGGER = logging.getLogger(__name__)

REFUSAL_TEXT = {
    "slider_not_opened": "Open and close the lever once with a fresh capsule, then try again.",
    "slider_open": "Close the lever, then try again.",
    "capsule_container_full": "Empty the capsule container, then try again.",
    "obstacle_detected": "Something blocks the lever. Check it, then try again.",
    "descaling_on": "The machine is descaling. Brew again once it has finished.",
    "last_action_not_finished": "The machine is still busy. Try again in a moment.",
    "pump_running": "The machine is still busy. Try again in a moment.",
    "motor_running": "The machine is still busy. Try again in a moment.",
    "invalid_state": "The machine is not ready to brew. Wake it and wait for ready.",
    "out_of_range": "The machine rejected the brew settings as out of range.",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = []
    if supports_brewing(entry, coordinator):
        entities.append(NespressoBrewButton(coordinator, entry))
    if coordinator.family == FAMILY_VMINI and coordinator.address:
        entities.append(NespressoFotaCheckButton(coordinator, entry))
    async_add_entities(entities)


class NespressoBrewButton(NespressoEntity, ButtonEntity):
    """Start brewing with the selected brew type/temperature."""

    _attr_translation_key = "brew"
    _attr_name = "Brew"
    _attr_icon = "mdi:coffee"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_brew"
        self._pressing = False

    async def async_press(self) -> None:
        if self._pressing:
            return  # one brew at a time; ignore duplicate presses
        self._pressing = True
        try:
            # Fresh state first: only brew a machine that says it is ready.
            await self.coordinator.async_request_refresh()
            data = self.coordinator.data
            last = self.coordinator.last_status_data
            state = data.machine_state if data else None
            if last is not None and not last.status_readable:
                if last.encryption_required:
                    if getattr(last, "encryption_inferred", False):
                        raise HomeAssistantError(
                            "Coffee maker is reachable over "
                            "Bluetooth but protected reads timed out "
                            "or were refused; an unencrypted link "
                            "is a possible cause (a dropped link or "
                            "unresponsive machine can look the "
                            "same). Wake it, keep it in range, pair "
                            "it / enable proxy active mode if "
                            "needed, then try again.")
                    raise HomeAssistantError(
                        "Coffee maker is reachable over Bluetooth but "
                        "its status is not readable because the link "
                        "is not encrypted. Pair it / enable proxy "
                        "active mode, then try again.")
                if last.auth_required:
                    raise HomeAssistantError(
                        "Coffee maker is reachable over Bluetooth but "
                        "refuses status reads: auth token/pairing key "
                        "needed. Reconfigure the entry, then try again.")
            if not data or not data.status_readable:
                raise HomeAssistantError(
                    "Coffee maker status is not readable over "
                    "Bluetooth. Wake it and keep it in range, then "
                    "try again."
                )
            if state != "ready":
                raise HomeAssistantError(
                    f"Coffee maker is '{state or 'unknown'}', not ready. "
                    "Wake it, insert a fresh capsule, close the lever, "
                    "put a cup under the spout, then press Brew."
                )
            _LOGGER.info(
                "Brewing: type=%s temperature=%s",
                self.coordinator.brew_type, self.coordinator.brew_temperature,
            )
            code, reason = await self.coordinator.async_brew()
            if code is None:
                _LOGGER.warning(
                    "Machine took the brew command but did not answer. "
                    "On a Vertuo this frame is known to be acknowledged "
                    "without brewing (see README); check the machine."
                )
                raise HomeAssistantError(
                    "Brew command sent, but the machine did not answer. "
                    "If it did not start, this model may not brew over "
                    "Bluetooth — see the README limitation."
                )
            if code == "ack":
                _LOGGER.info("Machine acknowledged the brew command")
                return
            raise HomeAssistantError(
                REFUSAL_TEXT.get(reason or code,
                                 "The machine refused the brew command.")
            )
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(f"Could not brew: {err}") from err
        finally:
            self._pressing = False


class NespressoFotaCheckButton(NespressoEntity, ButtonEntity):
    """Ask a VMini/Vertuo Up to check for a firmware update (check only)."""

    _attr_translation_key = "fota_check"
    _attr_name = "Check for firmware update"
    _attr_icon = "mdi:cellphone-arrow-down"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_fota_check"

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_write_raw("fota_command", bytes([0x00]))
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(
                f"Could not ask for an update check: {err}") from err
