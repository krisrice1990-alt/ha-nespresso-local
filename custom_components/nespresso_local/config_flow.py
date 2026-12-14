"""Config flow: manual host setup (no verified discovery yet)."""
from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST as HA_CONF_HOST

from .const import DOMAIN


class NespressoLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[HA_CONF_HOST].strip()
            if not host:
                errors["base"] = "host_required"
            else:
                await self.async_set_unique_id(f"{DOMAIN}_{host}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nespresso ({host})",
                    data={HA_CONF_HOST: host},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(HA_CONF_HOST): str}),
            errors=errors,
        )
