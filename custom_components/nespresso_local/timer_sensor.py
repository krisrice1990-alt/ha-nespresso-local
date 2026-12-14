"""Brewing-duration sensor, modelled on Nespresso Smart's timer_sensor.py.

Ticks every second while the machine reports a brewing state. (Their
descaling countdowns are the counter sensors in sensor.py, not timers.)
"""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.event import async_track_time_interval

from .entity import NespressoEntity
from .models import is_brew_state


class NespressoBrewingDuration(NespressoEntity, SensorEntity):
    _attr_translation_key = "brewing_duration"
    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = "s"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_brewing_duration"
        self._brew_start: float | None = None
        self._unsub: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._update_timer()

    async def async_will_remove_from_hass(self) -> None:
        self._stop()
        await super().async_will_remove_from_hass()

    def _stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _update_timer(self) -> None:
        data = self.coordinator.data
        if data is not None and is_brew_state(data.machine_state):
            if self._brew_start is None:
                self._brew_start = time.monotonic()
            if self._unsub is None:
                @callback
                def _tick(_now: Any) -> None:
                    self.async_write_ha_state()
                self._unsub = async_track_time_interval(
                    self.hass, _tick, timedelta(seconds=1))
        else:
            self._stop()
            self._brew_start = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_timer()
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> int:
        if self._brew_start is None:
            return 0
        return int(time.monotonic() - self._brew_start)
