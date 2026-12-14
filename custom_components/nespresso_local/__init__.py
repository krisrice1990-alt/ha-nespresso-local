"""Nespresso Smart Local, modelled on Nespresso Smart v2026.12.2.

Connects over Bluetooth the way Nespresso Smart does (discovery by
service UUID, status/info/Wi-Fi reads, brew button + settings on
explicit user action only), with the LAN probe as fallback for
manual/LAN entries. No automatic brewing, no startup writes except a
user-supplied auth token. Live verification pending.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import NespressoCoordinator

PLATFORMS = ["binary_sensor", "button", "number", "select", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = NespressoCoordinator(hass, dict(entry.data))
    await coordinator.async_refresh()  # tolerate asleep/unavailable at startup
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
