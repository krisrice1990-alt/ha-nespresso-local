"""Binary sensors modelled on Nespresso Smart (same keys, family-gated)."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import NespressoEntity
from .sensor import _has_milk_unit

ALL = frozenset({"barista", "vertuo_next", "vmini"})
V = frozenset({"vertuo_next"})
VM = frozenset({"vmini"})
B = frozenset({"barista"})


@dataclass(frozen=True, kw_only=True)
class NespressoBinarySensorDescription(BinarySensorEntityDescription):
    families: frozenset = ALL
    milk_only: bool = False
    invert: bool = False
    attr: str | None = None


def _d(key, name, families=ALL, **kw):
    return NespressoBinarySensorDescription(
        key=key, translation_key=key, name=name, families=families, **kw)


PROBLEM = BinarySensorDeviceClass.PROBLEM
RUNNING = BinarySensorDeviceClass.RUNNING
DIAGNOSTIC_KEYS = frozenset({
    "reachable", "status_readable", "auth_required",
    "encryption_required",
})
BINARY_SENSOR_DESCRIPTIONS = (
    _d("reachable", "Reachable", ALL,
       device_class=BinarySensorDeviceClass.CONNECTIVITY,
       entity_category=EntityCategory.DIAGNOSTIC,
       attr="transport_reachable"),
    _d("status_readable", "Status readable", ALL,
       device_class=BinarySensorDeviceClass.CONNECTIVITY,
       entity_category=EntityCategory.DIAGNOSTIC),
    _d("auth_required", "Auth required", ALL, device_class=PROBLEM,
       entity_category=EntityCategory.DIAGNOSTIC),
    _d("encryption_required", "Encryption required", ALL,
       device_class=PROBLEM,
       entity_category=EntityCategory.DIAGNOSTIC),
    _d("error_present", "Error", ALL, device_class=PROBLEM),
    _d("water_tank_empty", "Water tank empty", V, device_class=PROBLEM,
       icon="mdi:cup-water"),
    _d("descaling_needed", "Descaling needed", V | VM, device_class=PROBLEM,
       icon="mdi:alert-circle-outline"),
    _d("cleaning_needed", "Cleaning needed", V, device_class=PROBLEM,
       icon="mdi:broom"),
    _d("capsule_container_full", "Capsule container full", V,
       device_class=PROBLEM, icon="mdi:delete-variant"),
    _d("brewing_unit_open", "Brewing unit open", V,
       device_class=BinarySensorDeviceClass.OPENING, icon="mdi:coffee-maker",
       invert=True, attr="brewing_unit_closed"),
    _d("induction_heating", "Induction heating", B, device_class=RUNNING,
       icon="mdi:radiator"),
    _d("milk_frother_running", "Milk frother running", V, device_class=RUNNING,
       icon="mdi:blender", milk_only=True),
    _d("led_signaling", "LED signaling", V, icon="mdi:led-on",
       entity_category=EntityCategory.DIAGNOSTIC),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    family = coordinator.family or "vertuo_next"
    async_add_entities(
        NespressoBinarySensor(coordinator, entry, d)
        for d in BINARY_SENSOR_DESCRIPTIONS
        if family in d.families and not d.milk_only)
    milk_descriptions = [d for d in BINARY_SENSOR_DESCRIPTIONS
                         if family in d.families and d.milk_only]
    if milk_descriptions:
        added: set[str] = set()

        def _add_milk_binary_sensors() -> None:
            # Milk capability may only be learned after the machine
            # recovers from a failed first refresh; add once then.
            if added or not _has_milk_unit(entry, coordinator):
                return
            new = [NespressoBinarySensor(coordinator, entry, d)
                   for d in milk_descriptions if d.key not in added]
            added.update(d.key for d in milk_descriptions)
            if new:
                async_add_entities(new)

        _add_milk_binary_sensors()
        if not added:
            entry.async_on_unload(coordinator.async_add_listener(
                _add_milk_binary_sensors))


class NespressoBinarySensor(NespressoEntity, BinarySensorEntity):
    def __init__(self, coordinator, entry, description) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def available(self) -> bool:
        # Transport/auth/encryption diagnostics describe the latest
        # attempt, so they stay visible exactly when machine-status
        # entities go unavailable. Other binary sensors follow the
        # coordinator update success like the reference.
        if self.entity_description.key in DIAGNOSTIC_KEYS:
            return self.coordinator.last_status_data is not None
        return super().available

    @property
    def is_on(self) -> bool | None:
        if self.entity_description.key in DIAGNOSTIC_KEYS:
            data = self.coordinator.last_status_data
        else:
            data = self.coordinator.data
        if data is None:
            return None
        attr = self.entity_description.attr or self.entity_description.key
        value = getattr(data, attr, None)
        if value is None:
            return None
        return not value if self.entity_description.invert else value
