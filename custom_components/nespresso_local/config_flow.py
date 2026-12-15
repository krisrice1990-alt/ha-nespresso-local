"""Config flow: instance -> Submit -> Discovered -> token login.

Uncle's required workflow, and the Nespresso Smart login:

1. Add integration shows one form. Submit completes instantly --
   no Bluetooth search in the dialog, no picker, no waiting for an
   advertisement -- and creates the single Nespresso Local instance
   entry.
2. Instance setup (see __init__.py) initializes the background
   discovery lifecycle: it registers Bluetooth advertisement
   callbacks for the Nespresso service UUIDs and replays
   advertisements Home Assistant has already heard, starting a
   bluetooth-source discovery flow for each supported machine.
   Manifest Bluetooth matchers (identical to Nespresso Smart) let
   Home Assistant's own discovery dispatch do the same. Either way
   the machine appears under Discovered at the top of
   Devices & services, independently of the initial dialog.
3. Tapping the Discovered card lands on bluetooth_confirm, the
   Nespresso Smart token login with its exact wording and no
   checkbox. Submit creates the machine entry; setup does not wait
   for the first Bluetooth read (.24 background refresh).

Nespresso Smart itself has no instance entry -- one entry per
machine, discovered purely by manifest matchers. The instance here
exists only because the required workflow starts with Add
integration -> Submit, and because in .23 that empty instance
initialized nothing, so no Discovered card ever appeared live.
"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant import config_entries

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

    def _adopt(self, address, family, name):
        self._ble_address = address
        self._ble_family = family
        self._ble_name = name or (
            f"Nespresso {FAMILY_NAMES.get(family, '')}".strip()
        )
        self.context["title_placeholders"] = {"name": self._ble_name}

    async def async_step_user(self, user_input=None):
        """Add integration: one form, Submit completes instantly.

        No search, no picker, no advertisement wait here, even if
        no machine is awake or in range. Creating the instance
        entry is what starts background discovery (instance setup
        registers the Bluetooth callbacks and replays cached
        advertisements); supported machines then appear under
        Discovered on their own.
        """
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=vol.Schema({}),
                errors={},
                description_placeholders={},
            )
        await self.async_set_unique_id(INSTANCE_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Nespresso Local", data={CONF_INSTANCE: True})

    async def async_step_bluetooth(self, discovery_info):
        """Discovered card: HA heard a Nespresso advertisement.

        Reached via manifest Bluetooth matchers or via the instance
        discovery lifecycle dispatching a bluetooth-source flow.
        Only supported Nespresso service UUIDs get a card; unrelated
        devices and already-configured machines never do.
        """
        family = family_from_service_uuids(discovery_info.service_uuids)
        if family is None:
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
        """Nespresso Smart token login, exact wording, no checkbox."""
        if not self._ble_address:
            return self.async_abort(reason="not_supported")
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
