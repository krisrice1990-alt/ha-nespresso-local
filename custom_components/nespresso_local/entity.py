"""Base entity modelled on Nespresso Smart v2026.12.2."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    FAMILY_VERTUO_NEXT,
    VERTUO_PLATFORM_NAMES,
)
from .coordinator import NespressoCoordinator


def platform_code(entry: ConfigEntry,
                  coordinator: NespressoCoordinator) -> str | None:
    """Venus platform code from name/serial/market, if any carries one."""
    if coordinator.family != FAMILY_VERTUO_NEXT:
        return None
    data = coordinator.last_successful_data or coordinator.data
    for text in (
        entry.data.get("name") or "",
        getattr(coordinator, "machine_name", "") or "",
        entry.title or "",
        (data.serial_number if data else None) or "",
        (data.iot_market_name if data else None) or "",
    ):
        upper = text.upper()
        for code in VERTUO_PLATFORM_NAMES:
            if code in upper:
                return code
    return None


def is_expert(entry: ConfigEntry,
              coordinator: NespressoCoordinator) -> bool:
    name = " ".join((
        entry.data.get("name") or "",
        getattr(coordinator, "machine_name", "") or "",
    )).lower()
    return "expert" in name


def supports_brewing(entry: ConfigEntry,
                     coordinator: NespressoCoordinator) -> bool:
    """Whether to offer brew button/settings.

    Only an Expert is known to brew with this frame, so it is the
    only model that gets brew controls by default. Known Vertuo
    Next/Pop/Creatista platform codes acknowledge the frame and stay
    idle, and an unknown Venus platform is unverified: both get no
    brew controls unless the user explicitly opts in with
    force_brew_button, accepting that the command is experimental
    on their model and may be acknowledged without brewing.
    """
    if coordinator.family != FAMILY_VERTUO_NEXT or not coordinator.address:
        return False
    return is_expert(entry, coordinator) or coordinator.force_brew_button


class NespressoEntity(CoordinatorEntity[NespressoCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NespressoCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.host)},
            name="Nespresso Smart Local",
            manufacturer="Nespresso",
            model="Vertuo",
        )
