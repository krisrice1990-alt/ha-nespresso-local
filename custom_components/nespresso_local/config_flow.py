"""Config flow: automatic LAN discovery, manual host as fallback."""
from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST as HA_CONF_HOST
from homeassistant.helpers import selector

from .client import DiscoveredMachine, async_discover
from .const import DOMAIN


class NespressoLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._found: list[DiscoveredMachine] = []

    async def _create(self, host: str):
        await self.async_set_unique_id(f"{DOMAIN}_{host}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Nespresso ({host})", data={HA_CONF_HOST: host}
        )

    async def async_step_user(self, user_input=None):
        """Scan the LAN automatically; no IP entry needed."""
        self._found = await async_discover()
        likely = [d for d in self._found if d.likely]
        if len(likely) == 1:
            return await self._create(likely[0].host)
        if self._found:
            return await self.async_step_pick()
        return await self.async_step_manual()

    async def async_step_pick(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST]
            if host == "__manual__":
                return await self.async_step_manual()
            return await self._create(host)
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
            errors=errors,
        )

    async def async_step_manual(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST].strip()
            if not host:
                errors["base"] = "host_required"
            else:
                return await self._create(host)
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(HA_CONF_HOST): str}),
            errors=errors,
        )

    async def async_step_dhcp(self, discovery_info):
        """Router announced a Nespresso-like hostname."""
        return await self._create(discovery_info.ip)

    async def async_step_zeroconf(self, discovery_info):
        host = discovery_info.host
        return await self._create(host)
