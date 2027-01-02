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
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .ble_client import (
    SERVICE_UUID_TO_FAMILY,
    family_from_service_uuids,
    generate_auth_token,
    normalize_auth_token,
)
from .const import CONF_ADDRESS, CONF_AUTH_TOKEN, CONF_INSTANCE, DOMAIN
from .coordinator import NespressoCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["binary_sensor", "button", "event", "number", "select", "sensor"]

# Initial machine refresh per entry, owned here so unload can cancel
# and await it. Setup never awaits it: a stalled Bluetooth
# transaction must not hold up Home Assistant startup or the
# machine-confirm Submit that created the entry.
_INITIAL_REFRESH_TASKS: dict[str, asyncio.Task] = {}

# Instance discovery lifecycle, per instance entry: Bluetooth
# callback unsubscribers, and last discovery-flow dispatch per
# machine address (advertisements repeat constantly; a card flow
# must be started once, not on every advertisement).
_DISCOVERY_UNSUBS: dict[str, list] = {}
_DISCOVERY_DISPATCHED: dict[str, float] = {}
_DISCOVERY_REDISPATCH_SECONDS = 300.0


def _configured_machine_ids(hass: HomeAssistant) -> set[str]:
    ids = set()
    try:
        entries = hass.config_entries.async_entries(DOMAIN)
    except Exception:  # noqa: BLE001 - discovery must never break setup
        return ids
    for entry in entries or []:
        uid = getattr(entry, "unique_id", None)
        if uid:
            ids.add(str(uid).upper())
        address = (getattr(entry, "data", None) or {}).get(CONF_ADDRESS)
        if address:
            ids.add(str(address).upper())
    return ids


def _discovery_flow_in_progress(hass: HomeAssistant, address: str) -> bool:
    try:
        progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    except Exception:  # noqa: BLE001
        return False
    for flow in progress or []:
        context = flow.get("context") or {}
        uid = context.get("unique_id")
        if uid and str(uid).upper() == address.upper():
            return True
    return False


def _dispatch_discovery(hass: HomeAssistant, service_info) -> bool:
    """Start a bluetooth-source discovery flow for one machine.

    This is what makes the Discovered card: Home Assistant shows
    in-progress flows whose source is a discovery source (bluetooth)
    under Discovered at the top of Devices & services. Manifest
    matcher dispatch normally does this itself; .23 relied on that
    alone and no card appeared live, so instance setup also
    registers callbacks and replays cached advertisements through
    here. Unrelated devices, already-configured machines, and
    machines with a card already open are ignored.
    """
    family = family_from_service_uuids(
        getattr(service_info, "service_uuids", None) or [])
    address = getattr(service_info, "address", None)
    if family is None or not address:
        return False
    key = str(address).upper()
    if key in _configured_machine_ids(hass):
        return False
    if _discovery_flow_in_progress(hass, key):
        return False
    now = time.monotonic()
    last = _DISCOVERY_DISPATCHED.get(key)
    # No default of 0.0: monotonic() is seconds since boot, so on a
    # freshly booted host (now < 300) a 0.0 default would suppress
    # the very first dispatch for five minutes.
    if last is not None and now - last < _DISCOVERY_REDISPATCH_SECONDS:
        return False
    _DISCOVERY_DISPATCHED[key] = now
    _LOGGER.debug("Dispatching discovery flow for %s family=%s",
                  address, family)
    try:
        coro = hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=service_info)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Discovery dispatch failed", exc_info=True)
        _DISCOVERY_DISPATCHED.pop(key, None)
        return False
    create = getattr(hass, "async_create_task", None)
    if create is not None:
        create(coro)
    else:
        asyncio.ensure_future(coro)
    return True


async def _replay_cached_advertisements(hass: HomeAssistant) -> None:
    """Dispatch cards for machines HA Bluetooth already hears.

    Covers the advertisement heard before this instance existed or
    before matcher dispatch was registered -- exactly the gap that
    left .23 with no card. Runs in the background; instance setup
    never waits for it.
    """
    try:
        from homeassistant.components import bluetooth
        infos = bluetooth.async_discovered_service_info(
            hass, connectable=False)
    except Exception:  # noqa: BLE001 - bluetooth not loaded yet
        _LOGGER.debug("Cached advertisement replay unavailable",
                      exc_info=True)
        return
    for info in infos or []:
        _dispatch_discovery(hass, info)


def _start_discovery(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize background discovery for the instance entry.

    Registers an advertisement callback per Nespresso service UUID
    (active scanning requested, connectable not required so a
    machine heard through a passive proxy still gets a card), then
    replays cached advertisements in the background. Registration
    is synchronous and cheap; setup returns promptly either way.
    The manifest ``dependencies: ["bluetooth"]`` (same as
    Nespresso Smart) makes HA load the Bluetooth component before
    this entry sets up.
    """
    if entry.entry_id in _DISCOVERY_UNSUBS:
        return
    unsubs = []
    try:
        from homeassistant.components import bluetooth

        def _on_advertisement(service_info, change=None):
            _dispatch_discovery(hass, service_info)

        for uuid in SERVICE_UUID_TO_FAMILY:
            unsubs.append(bluetooth.async_register_callback(
                hass,
                _on_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    service_uuid=uuid, connectable=False),
                bluetooth.BluetoothScanningMode.ACTIVE,
            ))
    except Exception:  # noqa: BLE001 - manifest dispatch may still work
        _LOGGER.warning(
            "Could not register Bluetooth discovery callbacks; "
            "relying on manifest discovery dispatch", exc_info=True)
        for unsub in unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        unsubs = []
    _DISCOVERY_UNSUBS[entry.entry_id] = unsubs
    task = _create_background_task(
        hass, entry, _replay_cached_advertisements(hass),
        f"{DOMAIN} discovery replay {entry.entry_id}")
    on_unload = getattr(entry, "async_on_unload", None)
    if on_unload is not None:
        on_unload(task.cancel)


def _stop_discovery(entry: ConfigEntry) -> None:
    for unsub in _DISCOVERY_UNSUBS.pop(entry.entry_id, []):
        try:
            unsub()
        except Exception:  # noqa: BLE001
            pass


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.data.get(CONF_INSTANCE):
        # Instance entry: Submit created it and closed instantly.
        # No coordinator, entities, or platforms -- but unlike .23,
        # setup initializes the discovery lifecycle (Bluetooth
        # callbacks + cached-advertisement replay) so supported
        # machines actually appear under Discovered. Returns
        # promptly; replay runs in the background.
        _start_discovery(hass, entry)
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
        _stop_discovery(entry)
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
