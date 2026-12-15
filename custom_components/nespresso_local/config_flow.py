"""Config flow: instance -> Submit -> automatic discovery.

Home Assistant has no parent "instance" entry for this integration
(Nespresso Smart has none either): there is one config entry per
machine. The user-visible workflow matches the requirement anyway:
Add integration shows a simple setup form first (no scanning before
Submit); submitting it automatically discovers supported machines
(advertisements carrying a Nespresso service UUID only -- unrelated
and name-only devices are ignored, already-configured machines are
excluded) and presents them to add. Machines HA hears on its own
also appear under Discovered via the manifest Bluetooth matchers
(async_step_bluetooth). Confirm takes an optional auth token, the
Nespresso Smart way; no acknowledgement checkbox.
"""
from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST as HA_CONF_HOST
from homeassistant.helpers import selector

from .ble_client import (
    FAMILY_NAMES,
    FAMILY_VERTUO_NEXT,
    family_from_service_uuids,
    normalize_auth_token,
    resolve_auth_token,
)
from .client import DiscoveredMachine
from .const import (
    CONF_ADDRESS, CONF_AUTH_TOKEN, CONF_DESCALING_CAPSULES,
    CONF_DESCALING_DAYS, CONF_FAMILY, CONF_NAME,
    CONF_PERSISTENT_CONNECTION, CONF_SCAN_INTERVAL, CONF_SEND_TX_LEVEL,
    DEFAULT_DESCALING_CAPSULES, DEFAULT_DESCALING_DAYS,
    DEFAULT_SCAN_INTERVAL, DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class NespressoOptionsFlow(config_entries.OptionsFlow):
    """Options matching Nespresso Smart's."""

    async def async_step_init(self, user_input=None):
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
        self._found: list[DiscoveredMachine] = []
        self._discovered: dict[str, object] = {}
        self._discovery_wait_seconds = 30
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

    def _bluetooth_service_infos(self):
        """Connectable advertisements HA currently hears.

        Connectable only: the coordinator connects with
        connectable=True, so an entry created from a machine only a
        non-connectable scanner can see would never answer.
        Connectable proxies count.
        """
        try:
            from homeassistant.components import bluetooth
        except ImportError:
            return []
        return bluetooth.async_discovered_service_info(
            self.hass, connectable=True
        )

    async def _discover_bluetooth_machines(self):
        """Automatically discover supported machines only.

        UUID-matched advertisements only (unrelated and name-only
        devices ignored), deduped by address, already-configured
        machines excluded so no duplicates are offered. Waits up to
        the discovery window for a sleeping machine to advertise;
        once one is found, a short grace period collects any others
        so multiple machines can be offered as a pick list.
        """
        found: dict[str, object] = {}
        wait = self._discovery_wait_seconds
        for attempt in range(wait + 1):
            for info in self._bluetooth_service_infos():
                if family_from_service_uuids(info.service_uuids):
                    found[info.address.upper()] = info
            if found and attempt >= 2:
                break
            if attempt < wait:
                await asyncio.sleep(1)
        configured = set()
        current_ids = getattr(self, "_async_current_ids", None)
        if current_ids is not None:
            configured = {str(uid).upper() for uid in current_ids()}
        return [info for uid, info in found.items()
                if uid not in configured]

    # -- Instance -> Submit -> automatic discovery --------------------
    async def async_step_user(self, user_input=None):
        """Setup form first; discovery only after Submit."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=vol.Schema({})
            )
        return await self._discover_and_present()

    async def _discover_and_present(self):
        machines = await self._discover_bluetooth_machines()
        if len(machines) == 1:
            return await self.async_step_bluetooth(machines[0])
        if machines:
            self._discovered = {
                info.address.upper(): info for info in machines
            }
            return await self.async_step_discovered()
        return await self.async_step_not_found()

    async def async_step_discovered(self, user_input=None):
        """Pick which discovered machine to add."""
        if user_input is not None:
            info = self._discovered.get(
                str(user_input[CONF_ADDRESS]).upper()
            )
            if info is not None:
                return await self.async_step_bluetooth(info)
        options = [
            selector.SelectOptionDict(
                value=uid,
                label=info.name or f"Nespresso ({uid})",
            )
            for uid, info in self._discovered.items()
        ]
        return self.async_show_form(
            step_id="discovered",
            data_schema=vol.Schema(
                {vol.Required(CONF_ADDRESS): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )}
            ),
        )

    async def async_step_not_found(self, user_input=None):
        """No machine heard: retry discovery or manual fallback.

        No IP/MAC entry is required to retry -- wake the machine
        and submit again. Manual host entry stays available as an
        explicit fallback only.
        """
        if user_input is not None:
            if user_input.get("action") == "manual":
                return await self.async_step_manual()
            return await self._discover_and_present()
        return self.async_show_form(
            step_id="not_found",
            data_schema=vol.Schema(
                {vol.Required("action", default="retry"):
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value="retry",
                                    label="Search again",
                                ),
                                selector.SelectOptionDict(
                                    value="manual",
                                    label="Enter host/IP manually",
                                ),
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )}
            ),
        )

    async def async_step_pick(self, user_input=None):
        if user_input is not None:
            host = user_input[HA_CONF_HOST]
            if host == "__manual__":
                return await self.async_step_manual()
            return await self._create_host(host)
        options = [
            selector.SelectOptionDict(value=d.host, label=d.label)
            for d in self._found
        ]
        options.append(
            selector.SelectOptionDict(
                value="__manual__", label="Not listed — enter IP manually"
            )
        )
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {vol.Required(HA_CONF_HOST): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, mode=selector.SelectSelectorMode.LIST
                    )
                )}
            ),
        )

    async def async_step_manual(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST].strip()
            if not host:
                errors["base"] = "host_required"
            else:
                return await self._create_host(host)
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(HA_CONF_HOST): str}),
            errors=errors,
        )

    async def async_step_dhcp(self, discovery_info):
        return await self._create_host(discovery_info.ip)

    async def async_step_zeroconf(self, discovery_info):
        return await self._create_host(discovery_info.host)
