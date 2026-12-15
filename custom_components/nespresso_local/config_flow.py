"""Config flow: find the machine, then Nespresso Smart login.

Add integration actively searches Bluetooth (connectable
advertisements carrying a Nespresso service UUID only; unrelated
devices and already-configured machines are ignored), then shows
the bluetooth_confirm login/token screen with Nespresso Smart's
exact wording. Manifest Bluetooth matchers also let Home Assistant
present a Discovered card, which lands on the same login screen.
No instance, no checkbox.
"""
from __future__ import annotations

import asyncio
import logging
import time

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST as HA_CONF_HOST

from .ble_client import (
    FAMILY_NAMES,
    FAMILY_VERTUO_NEXT,
    family_from_service_uuids,
    normalize_auth_token,
    resolve_auth_token,
)
from .const import (
    CONF_ADDRESS, CONF_AUTH_TOKEN, CONF_DESCALING_CAPSULES,
    CONF_DESCALING_DAYS, CONF_FAMILY, CONF_INSTANCE, CONF_NAME,
    CONF_PERSISTENT_CONNECTION, CONF_SCAN_INTERVAL, CONF_SEND_TX_LEVEL,
    DEFAULT_DESCALING_CAPSULES, DEFAULT_DESCALING_DAYS,
    DEFAULT_SCAN_INTERVAL, DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class NespressoOptionsFlow(config_entries.OptionsFlow):
    """Options matching Nespresso Smart's."""

    async def async_step_init(self, user_input=None):
        entry = getattr(self, "config_entry", None)
        if entry is not None and entry.data.get(CONF_INSTANCE):
            # Instance entry has no machine options.
            return self.async_create_entry(data={})
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(CONF_SCAN_INTERVAL, default=opts.get(
                    CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)):
                    vol.All(vol.Coerce(int), vol.Range(min=10, max=600)),
                vol.Required(CONF_PERSISTENT_CONNECTION, default=opts.get(
                    CONF_PERSISTENT_CONNECTION, False)): bool,
                vol.Required(CONF_SEND_TX_LEVEL, default=opts.get(
                    CONF_SEND_TX_LEVEL, True)): bool,
                vol.Required(CONF_DESCALING_CAPSULES, default=opts.get(
                    CONF_DESCALING_CAPSULES, DEFAULT_DESCALING_CAPSULES)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=10000)),
                vol.Required(CONF_DESCALING_DAYS, default=opts.get(
                    CONF_DESCALING_DAYS, DEFAULT_DESCALING_DAYS)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=3650)),
            }))


class NespressoLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry):
        return NespressoOptionsFlow()

    # Active-search budget for Add integration (seconds).
    _search_timeout = 30.0
    _search_poll = 0.5

    def __init__(self) -> None:
        self._ble_address: str | None = None
        self._ble_family: str | None = None
        self._ble_name: str = "Nespresso"
        self._found: dict[str, tuple[str, str]] = {}

    async def _create_host(self, host: str):
        await self.async_set_unique_id(f"{DOMAIN}_{host}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Nespresso ({host})", data={HA_CONF_HOST: host}
        )

    # -- Bluetooth, the Nespresso Smart way ----------------------------
    def _adopt(self, address, family, name):
        self._ble_address = address
        self._ble_family = family
        self._ble_name = name or (
            f"Nespresso {FAMILY_NAMES.get(family, '')}".strip()
        )
        self.context["title_placeholders"] = {"name": self._ble_name}

    def _scan_once(self):
        """Nespresso machines HA Bluetooth currently hears (connectable)."""
        try:
            from homeassistant.components import bluetooth
        except Exception:  # Bluetooth integration unavailable
            return {}
        found = {}
        configured = {str(i).upper() for i in self._async_current_ids()}
        try:
            infos = bluetooth.async_discovered_service_info(
                self.hass, connectable=True)
        except Exception:
            _LOGGER.debug("Bluetooth scan unavailable", exc_info=True)
            return {}
        for info in infos or []:
            family = family_from_service_uuids(
                getattr(info, "service_uuids", None) or [])
            if family is None:
                continue  # unrelated device: never shown
            address = getattr(info, "address", None)
            if not address or address.upper() in configured:
                continue  # already configured: no duplicate
            if getattr(info, "connectable", True) is False:
                continue
            found[address.upper()] = (
                address, family, getattr(info, "name", None))
        return found

    async def _search_bluetooth_machines(self):
        """Actively search up to the budget; return as soon as found."""
        deadline = time.monotonic() + self._search_timeout
        while True:
            found = self._scan_once()
            if found:
                return found
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {}
            await asyncio.sleep(min(self._search_poll, remaining))

    async def _present_found(self, found):
        self._found = found
        if len(found) == 1:
            address, family, name = next(iter(found.values()))
            await self.async_set_unique_id(address.upper())
            self._abort_if_unique_id_configured()
            self._adopt(address, family, name)
            return await self.async_step_bluetooth_confirm()
        return await self.async_step_pick()

    async def async_step_pick(self, user_input=None):
        """Several machines found: pick one, then the login screen."""
        if user_input is not None:
            picked = self._found.get(
                str(user_input.get(CONF_ADDRESS, "")).upper())
            if picked is not None:
                address, family, name = picked
                await self.async_set_unique_id(address.upper())
                self._abort_if_unique_id_configured()
                self._adopt(address, family, name)
                return await self.async_step_bluetooth_confirm()
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema({
                vol.Required(CONF_ADDRESS): vol.In({
                    addr: (name or f"Nespresso {FAMILY_NAMES.get(fam, '')}".strip())
                    for addr, fam, name in self._found.values()
                }),
            }),
        )

    async def async_step_not_found(self, user_input=None):
        """Readable retry screen; Submit searches again."""
        if user_input is not None:
            found = await self._search_bluetooth_machines()
            if found:
                return await self._present_found(found)
        return self.async_show_form(
            step_id="not_found", data_schema=vol.Schema({}))

    async def async_step_bluetooth(self, discovery_info):
        """HA heard a Nespresso advertisement (manifest matchers)."""
        family = family_from_service_uuids(discovery_info.service_uuids)
        if family is None:
            # Not a supported Nespresso advertisement; never show it.
            return self.async_abort(reason="not_supported")
        _LOGGER.debug(
            "BLE discovery %s name=%r family=%s",
            discovery_info.address, discovery_info.name, family,
        )
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._adopt(discovery_info.address, family, discovery_info.name)
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input=None):
        errors = {}
        if user_input is not None:
            # Empty = never paired: generate our own token (stored in
            # the entry, onboarded on first poll), like Nespresso Smart.
            auth = resolve_auth_token(user_input.get(CONF_AUTH_TOKEN))
            if auth is None:
                errors[CONF_AUTH_TOKEN] = "invalid_auth_token"
            else:
                data = {
                    CONF_ADDRESS: self._ble_address,
                    CONF_FAMILY: self._ble_family or FAMILY_VERTUO_NEXT,
                    CONF_NAME: self._ble_name,
                    CONF_AUTH_TOKEN: auth,
                }
                return self.async_create_entry(title=self._ble_name, data=data)
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": self._ble_name},
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({
                    vol.Optional(CONF_AUTH_TOKEN, default=""): str,
                }),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        """Replace the stored auth token, like Nespresso Smart."""
        entry = self._get_reconfigure_entry()
        if entry.data.get(CONF_INSTANCE):
            return self.async_abort(reason="instance_no_token")
        errors = {}
        if user_input is not None:
            auth = normalize_auth_token(user_input.get(CONF_AUTH_TOKEN) or "")
            if auth is None:
                errors[CONF_AUTH_TOKEN] = "invalid_auth_token"
            else:
                data = {**entry.data, CONF_AUTH_TOKEN: auth}
                if entry.update_listeners:
                    return self.async_update_and_abort(entry, data=data)
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reconfigure",
            description_placeholders={
                "name": entry.data.get(CONF_NAME) or entry.title
            },
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_AUTH_TOKEN): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_user(self, user_input=None):
        """Add integration: actively search, then the login screen."""
        found = await self._search_bluetooth_machines()
        if not found:
            return await self.async_step_not_found()
        return await self._present_found(found)

    async def async_step_dhcp(self, discovery_info):
        return await self._create_host(discovery_info.ip)

    async def async_step_zeroconf(self, discovery_info):
        return await self._create_host(discovery_info.host)
