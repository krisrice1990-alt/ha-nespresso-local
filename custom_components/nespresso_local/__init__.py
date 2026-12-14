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

from .ble_client import generate_auth_token, normalize_auth_token
from .const import CONF_ADDRESS, CONF_AUTH_TOKEN, DOMAIN
from .coordinator import NespressoCoordinator

PLATFORMS = ["binary_sensor", "button", "event", "number", "select", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = dict(entry.data)
    if data.get(CONF_ADDRESS) and normalize_auth_token(
        data.get(CONF_AUTH_TOKEN) or ""
    ) is None:
        # Entry added with the token left empty (or before generated
        # tokens existed): generate and persist one, like Nespresso
        # Smart, so onboarding can pair a never-paired machine. The
        # token value itself is never logged.
        data[CONF_AUTH_TOKEN] = generate_auth_token()
        hass.config_entries.async_update_entry(entry, data=data)
    coordinator = NespressoCoordinator(
        hass, data, options=dict(entry.options), entry_id=entry.entry_id)
    await coordinator.async_load_counters()
    await coordinator.async_refresh()  # tolerate asleep/unavailable at startup
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    _register_services(hass)
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _register_services(hass: HomeAssistant) -> None:
    """Read-only services (watch, reset_descaling), modelled on
    Nespresso Smart's watch. Its configure_wifi/send_command write to
    the machine beyond brew/settings and are deliberately omitted."""
    if hass.services.has_service(DOMAIN, "watch"):
        return
    import asyncio as _asyncio

    import voluptuous as vol
    from homeassistant.core import ServiceCall, SupportsResponse
    from homeassistant.helpers import config_validation as cv

    def _coordinator(call: ServiceCall):
        return hass.data.get(DOMAIN, {}).get(call.data["config_entry_id"])

    async def _watch(call: ServiceCall):
        coordinator = _coordinator(call)
        if coordinator is None:
            return {"error": "unknown config entry"}
        seconds = int(call.data.get("seconds", 60))
        seen = []
        deadline = _asyncio.get_event_loop().time() + seconds
        while _asyncio.get_event_loop().time() < deadline:
            await coordinator.async_request_refresh()
            data = coordinator.data
            seen.append(data.machine_state if data else None)
            await _asyncio.sleep(min(5, max(0, deadline
                                           - _asyncio.get_event_loop().time())))
        return {"states": seen}

    async def _reset(call: ServiceCall):
        coordinator = _coordinator(call)
        if coordinator is not None:
            coordinator.async_reset_descaling()

    hass.services.async_register(
        DOMAIN, "watch", _watch,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string,
                           vol.Optional("seconds", default=60):
                               vol.All(vol.Coerce(int), vol.Range(5, 1800))}),
        supports_response=SupportsResponse.ONLY)
    hass.services.async_register(
        DOMAIN, "reset_descaling", _reset,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string}))


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_close()
    return unloaded
