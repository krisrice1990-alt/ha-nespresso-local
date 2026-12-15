"""Selects modelled on Nespresso Smart.

Venus: brew type + temperature (stored locally, used by the brew button,
same as Nespresso Smart — the machine has no such setting to write).
Barista: recipe + language, written to the machine on selection.
No power-save/auto-off select exists in the reference or protocol doc
(the APO/standby bytes are never read or set by the app), so none here.
"""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .ble_client import (
    BARISTA_LANGUAGES,
    BARISTA_RECIPES,
    BREW_TEMPERATURES,
    BREW_TYPES,
    FAMILY_BARISTA,
    FAMILY_VERTUO_NEXT,
    BleAuthError,
    BleUnavailable,
)
from .const import DOMAIN
from .entity import NespressoEntity, supports_brewing

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SelectEntity] = []
    if supports_brewing(entry, coordinator):
        entities += [
            NespressoBrewTypeSelect(coordinator, entry),
            NespressoBrewTemperatureSelect(coordinator, entry),
        ]
    if coordinator.address and coordinator.family == FAMILY_BARISTA:
        entities += [
            NespressoRecipeSelect(coordinator, entry),
            NespressoLanguageSelect(coordinator, entry),
        ]
    async_add_entities(entities)


class NespressoBrewTypeSelect(NespressoEntity, SelectEntity):
    _attr_translation_key = "brew_type"
    _attr_name = "Brew type"
    _attr_icon = "mdi:coffee"
    _attr_options = list(BREW_TYPES)

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_brew_type"
        self._attr_current_option = coordinator.brew_type

    @property
    def available(self) -> bool:
        """Local selection; valid even when machine status is not."""
        return True

    async def async_select_option(self, option: str) -> None:
        self.coordinator.brew_type = option
        self._attr_current_option = option
        self.async_write_ha_state()


class NespressoBrewTemperatureSelect(NespressoEntity, SelectEntity):
    _attr_translation_key = "brew_temperature"
    _attr_name = "Brew temperature"
    _attr_icon = "mdi:thermometer"
    _attr_options = list(BREW_TEMPERATURES)

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_brew_temperature"
        self._attr_current_option = coordinator.brew_temperature

    @property
    def available(self) -> bool:
        """Local selection; valid even when machine status is not."""
        return True

    async def async_select_option(self, option: str) -> None:
        self.coordinator.brew_temperature = option
        self._attr_current_option = option
        self.async_write_ha_state()


class NespressoRecipeSelect(NespressoEntity, SelectEntity):
    """Barista recipe, written to the machine when selected."""

    _attr_translation_key = "recipe"
    _attr_name = "Recipe"
    _attr_icon = "mdi:coffee"
    _attr_options = BARISTA_RECIPES

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_recipe"
        self._attr_current_option = None

    async def async_select_option(self, option: str) -> None:
        try:
            await self.coordinator.async_write_raw(
                "recipe_selection", bytes([BARISTA_RECIPES.index(option)]))
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(f"Could not set the recipe: {err}") from err
        self._attr_current_option = option
        self.async_write_ha_state()


class NespressoLanguageSelect(NespressoEntity, SelectEntity):
    """Barista language, written to the machine when selected."""

    _attr_translation_key = "language"
    _attr_name = "Language"
    _attr_icon = "mdi:translate"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = BARISTA_LANGUAGES

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_language"
        self._attr_current_option = None

    async def async_select_option(self, option: str) -> None:
        try:
            await self.coordinator.async_write_raw(
                "language", option.encode("ascii"))
        except (BleUnavailable, BleAuthError) as err:
            raise HomeAssistantError(f"Could not set the language: {err}") from err
        self._attr_current_option = option
        self.async_write_ha_state()
