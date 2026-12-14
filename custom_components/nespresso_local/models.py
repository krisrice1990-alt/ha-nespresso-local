"""Data model modelled on Nespresso Smart v2026.12.2 (renaudallard).

Same field names as that integration's NespressoMachineData, so entities
line up 1:1. Difference: transport is Bluetooth like Nespresso Smart (LAN probe as fallback),
and fields stay None (unknown) when the machine does not report them.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class NespressoMachineData:
    host: str
    reachable: bool = False
    open_ports: list[int] = field(default_factory=list)
    machine_state: str | None = None
    error_present: bool | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    connectivity_fw_version: str | None = None
    serial_number: str | None = None
    water_tank_empty: bool | None = None
    descaling_needed: bool | None = None
    cleaning_needed: bool | None = None
    capsule_container_full: bool | None = None
    brewing_unit_closed: bool | None = None
    wifi_status: str | None = None
    wifi_ssid: str | None = None
    iot_market_name: str | None = None
    error_code: int | None = None
    water_hardness: int | None = None
    caps_counter: int | None = None
    wifi_ip: str | None = None
    auth_required: bool = False
