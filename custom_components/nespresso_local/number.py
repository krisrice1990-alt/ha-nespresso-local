"""Numbers modelled on Nespresso Smart (Venus family).

Water hardness (0-4, written the app way with readback) and the
machine's own capsule counter (only when the machine reports one —
not every Venus model has it). No cup-volume or container-threshold
setting is documented in the reference, so none is offered.
Writes happen only when the user sets the number.
"""
from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .ble_client import (
    CAPS_COUNTER_MAX,
    FAMILY_VERTUO_NEXT,
    WATER_HARDNESS_MAX,
    BleAuthError,
    BleUnavailable,
)
from .const import DOMAIN
from .entity import NespressoEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = []
    if coordinator.address and coordinator.family == FAMILY_VERTUO_NEXT:
        entities.append(NespressoWaterHardness(coordinator, entry))
        added: set[str] = set()

        def _add_capsule_counter() -> None:
            # Capability may only be learned after the machine
            # recovers from a failed first refresh; add once then.
            if "caps_counter" in added:
                return
            data = coordinator.data
            if data is not None and data.caps_counter is not None:
                added.add("caps_counter")
                async_add_entities(
                    [NespressoCapsuleCounter(coordinator, entry)])

        _add_capsule_counter()
        if "caps_counter" not in added:
            entry.async_on_unload(
                coordinator.async_add_listener(_add_capsule_counter))
    async_add_entities(entities)


class NespressoWaterHardness(NespressoEntity, NumberEntity):
    _attr_translation_key = "water_hardness"
    _attr_name = "Water hardness"
    _attr_icon = "mdi:water"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = WATER_HARDNESS_MAX
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_water_hardness_setting"

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if data is None or data.water_hardness is None:
            return None
        return float(data.water_hardness)

    async def async_set_native_value(self, value: float) -> None:
        level = int(value)
        try:
            readback = await self.coordinator.async_set_water_hardness(level)
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(
                f"Could not set water hardness: {err}") from err
        if readback is not None and readback != level:
            raise HomeAssistantError(
                f"Machine kept water hardness {readback}, not {level}.")
        _LOGGER.info("Water hardness set to %d (readback %s)", level, readback)


class NespressoCapsuleCounter(NespressoEntity, NumberEntity):
    """The machine's capsule counter, correctable (e.g. after service)."""

    _attr_translation_key = "caps_counter_setting"
    _attr_name = "Capsule counter"
    _attr_icon = "mdi:counter"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = CAPS_COUNTER_MAX
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_caps_counter_setting"

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if data is None or data.caps_counter is None:
            return None
        return float(data.caps_counter)

    async def async_set_native_value(self, value: float) -> None:
        count = int(value)
        try:
            readback = await self.coordinator.async_set_caps_counter(count)
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(
                f"Could not set the capsule counter: {err}") from err
        if readback is not None and readback != count:
            raise HomeAssistantError(
                f"Machine kept capsule counter {readback}, not {count}.")
        _LOGGER.info("Capsule counter set to %d (readback %s)", count, readback)
