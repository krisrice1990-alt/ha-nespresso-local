"""Diagnostics: never includes auth token, Wi-Fi password, or address."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    data = None
    if coordinator is not None:
        data = coordinator.last_status_data or coordinator.data
    return {
        "family": coordinator.family if coordinator else None,
        "transport": "bluetooth" if coordinator and coordinator.address
        else "lan",
        "transport_reachable": bool(data and data.transport_reachable),
        "reachable": bool(data and data.reachable),
        "status_readable": bool(data and data.status_readable),
        "auth_required": bool(data and data.auth_required),
        "encryption_required": bool(data and data.encryption_required),
        "stale": bool(data and data.stale),
        "failure_reason": data.failure_reason if data else None,
        "last_update_success": bool(
            coordinator and coordinator.last_update_success),
        "open_ports": list(data.open_ports) if data else [],
        "machine_state": data.machine_state if data else None,
        "wifi_status": data.wifi_status if data else None,
        "protocol_verified": bool(data and data.status_readable),
        "options": {
            "persistent_connection": bool(
                coordinator and coordinator.persistent),
            "send_tx_level": bool(
                coordinator and coordinator.send_tx_level),
            "force_brew_button": bool(
                coordinator and coordinator.force_brew_button),
        },
        "counters": {
            "brew_total": coordinator.brew_total if coordinator else None,
            "brews_since_descaling": (
                coordinator.brews_since_descaling if coordinator else None),
        },
    }
