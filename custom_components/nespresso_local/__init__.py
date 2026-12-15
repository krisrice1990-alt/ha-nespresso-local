"""Nespresso Local, modelled on Nespresso Smart v2026.12.2.

Connects over Bluetooth the way Nespresso Smart does (discovery by
service UUID, status/info/Wi-Fi reads, brew button + settings on
explicit user action only), with the LAN probe as fallback for
manual/LAN entries. No automatic brewing; the only startup write is
the auth token (user-supplied, or generated for a never-paired
machine, as Nespresso Smart does). Live verification pending.
"""
from __future__ import annotations

import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .ble_client import generate_auth_token, normalize_auth_token
from .const import CONF_ADDRESS, CONF_AUTH_TOKEN, CONF_INSTANCE, DOMAIN
from .coordinator import NespressoCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["binary_sensor", "button", "event", "number", "select", "sensor"]

# Initial machine refresh per entry, owned here so unload can cancel
# and await it. Setup never awaits it: a stalled Bluetooth
# transaction must not hold up Home Assistant startup or the
# machine-confirm Submit that created the entry.
_INITIAL_REFRESH_TASKS: dict[str, asyncio.Task] = {}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.data.get(CONF_INSTANCE):
        # Instance entry: Submit created it and closed; machines are
        # added separately from HA background-discovery cards. No
        # coordinator, entities, or platforms for the instance.
        return True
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
    # No machine data yet: entities start unavailable/unknown, not
    # fake-healthy, until the first background refresh succeeds.
    coordinator.last_update_success = False
    try:
        # Local storage only, no machine I/O; counters must be
        # loaded before entities read them.
        await coordinator.async_load_counters()
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        _register_services(hass)
        entry.async_on_unload(entry.add_update_listener(_options_updated))
        await hass.config_entries.async_forward_entry_setups(
            entry, PLATFORMS)
    except BaseException:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await coordinator.async_close()
        raise
    # First machine read runs in the background, owned and
    # cancellable on unload. Setup returns promptly even if the
    # Bluetooth transaction stalls: per-operation timeouts do not
    # bound the whole auth/read chain, so awaiting it here delayed
    # HA startup and machine-confirm Submit. A later success
    # updates entities and adds capability-dependent ones via
    # their coordinator listeners; failure leaves them unavailable
    # and the normal poll interval retries.
    task = _create_background_task(
        hass, entry, _initial_refresh(entry.entry_id, coordinator),
        f"{DOMAIN} initial refresh {entry.entry_id}")
    _INITIAL_REFRESH_TASKS[entry.entry_id] = task
    if task.done():  # eager start finished before registration
        _INITIAL_REFRESH_TASKS.pop(entry.entry_id, None)
    entry.async_on_unload(task.cancel)
    return True


async def _initial_refresh(entry_id: str,
                           coordinator: NespressoCoordinator) -> None:
    try:
        await coordinator.async_refresh()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - refresh normally handles these
        _LOGGER.debug("Initial refresh failed for %s", entry_id,
                      exc_info=True)
    finally:
        if _INITIAL_REFRESH_TASKS.get(entry_id) is asyncio.current_task():
            _INITIAL_REFRESH_TASKS.pop(entry_id, None)


def _create_background_task(hass: HomeAssistant, entry: ConfigEntry,
                            coro, name: str) -> asyncio.Task:
    """Entry-owned background task, with fallbacks for older HA."""
    create = getattr(entry, "async_create_background_task", None)
    if create is not None:
        return create(hass, coro, name)
    create = getattr(hass, "async_create_task", None)
    if create is not None:
        try:
            return create(coro, name)
        except TypeError:
            return create(coro)
    return asyncio.create_task(coro, name=name)


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _register_services(hass: HomeAssistant) -> None:
    """Services modelled on Nespresso Smart: watch, reset_descaling,
    scan_wifi, configure_wifi, send_command. All admin-only, like the
    reference: they rewrite the machine's network, write raw frames,
    hold the machine connected, or list nearby networks."""
    if hass.services.has_service(DOMAIN, "watch"):
        return
    import asyncio as _asyncio

    import voluptuous as vol
    from homeassistant.core import ServiceCall, SupportsResponse
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.service import async_register_admin_service

    from .ble_client import WIFI_SECURITY_TYPES, parse_command_payload

    def _coordinator(call: ServiceCall):
        coordinator = hass.data.get(DOMAIN, {}).get(
            call.data["config_entry_id"])
        if coordinator is None:
            raise ServiceValidationError(
                "No Nespresso machine is loaded under "
                f"{call.data['config_entry_id']}")
        return coordinator

    async def _watch(call: ServiceCall):
        coordinator = _coordinator(call)
        seconds = int(call.data.get("seconds", 60))
        seen = []
        deadline = _asyncio.get_event_loop().time() + seconds
        while _asyncio.get_event_loop().time() < deadline:
            await coordinator.async_request_refresh()
            data = coordinator.last_status_data or coordinator.data
            seen.append(data.machine_state if data else None)
            await _asyncio.sleep(min(5, max(0, deadline
                                           - _asyncio.get_event_loop().time())))
        last = coordinator.last_status_data
        return {
            "states": seen,
            "transport_reachable": bool(last and last.transport_reachable),
            "status_readable": bool(last and last.status_readable),
            "auth_required": bool(last and last.auth_required),
            "encryption_required": bool(
                last and last.encryption_required),
            "stale": bool(last and last.stale),
            "failure_reason": last.failure_reason if last else None,
        }

    async def _reset(call: ServiceCall):
        _coordinator(call).async_reset_descaling()


    async def _scan_wifi(call: ServiceCall):
        coordinator = _coordinator(call)
        try:
            networks = await coordinator.async_scan_wifi()
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"WiFi scan failed: {err}") from err
        return {"networks": networks}

    async def _configure_wifi(call: ServiceCall):
        coordinator = _coordinator(call)
        try:
            await coordinator.async_configure_wifi(
                call.data["market"], call.data["ssid"],
                call.data["password"],
                WIFI_SECURITY_TYPES[call.data["security"]],
                call.data["connection_index"])
        except ValueError as err:  # SSID/passphrase/market validation
            raise ServiceValidationError(str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"WiFi setup failed: {err}") from err

    async def _send_command(call: ServiceCall):
        coordinator = _coordinator(call)
        try:
            payload = parse_command_payload(call.data["payload"])
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        try:
            record = await coordinator.async_send_command(payload)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Command failed: {err}") from err
        return dict(record or {})

    async_register_admin_service(
        hass, DOMAIN, "scan_wifi", _scan_wifi,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string}),
        supports_response=SupportsResponse.ONLY)
    async_register_admin_service(
        hass, DOMAIN, "configure_wifi", _configure_wifi,
        schema=vol.Schema({
            vol.Required("config_entry_id"): cv.string,
            vol.Required("market"): vol.All(cv.string, vol.Length(min=2, max=2)),
            vol.Required("ssid"): cv.string,
            vol.Optional("password", default=""): cv.string,
            vol.Optional("security", default="wpa2"):
                vol.In(sorted(WIFI_SECURITY_TYPES)),
            vol.Optional("connection_index", default=255):
                vol.All(vol.Coerce(int), vol.Range(min=0, max=255))}))
    async_register_admin_service(
        hass, DOMAIN, "send_command", _send_command,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string,
                           vol.Required("payload"): cv.string}),
        supports_response=SupportsResponse.ONLY)
    async_register_admin_service(
        hass, DOMAIN, "watch", _watch,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string,
                           vol.Optional("seconds", default=60):
                               vol.All(vol.Coerce(int), vol.Range(5, 1800))}),
        supports_response=SupportsResponse.ONLY)
    async_register_admin_service(
        hass, DOMAIN, "reset_descaling", _reset,
        schema=vol.Schema({vol.Required("config_entry_id"): cv.string}))


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.data.get(CONF_INSTANCE):
        return True
    unloaded = await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS)
    if unloaded:
        # Cancel and await the initial-refresh task so no Bluetooth
        # work outlives the entry; coordinator close also cancels
        # any other in-flight poll/action and disconnects.
        task = _INITIAL_REFRESH_TASKS.pop(entry.entry_id, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        coordinator = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_close()
    return unloaded
