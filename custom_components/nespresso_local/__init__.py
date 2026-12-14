"""Nespresso Smart Local, modelled on Nespresso Smart v2026.12.2.

Connects over Bluetooth the way Nespresso Smart does (discovery by
service UUID, status/info/Wi-Fi reads, brew button + settings on
explicit user action only), with the LAN probe as fallback for
manual/LAN entries. No automatic brewing; the only startup write is
the auth token (user-supplied, or generated for a never-paired
machine, as Nespresso Smart does). Live verification pending.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .ble_client import generate_auth_token
from .const import CONF_ADDRESS, CONF_AUTH_TOKEN, DOMAIN
from .coordinator import NespressoCoordinator

PLATFORMS = ["binary_sensor", "button", "number", "select", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = dict(entry.data)
    if data.get(CONF_ADDRESS) and not data.get(CONF_AUTH_TOKEN):
        # Entry added with the token left empty (or before generated
        # tokens existed): generate and persist one, like Nespresso
        # Smart, so onboarding can pair a never-paired machine. The
        # token value itself is never logged.
        data[CONF_AUTH_TOKEN] = generate_auth_token()
        hass.config_entries.async_update_entry(entry, data=data)
    coordinator = NespressoCoordinator(hass, data)
    await coordinator.async_refresh()  # tolerate asleep/unavailable at startup
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
