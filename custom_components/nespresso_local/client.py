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
import ipaddress
import socket
from dataclasses import dataclass, field

COMMON_TCP_PORTS = (
    80, 443, 554, 1883, 3000, 5000, 5683, 8000, 8080, 8081, 8443, 8883,
    9000, 10000, 49152,
)


@dataclass
class MachineStatus:
    host: str
    reachable: bool = False
    transport_reachable: bool = False
    status_readable: bool = False
    stale: bool = False
    failure_reason: str | None = None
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
    error_list_code: int | None = None
    profile_version: str | None = None
    bootloader_version: str | None = None
    bluetooth_version: str | None = None
    recipe_db_version: str | None = None
    recipe_count: int | None = None
    milk_unit_state: str | None = None
    milk_frother_running: bool | None = None
    led_signaling: bool | None = None
    induction_heating: bool | None = None
    shadow_data: str | None = None
    fota_status: str | None = None
    fota_progress: int | None = None
    error_code_text: str | None = None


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
            transport_reachable=bool(open_ports),
            # A port probe is not a machine-status read.
            status_readable=False,
            failure_reason="lan_unverified" if open_ports else "unavailable",
            open_ports=open_ports,
        )


DISCOVERY_PORTS = (80, 443, 8080, 8443, 1883, 8883, 5683, 49152)
NAME_HINTS = ("nespresso", "vertuo", "nestle", "venus")


@dataclass
class DiscoveredMachine:
    host: str
    hostname: str | None = None
    open_ports: list[int] = field(default_factory=list)

    @property
    def likely(self) -> bool:
        name = (self.hostname or "").lower()
        return any(h in name for h in NAME_HINTS)

    @property
    def label(self) -> str:
        ports = ", ".join(str(x) for x in self.open_ports) or "none"
        name = self.hostname or "unknown device"
        return f"{name} ({self.host}) — open ports: {ports}"


def local_subnets() -> list[ipaddress.IPv4Network]:
    """Private /24 subnets this host sits on (Home Assistant's LANs)."""
    nets: list[ipaddress.IPv4Network] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = info[4][0]
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_private and not addr.is_loopback:
            net = ipaddress.ip_network(f"{ip}/24", strict=False)
            if net not in nets:
                nets.append(net)
    return nets


async def _probe_host(host: str, timeout: float) -> DiscoveredMachine | None:
    async def check(port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout
            )
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        return True

    results = await asyncio.gather(*(check(p) for p in DISCOVERY_PORTS))
    open_ports = [p for p, ok in zip(DISCOVERY_PORTS, results) if ok]
    hostname = None
    try:
        hostname = (await asyncio.wait_for(
            asyncio.get_running_loop().getnameinfo((host, 0), 0), timeout
        ))[0]
        if hostname == host:
            hostname = None
    except (OSError, asyncio.TimeoutError):
        pass
    # Only the coffee maker: never surface other LAN devices.
    if not (hostname and any(h in hostname.lower() for h in NAME_HINTS)):
        return None
    return DiscoveredMachine(host=host, hostname=hostname, open_ports=open_ports)


async def async_discover(timeout: float = 0.6) -> list[DiscoveredMachine]:
    """Scan Home Assistant's LAN(s) for the machine. No IP entry needed.

    Only devices that identify as Nespresso/Vertuo/Nestle (hostname,
    mDNS, or SSDP) are returned. Other LAN devices are never shown.
    """
    hosts: list[str] = []
    for net in local_subnets():
        hosts.extend(str(h) for h in net.hosts())
    sem = asyncio.Semaphore(64)

    async def bounded(host: str):
        async with sem:
            return await _probe_host(host, timeout)

    found = [r for r in await asyncio.gather(*(bounded(h) for h in hosts)) if r]
    for extra in await asyncio.gather(_mdns_discover(), _ssdp_discover()):
        for d in extra:
            if d.host not in {f.host for f in found}:
                found.append(d)
    found.sort(key=lambda d: d.host)
    return found


async def _mdns_discover(wait: float = 2.0) -> list[DiscoveredMachine]:
    """Ask mDNS who is out there; keep only Nespresso-like names."""
    import struct
    # PTR query for _services._dns-sd._udp.local
    qname = b"".join(bytes([len(x)]) + x.encode() for x in
                     ("_services", "_dns-sd", "_udp", "local")) + b"\x00"
    query = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + qname + struct.pack(">HH", 12, 1)
    loop = asyncio.get_running_loop()
    found: dict[str, DiscoveredMachine] = {}
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, local_addr=("0.0.0.0", 0))
    except OSError:
        return []
    queue: asyncio.Queue = asyncio.Queue()
    protocol.datagram_received = lambda data, addr: queue.put_nowait((data, addr))
    try:
        transport.sendto(query, ("224.0.0.251", 5353))
        end = loop.time() + wait
        while loop.time() < end:
            try:
                data, addr = await asyncio.wait_for(queue.get(), end - loop.time())
            except asyncio.TimeoutError:
                break
            text = data.decode("utf-8", "ignore").lower()
            if any(h in text for h in NAME_HINTS):
                found[addr[0]] = DiscoveredMachine(host=addr[0], hostname="Nespresso (mDNS)")
    except OSError:
        pass
    finally:
        transport.close()
    return list(found.values())


async def _ssdp_discover(wait: float = 2.0) -> list[DiscoveredMachine]:
    """SSDP M-SEARCH; keep only Nespresso-like responders."""
    loop = asyncio.get_running_loop()
    found: dict[str, DiscoveredMachine] = {}
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, local_addr=("0.0.0.0", 0))
    except OSError:
        return []
    queue: asyncio.Queue = asyncio.Queue()
    protocol.datagram_received = lambda data, addr: queue.put_nowait((data, addr))
    msg = (b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
           b'MAN: "ssdp:discover"\r\nMX: 1\r\nST: ssdp:all\r\n\r\n')
    try:
        transport.sendto(msg, ("239.255.255.250", 1900))
        end = loop.time() + wait
        while loop.time() < end:
            try:
                data, addr = await asyncio.wait_for(queue.get(), end - loop.time())
            except asyncio.TimeoutError:
                break
            text = data.decode("utf-8", "ignore").lower()
            if any(h in text for h in NAME_HINTS):
                found[addr[0]] = DiscoveredMachine(host=addr[0], hostname="Nespresso (SSDP)")
    except OSError:
        pass
    finally:
        transport.close()
    return list(found.values())
