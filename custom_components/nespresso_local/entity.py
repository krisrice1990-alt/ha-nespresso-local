"""Base entity modelled on Nespresso Smart v2026.12.2."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    FAMILY_BARISTA,
    FAMILY_VERTUO_NEXT,
    FAMILY_VMINI,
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

    Only an identified Expert is known to brew with this frame, so
    it is the only model that gets brew controls. Known Vertuo
    Next/Pop/Creatista platform codes acknowledge the frame and stay
    idle, and an unknown Venus platform is unverified: neither gets
    brew controls, and there is no opt-in for them.
    """
    if coordinator.family != FAMILY_VERTUO_NEXT or not coordinator.address:
        return False
    return is_expert(entry, coordinator)


def device_model(entry: ConfigEntry,
                 coordinator: NespressoCoordinator) -> str:
    """Model label from known family/platform only.

    A platform code or Expert name identifies the model; otherwise
    only the protocol family is known, so say that and no more.
    """
    if coordinator.family == FAMILY_BARISTA:
        return "Barista"
    if coordinator.family == FAMILY_VMINI:
        return "VMini"
    if coordinator.family == FAMILY_VERTUO_NEXT:
        if is_expert(entry, coordinator):
            return "Vertuo Expert"
        code = platform_code(entry, coordinator)
        if code:
            return VERTUO_PLATFORM_NAMES[code]
        return "Vertuo"
    return "Coffee maker"


def device_name(entry: ConfigEntry,
                coordinator: NespressoCoordinator) -> str:
    """Default device label: discovered machine name if we have one."""
    for name in (getattr(coordinator, "machine_name", "") or "",
                 entry.data.get("name") or "",
                 entry.title or ""):
        if name.strip():
            return name.strip()
    return "Nespresso Local"


class NespressoEntity(CoordinatorEntity[NespressoCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NespressoCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.host)},
            name=device_name(entry, coordinator),
            manufacturer="Nespresso",
            model=device_model(entry, coordinator),
        )
