"""State-change event entity, modelled on Nespresso Smart's event.py."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ALL_STATE_NAMES, DOMAIN
from .entity import NespressoEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    if coordinator.family in ("barista", "vertuo_next"):
        async_add_entities([NespressoStateChangeEvent(coordinator, entry)])


class NespressoStateChangeEvent(NespressoEntity, EventEntity):
    _attr_translation_key = "state_change"
    _attr_event_types = ALL_STATE_NAMES

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_state_change"
        data = coordinator.data
        self._last_state = data.machine_state if data else None

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data
        if data is not None:
            new = data.machine_state
            if self._last_state is not None and new and new != self._last_state:
                self._trigger_event(new, {"previous": self._last_state})
            if new:
                self._last_state = new
        self.async_write_ha_state()
