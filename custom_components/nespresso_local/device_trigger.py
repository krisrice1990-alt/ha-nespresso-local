"""Device triggers, modelled on Nespresso Smart's device_trigger.py.

The coordinator fires "<domain>_state_change" bus events with
{device_id, type}; these triggers attach to them.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_PLATFORM, CONF_TYPE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import CONF_FAMILY, DOMAIN, TRIGGER_TYPES

# Flags a family never reports, so the trigger could never fire.
NEVER_RAISED = {
    "barista": frozenset({"descaling_needed", "water_tank_empty"}),
    "vmini": frozenset({"water_tank_empty"}),
}
TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(TRIGGER_TYPES)})


async def async_get_triggers(hass: HomeAssistant,
                             device_id: str) -> list[dict[str, Any]]:
    device = dr.async_get(hass).async_get(device_id)
    if device is None or not any(i[0] == DOMAIN for i in device.identifiers):
        return []
    never: frozenset[str] = frozenset()
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.domain == DOMAIN:
            never = NEVER_RAISED.get(entry.data.get(CONF_FAMILY), never)
    return [{CONF_PLATFORM: "device", CONF_DEVICE_ID: device_id,
             CONF_DOMAIN: DOMAIN, CONF_TYPE: t}
            for t in TRIGGER_TYPES if t not in never]


async def async_attach_trigger(hass: HomeAssistant, config: ConfigType,
                               action: TriggerActionType,
                               trigger_info: TriggerInfo) -> CALLBACK_TYPE:
    event_config = event_trigger.TRIGGER_SCHEMA({
        event_trigger.CONF_PLATFORM: "event",
        event_trigger.CONF_EVENT_TYPE: f"{DOMAIN}_state_change",
        event_trigger.CONF_EVENT_DATA: {
            CONF_DEVICE_ID: config[CONF_DEVICE_ID],
            CONF_TYPE: config[CONF_TYPE],
        },
    })
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device")
