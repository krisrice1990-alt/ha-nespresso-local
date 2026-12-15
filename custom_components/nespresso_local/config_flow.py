"""Config flow: instance -> Submit -> background discovery.

Add integration shows the instance setup form; pressing Submit
creates the instance entry and closes the dialog immediately --
it never scans or waits for a machine, awake or not. Home
Assistant's background discovery (manifest Bluetooth service-UUID
matchers) independently presents supported machines as Discovered
cards at the top of Devices & services; the user adds a machine
from its card (async_step_bluetooth -> confirm, optional auth
token explained in text, no acknowledgement checkbox). One
additional config entry per machine; machine identities and
pairing credentials are unchanged.
"""
from __future__ import annotations

import logging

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
    DEFAULT_SCAN_INTERVAL, DOMAIN, INSTANCE_UNIQUE_ID,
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

    def __init__(self) -> None:
        self._ble_address: str | None = None
        self._ble_family: str | None = None
        self._ble_name: str = "Nespresso"

    async def _create_host(self, host: str):
        await self.async_set_unique_id(f"{DOMAIN}_{host}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Nespresso ({host})", data={HA_CONF_HOST: host}
        )

    # -- Bluetooth, the Nespresso Smart way ----------------------------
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
        self._ble_address = discovery_info.address
        self._ble_family = family
        self._ble_name = discovery_info.name or (
            f"Nespresso {FAMILY_NAMES.get(family, '')}".strip()
        )
        self.context["title_placeholders"] = {"name": self._ble_name}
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

    # -- Instance -> Submit (closes promptly) -------------------------
    async def async_step_user(self, user_input=None):
        """Instance setup form; Submit closes immediately.

        No scanning or waiting here, even if no machine is awake or
        in range: Home Assistant background discovery presents
        supported machines as Discovered cards independently.
        """
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=vol.Schema({})
            )
        await self.async_set_unique_id(INSTANCE_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Nespresso Local", data={CONF_INSTANCE: True}
        )

    async def async_step_dhcp(self, discovery_info):
        return await self._create_host(discovery_info.ip)

    async def async_step_zeroconf(self, discovery_info):
        return await self._create_host(discovery_info.host)
