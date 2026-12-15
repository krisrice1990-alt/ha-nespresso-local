"""Sensors modelled on Nespresso Smart (same keys, family-gated).

Counter sensors (brew_total etc.) live on the coordinator, counted
from state transitions, like Nespresso Smart. Unknown stays unknown.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN
from .entity import NespressoEntity
from .timer_sensor import NespressoBrewingDuration

ALL = frozenset({"barista", "vertuo_next", "vmini"})
BV = frozenset({"barista", "vertuo_next"})
V = frozenset({"vertuo_next"})
VM = frozenset({"vmini"})
B = frozenset({"barista"})
COUNTER_FAMILIES = frozenset({"vertuo_next", "vmini"})


@dataclass(frozen=True, kw_only=True)
class NespressoSensorDescription(SensorEntityDescription):
    families: frozenset = ALL
    milk_only: bool = False


def _d(key, name, families=ALL, **kw):
    return NespressoSensorDescription(
        key=key, translation_key=key, name=name, families=families, **kw)


DIAG = EntityCategory.DIAGNOSTIC
SENSOR_DESCRIPTIONS = (
    _d("machine_state", "Machine state", BV, icon="mdi:coffee-maker"),
    _d("machine_state", "Machine state", VM, icon="mdi:coffee-maker"),
    _d("firmware_version", "Firmware version", ALL, icon="mdi:chip", entity_category=DIAG),
    _d("hardware_version", "Hardware version", BV, icon="mdi:chip", entity_category=DIAG),
    _d("recipe_count", "Recipe count", B, icon="mdi:book-open-variant", entity_category=DIAG),
    _d("profile_version", "Profile version", BV, icon="mdi:information-outline", entity_category=DIAG),
    _d("bootloader_version", "Bootloader version", BV, icon="mdi:chip", entity_category=DIAG),
    _d("bluetooth_version", "Bluetooth version", B, icon="mdi:bluetooth", entity_category=DIAG),
    _d("recipe_db_version", "Recipe database version", V, icon="mdi:database-outline", entity_category=DIAG),
    _d("connectivity_fw_version", "Connectivity firmware", V, icon="mdi:wifi", entity_category=DIAG),
    _d("error_code", "Error code", V, icon="mdi:alert-outline", entity_category=DIAG),
    _d("error_list_code", "Error list code", V, icon="mdi:alert-outline", entity_category=DIAG),
    _d("wifi_status", "Wi-Fi status", V, icon="mdi:wifi", entity_category=DIAG),
    _d("wifi_ssid", "Wi-Fi SSID", V, icon="mdi:wifi-cog", entity_category=DIAG),
    _d("iot_market_name", "IoT market", V, icon="mdi:earth", entity_category=DIAG),
    _d("milk_unit_state", "Milk unit state", V, icon="mdi:blender", milk_only=True),
    _d("shadow_data", "Shadow data", VM, icon="mdi:cloud-outline",
       entity_category=DIAG, entity_registry_enabled_default=False),
    _d("fota_status", "Firmware update status", VM, icon="mdi:cellphone-arrow-down", entity_category=DIAG),
    _d("fota_progress", "Firmware update progress", VM, icon="mdi:progress-download", entity_category=DIAG),
    _d("water_hardness", "Water hardness", VM, icon="mdi:water", entity_category=DIAG),
    _d("error_code_text", "Error code", VM, icon="mdi:alert-circle-outline", entity_category=DIAG),
    _d("open_ports", "Open LAN ports", ALL, entity_category=DIAG),
)

COUNTER_DESCRIPTIONS = (
    _d("brew_total", "Brew total", COUNTER_FAMILIES, icon="mdi:coffee",
       state_class=SensorStateClass.TOTAL_INCREASING),
    _d("brews_since_descaling", "Brews since descaling", COUNTER_FAMILIES,
       icon="mdi:coffee-outline", state_class=SensorStateClass.TOTAL_INCREASING),
    _d("brews_until_descaling", "Brews until descaling", COUNTER_FAMILIES,
       icon="mdi:coffee-off-outline"),
    _d("days_until_descaling", "Days until descaling", COUNTER_FAMILIES,
       icon="mdi:calendar-clock", native_unit_of_measurement="d"),
)


def _has_milk_unit(entry, coordinator) -> bool:
    name = (entry.data.get("name") or entry.title or "").lower()
    if "creatista" in name or "lattissima" in name:
        return True
    data = coordinator.data
    return bool(data and data.milk_unit_state
                and data.milk_unit_state not in ("offline", "unknown"))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    family = coordinator.family or "vertuo_next"
    milk = _has_milk_unit(entry, coordinator)
    entities = [NespressoSensor(coordinator, entry, d)
                for d in SENSOR_DESCRIPTIONS
                if family in d.families and (milk or not d.milk_only)
                and not d.milk_only]
    milk_descriptions = [d for d in SENSOR_DESCRIPTIONS
                         if family in d.families and d.milk_only]
    if milk_descriptions:
        added: set[str] = set()

        def _add_milk_sensors() -> None:
            # Milk capability may only be learned after the machine
            # recovers from a failed first refresh; add once then.
            if added or not _has_milk_unit(entry, coordinator):
                return
            new = [NespressoSensor(coordinator, entry, d)
                   for d in milk_descriptions if d.key not in added]
            added.update(d.key for d in milk_descriptions)
            if new:
                async_add_entities(new)

        _add_milk_sensors()
        if not added:
            entry.async_on_unload(
                coordinator.async_add_listener(_add_milk_sensors))
    if family in BV:
        entities.append(NespressoBrewingDuration(coordinator, entry))
    entities.extend(NespressoCounterSensor(coordinator, entry, d)
                    for d in COUNTER_DESCRIPTIONS if family in d.families)
    async_add_entities(entities)


class NespressoSensor(NespressoEntity, SensorEntity):
    def __init__(self, coordinator, entry, description) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def available(self) -> bool:
        if self.entity_description.key == "open_ports":
            return self.coordinator.last_status_data is not None
        return super().available

    @property
    def native_value(self):
        if self.entity_description.key == "open_ports":
            data = self.coordinator.last_status_data
        else:
            data = self.coordinator.data
        if data is None:
            return None
        if self.entity_description.key == "open_ports":
            return ",".join(str(p) for p in data.open_ports) or "none"
        value = getattr(data, self.entity_description.key, None)
        if self.entity_description.key == "shadow_data" and value:
            return value[:255]
        return value


class NespressoCounterSensor(NespressoEntity, SensorEntity):
    """Coordinator counters; valid even when the machine is unreachable."""

    def __init__(self, coordinator, entry, description) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(
            self.hass, self._tick, timedelta(hours=1)))

    @callback
    def _tick(self, _now) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self):
        return getattr(self.coordinator, self.entity_description.key, None)

    @property
    def extra_state_attributes(self):
        if self.entity_description.key not in (
                "brews_since_descaling", "brews_until_descaling",
                "days_until_descaling"):
            return None
        # Until a descaling/reset is recorded the baseline is
        # unknown and these counters stay unknown; the configured
        # capsule/day thresholds are reminder estimates, not
        # measured maintenance history.
        return {
            "days_since_descaling": self.coordinator.days_since_descaling,
            "descaling_baseline_known":
                self.coordinator.descaling_baseline_known,
            "threshold_is_estimate": True,
        }
