"""Standalone read-only LAN client for Nespresso Vertuo machines.

No local protocol has been verified on real hardware yet (2026-12-14).
This client therefore only reports what can be observed without sending
machine commands: whether the host answers on the LAN and which common
TCP ports are open. Status fields stay None (unknown) until a verified
local protocol exists. Nothing here brews, cleans, descales, or writes
settings.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

COMMON_TCP_PORTS = (
    80, 443, 554, 1883, 3000, 5000, 5683, 8000, 8080, 8081, 8443, 8883,
    9000, 10000, 49152,
)


@dataclass
class MachineStatus:
    host: str
    reachable: bool = False
    open_ports: list[int] = field(default_factory=list)
    # Unknown until a verified local protocol exists. None != healthy.
    # Field names modelled on Nespresso Smart v2026.12.2.
    machine_state: str | None = None
    error_present: bool | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    connectivity_fw_version: str | None = None
    water_tank_empty: bool | None = None
    descaling_needed: bool | None = None
    cleaning_needed: bool | None = None
    capsule_container_full: bool | None = None
    brewing_unit_closed: bool | None = None
    wifi_status: str | None = None
    wifi_ssid: str | None = None
    iot_market_name: str | None = None
    error_code: int | None = None


class NespressoLocalClient:
    """Read-only LAN probe client. Sends no machine commands."""

    def __init__(self, host: str, timeout: float = 1.0) -> None:
        self.host = host
        self.timeout = timeout

    async def _port_open(self, port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, port), self.timeout
            )
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        return True

    async def async_status(self) -> MachineStatus:
        results = await asyncio.gather(
            *(self._port_open(p) for p in COMMON_TCP_PORTS)
        )
        open_ports = [p for p, ok in zip(COMMON_TCP_PORTS, results) if ok]
        return MachineStatus(
            host=self.host,
            reachable=bool(open_ports),
            open_ports=open_ports,
        )
