"""Diagnostics, modelled on Nespresso Smart v2026.12.2. Host redacted."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    return {
        "entry": {"title": entry.title, "family": entry.data.get("family")},
        "transport": "bluetooth" if entry.data.get("address") else "lan",
        "auth_required": data.auth_required if data else None,
        "reachable": data.reachable if data else None,
        "open_ports": data.open_ports if data else [],
        "machine_state": data.machine_state if data else None,
        "wifi_status": data.wifi_status if data else None,
        "protocol_verified": False,  # BLE layouts modelled, live test pending
    }
