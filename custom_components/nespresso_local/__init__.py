"""Nespresso Smart Local WiFi, modelled on Nespresso Smart v2026.12.2.

Same structure/entities as that custom integration, with Bluetooth
transport replaced by local Wi-Fi/LAN. Read-only: no brew button, no
selects/numbers, no startup writes. Deployment to household HA pending
approval and live verification.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_HOST, DOMAIN
from .coordinator import NespressoCoordinator

PLATFORMS = ["binary_sensor", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = NespressoCoordinator(hass, entry.data[CONF_HOST])
    await coordinator.async_refresh()  # tolerate asleep/unavailable at startup
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
