"""Read-only Bluetooth client, connecting the Nespresso Smart way.

Modelled on renaudallard/homeassistant_nespresso_smart v2026.12.2 and its
docs/ble-protocol.md (byte layouts verified there against the official
app). This is our own implementation, not a copy: discovery by advertised
service UUID, connect through Home Assistant's Bluetooth stack (adapter or
proxy), authenticate with a user-supplied CMID token if one is given, then
read status/info/Wi-Fi characteristics. Nothing here brews, cleans,
descales, or writes settings. The only writes ever sent are the auth
token (CMID / machine token) and, when onboarding an unpaired machine
with that user-supplied token, the TX-level pairing request the official
app sends first.
"""
from __future__ import annotations

import asyncio
import binascii
import logging
import re
from dataclasses import dataclass

from .client import MachineStatus

_LOGGER = logging.getLogger(__name__)

BLE_OP_TIMEOUT = 10.0
BLE_PAIR_TIMEOUT = 35.0

FAMILY_BARISTA = "barista"
FAMILY_VERTUO_NEXT = "vertuo_next"  # Venus line: Next / Pop / Creatista...
FAMILY_VMINI = "vmini"  # Vertuo Up

FAMILY_NAMES = {
    FAMILY_BARISTA: "Barista",
    FAMILY_VERTUO_NEXT: "Vertuo Next",
    FAMILY_VMINI: "Vertuo Up",
}

# Advertised basic-service UUID -> family. These are the only devices the
# config flow will ever show: the coffee maker, nothing else.
SERVICE_UUID_TO_FAMILY = {
    "65241910-0253-11e7-93ae-92361f002671": FAMILY_BARISTA,
    "06aa1910-f22a-11e3-9daa-0002a5d5c51b": FAMILY_VERTUO_NEXT,
    "96600100-526e-4676-a11a-af1eb848165b": FAMILY_VMINI,
}

# Characteristic UUIDs per family (ble-protocol.md).
CHARS: dict[str, dict[str, str]] = {
    FAMILY_BARISTA: {
        "status": "65243a12-0253-11e7-93ae-92361f002671",
        "info": "65243a21-0253-11e7-93ae-92361f002671",
        "serial": "65243a31-0253-11e7-93ae-92361f002671",
        "auth": "65243a41-0253-11e7-93ae-92361f002671",
        "onboard": "65243a51-0253-11e7-93ae-92361f002671",
        "pair": "65243a61-0253-11e7-93ae-92361f002671",
    },
    FAMILY_VERTUO_NEXT: {
        "status": "06aa3a12-f22a-11e3-9daa-0002a5d5c51b",
        "info": "06aa3a21-f22a-11e3-9daa-0002a5d5c51b",
        "serial": "06aa3a31-f22a-11e3-9daa-0002a5d5c51b",
        "auth": "06aa3a41-f22a-11e3-9daa-0002a5d5c51b",
        "onboard": "06aa3a51-f22a-11e3-9daa-0002a5d5c51b",
        "pair": "06aa3a61-f22a-11e3-9daa-0002a5d5c51b",
        "error_info": "06aa3a23-f22a-11e3-9daa-0002a5d5c51b",
        "wifi_current": "06aa3a29-f22a-11e3-9daa-0002a5d5c51b",
        "iot_market": "06aa3a79-f22a-11e3-9daa-0002a5d5c51b",
        "caps_counter": "06aa3a15-f22a-11e3-9daa-0002a5d5c51b",
        "user_settings": "06aa3a44-f22a-11e3-9daa-0002a5d5c51b",
    },
    FAMILY_VMINI: {
        "serial": "96600102-526e-4676-a11a-af1eb848165b",
        "asset_versions": "96600104-526e-4676-a11a-af1eb848165b",
        "auth": "96600105-526e-4676-a11a-af1eb848165b",
        "fw_rev": "00002a26-0000-1000-8000-00805f9b34fb",
        "sw_rev": "00002a28-0000-1000-8000-00805f9b34fb",
        "wifi_current": "e0f00202-5c88-455f-98ba-cfe7db1a7d1d",
        "wifi_mac": "e0f00205-5c88-455f-98ba-cfe7db1a7d1d",
        "shadow_header": "e0f00501-5c88-455f-98ba-cfe7db1a7d1d",
        "shadow_data": "e0f00502-5c88-455f-98ba-cfe7db1a7d1d",
    },
}

# CMID pairing-key states (byte 0 of onboard characteristic; also bits 5-6
# of status byte 0). 0/3 = machine holds no usable token.
CMID_UNPAIRED = frozenset({0, 3})

VERTUO_STATES = {
    0: "factory_reset", 1: "heating", 2: "ready", 3: "descaling_ready",
    4: "brewing", 5: "cleaning", 6: "descaling", 7: "emptying",
    8: "error", 9: "power_save", 10: "cooldown", 11: "service_mode",
    12: "standby", 13: "updating", 14: "rinsing", 17: "capsule_reading",
    18: "descale_decoding", 19: "tank_empty", 20: "descaling_paused",
    21: "initializing", 22: "rinsing_ready", 23: "maintenance_menu",
    26: "cleaning_paused", 33: "emptying_ready", 34: "cleaning_ready",
    35: "ready_old_capsule", 36: "rinsing_paused",
}
BARISTA_STATES = {
    0: "standby", 1: "ready", 2: "brewing", 3: "local_settings",
    4: "error", 5: "overheated", 6: "setup", 7: "paused",
}
WIFI_STATUSES = {
    0: "not_connected", 1: "connecting", 2: "connected",
    8: "updating_combo_firmware", 9: "updating_firmware",
    10: "updating_recipes", 11: "cloud_onboarding",
    16: "connection_failed", 17: "server_unreachable",
    18: "not_configured", 20: "mqtt_init_error",
    21: "combo_firmware_update_failed", 22: "firmware_update_failed",
    23: "recipe_update_failed", 24: "market_not_set",
    25: "no_internet", 26: "wrong_password", 255: "unknown",
}


def family_from_service_uuids(uuids) -> str | None:
    for uuid in uuids or []:
        family = SERVICE_UUID_TO_FAMILY.get(str(uuid).lower())
        if family:
            return family
    return None


def normalize_auth_token(text: str) -> str | None:
    """16 hex chars = CMID as sent to the machine; 32 = account pairing key.

    The pairing key never travels over BLE: the app derives the CMID by
    shifting it right one nibble with 0x8 in front, which for a hex string
    is "8" + first 15 chars.
    """
    key = re.sub(r"[\s:]", "", (text or "").strip().lower())
    if not key or not set(key) <= set("0123456789abcdef"):
        return None
    if len(key) == 16:
        return key
    if len(key) == 32:
        return "8" + key[:15]
    return None


def _bit(byte: int, pos: int) -> bool:
    return bool(byte & (1 << pos))


def _u16be(data: bytes, off: int) -> int:
    return (data[off] << 8) | data[off + 1]


def _version2(value: int) -> str:
    return f"{value // 100}.{value % 100}"


def _version3(value: int) -> str:
    return f"{value // 10000}.{(value % 10000) // 100}.{value % 100}"


def decode_string(data: bytes) -> str:
    return bytes(data).split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


def parse_vertuo_status(data: bytes) -> dict:
    """Venus status: b0 flags, b1 state low + lever/capsule, b2 state high."""
    if len(data) < 3:
        raise ValueError("Vertuo status needs >= 3 bytes")
    b0, b1, b2 = data[0], data[1], data[2]
    return {
        "machine_state": VERTUO_STATES.get((b1 & 0x0F) + (b2 & 0xF0), "unknown"),
        "water_tank_empty": _bit(b0, 0),
        "cleaning_needed": _bit(b0, 1),
        "descaling_needed": _bit(b0, 2),
        "error_present": _bit(b0, 4),
        "capsule_container_full": _bit(b1, 6),
        "brewing_unit_closed": _bit(b1, 7),
    }


def parse_barista_status(data: bytes) -> dict:
    if len(data) < 2:
        raise ValueError("Barista status needs >= 2 bytes")
    return {
        "machine_state": BARISTA_STATES.get((data[1] & 0xFC) >> 2, "unknown"),
        "error_present": _bit(data[0], 3),
    }


def parse_machine_info(family: str, data: bytes) -> dict:
    """hw/bootloader/fw are u16be version2; Venus adds recipe + conn fw."""
    if len(data) < 8:
        raise ValueError("Machine info needs >= 8 bytes")
    info = {
        "hardware_version": _version2(_u16be(data, 0)),
        "firmware_version": _version2(_u16be(data, 4)),
    }
    if family == FAMILY_VERTUO_NEXT and len(data) >= 10:
        info["connectivity_fw_version"] = _version3(_u16be(data, 8))
    return info


def parse_wifi_current(data: bytes) -> dict:
    """60-byte Venus record: SSID 0-31, extra code 32, status 33, IPv4 34-37."""
    if len(data) < 34:
        raise ValueError("Wi-Fi current setup needs >= 34 bytes")
    code = data[32] if data[32] else data[33]
    result = {
        "wifi_status": WIFI_STATUSES.get(code, "unknown"),
        "wifi_ssid": decode_string(data[:32]) or None,
        "wifi_ip": None,
    }
    if len(data) >= 38 and any(data[34:38]):
        result["wifi_ip"] = ".".join(str(b) for b in data[34:38])
    return result


def parse_error_info(data: bytes) -> dict:
    if len(data) < 3:
        raise ValueError("Error info needs >= 3 bytes")
    return {"error_code": data[1] | (data[2] << 8)}  # u16 little-endian


def parse_vmini_shadow(header: str | None, data: str | None) -> dict:
    """Shadow schema 'name,type;...' zipped against comma-separated values."""
    if not header or not data:
        return {}
    fields = [f.split(",")[0].strip() for f in header.split(";") if f.strip()]
    shadow = dict(zip(fields, data.split("\x00", 1)[0].split(",")))
    error = (shadow.get("errorCode") or "").strip()
    out: dict = {
        "machine_state": shadow.get("machineStatus") or "unknown",
        "error_present": bool(error) and error.lower() != "no error",
    }
    if "descalingAlert" in shadow:
        out["descaling_needed"] = shadow["descalingAlert"] == "1"
    if (shadow.get("waterHardness") or "").isdigit():
        out["water_hardness"] = int(shadow["waterHardness"])
    return out


def parse_asset_versions(text: str | None) -> dict[str, str]:
    versions = {}
    for asset in (text or "").split(";"):
        parts = asset.split(",")
        if len(parts) >= 2 and parts[0]:
            versions[parts[0]] = parts[1]
    return versions


@dataclass
class BleStatus(MachineStatus):
    serial_number: str | None = None
    water_hardness: int | None = None
    caps_counter: int | None = None
    wifi_ip: str | None = None
    auth_required: bool = False


class BleUnavailable(Exception):
    """Machine asleep, out of range, or not advertising."""


def _att_code(err: BaseException) -> int | None:
    cause: BaseException | None = err
    while cause is not None:
        code = getattr(getattr(cause, "error", None), "error", None)
        if isinstance(code, int):
            return code
        code = getattr(cause, "code", None)
        if isinstance(code, int):
            return code
        cause = cause.__cause__
    return None


class NespressoBleClient:
    """One read-only BLE session per poll, like Nespresso Smart."""

    def __init__(self, address, family, auth_token=None, device_provider=None):
        self.address = address
        self.family = family or FAMILY_VERTUO_NEXT
        self.auth_token = normalize_auth_token(auth_token) if auth_token else None
        self._device_provider = device_provider
        self._paired_once = False

    # -- transport ------------------------------------------------------
    async def _connect(self):
        device = self._device_provider() if self._device_provider else None
        if device is None:
            raise BleUnavailable(f"{self.address} not seen by Bluetooth")
        try:
            from bleak_retry_connector import establish_connection
            from bleak import BleakClient

            return await establish_connection(
                BleakClient, device, self.address, max_attempts=2
            )
        except ImportError:
            from bleak import BleakClient

            client = BleakClient(device, timeout=15)
            await client.connect()
            return client

    async def _op(self, coro_factory):
        """Run a GATT op with timeout; pair once if link must encrypt."""
        try:
            return await asyncio.wait_for(coro_factory(), BLE_OP_TIMEOUT)
        except Exception as err:  # noqa: BLE001
            if _att_code(err) not in (5, 15) or self._paired_once:
                raise
            self._paired_once = True
            client = self._client
            await asyncio.wait_for(client.pair(), BLE_PAIR_TIMEOUT)
            return await asyncio.wait_for(coro_factory(), BLE_OP_TIMEOUT)

    async def _read(self, char: str) -> bytes:
        return bytes(await self._op(lambda: self._client.read_gatt_char(char)))

    async def _read_optional(self, char: str) -> bytes | None:
        try:
            return await self._read(char)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Optional read %s failed: %s", char, err)
            return None

    async def _write(self, char: str, data: bytes) -> None:
        await self._op(
            lambda: self._client.write_gatt_char(char, data, response=True)
        )

    # -- auth -----------------------------------------------------------
    async def _authenticate(self) -> bool:
        """Write the user-supplied token; onboard first if machine is unpaired.

        No token supplied -> no writes at all; protected reads may then be
        refused, which the caller reports as auth_required, not healthy.
        """
        if not self.auth_token:
            return False
        chars = CHARS[self.family]
        if self.family == FAMILY_VMINI:
            token = self.auth_token.encode()[:36].ljust(36, b"\x00")
            await self._write(chars["auth"], token)
            return True
        auth_bytes = binascii.unhexlify(self.auth_token)
        state = await self._onboard_state()
        if state in CMID_UNPAIRED:
            # Official app sequence: TX-level request, CMID, poll state.
            try:
                await self._write(chars["pair"], bytes([1]))
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("TX level write failed: %s", err)
                return False
            await self._write(chars["auth"], auth_bytes)
            for _ in range(10):
                state = await self._onboard_state()
                if state is None or state not in CMID_UNPAIRED:
                    break
                await asyncio.sleep(1)
        await self._write(chars["auth"], auth_bytes)
        await self._read(chars["status"])  # verify protected read works
        return True

    async def _onboard_state(self) -> int | None:
        raw = await self._read_optional(CHARS[self.family]["onboard"])
        return raw[0] if raw else None

    # -- poll -----------------------------------------------------------
    async def async_status(self) -> BleStatus:
        self._paired_once = False
        try:
            self._client = await self._connect()
        except BleUnavailable:
            raise
        except Exception as err:  # noqa: BLE001
            raise BleUnavailable(str(err)) from err
        try:
            return await self._read_all()
        finally:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def _read_all(self) -> BleStatus:
        chars = CHARS[self.family]
        status = BleStatus(host=self.address, reachable=True)
        try:
            await self._authenticate()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Bluetooth auth for %s failed (%s). If the Nespresso app "
                "paired this machine, paste its pairing key in the "
                "integration setup; otherwise the machine may need a "
                "factory reset to accept a new token.",
                self.address, err,
            )
            status.auth_required = True
            return status

        if self.family == FAMILY_VMINI:
            await self._read_vmini(status, chars)
            return status

        try:
            raw_status = await self._read(chars["status"])
        except Exception as err:  # noqa: BLE001
            # Connected but protected reads refused: token missing/wrong.
            _LOGGER.warning(
                "Machine %s refused status read (%s); auth token likely "
                "needed or wrong. Fields stay unknown.",
                self.address, err,
            )
            status.auth_required = True
            return status
        parser = (
            parse_vertuo_status
            if self.family == FAMILY_VERTUO_NEXT
            else parse_barista_status
        )
        self._apply(status, parser(raw_status))

        info = await self._read_optional(chars["info"])
        if info:
            try:
                self._apply(status, parse_machine_info(self.family, info))
            except ValueError:
                pass
        serial = await self._read_optional(chars["serial"])
        if serial:
            status.serial_number = decode_string(serial) or None

        if self.family == FAMILY_VERTUO_NEXT:
            await self._read_venus_extras(status, chars)
        return status

    async def _read_venus_extras(self, status: BleStatus, chars) -> None:
        error = await self._read_optional(chars["error_info"])
        if error:
            try:
                self._apply(status, parse_error_info(error))
            except ValueError:
                pass
        wifi = await self._read_optional(chars["wifi_current"])
        if wifi:
            try:
                self._apply(status, parse_wifi_current(wifi))
            except ValueError:
                match = re.search(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b", wifi)
                if match:
                    status.wifi_ip = match.group().decode()
        market = await self._read_optional(chars["iot_market"])
        if market:
            status.iot_market_name = decode_string(market) or None
        caps = await self._read_optional(chars["caps_counter"])
        if caps and len(caps) >= 2:
            status.caps_counter = _u16be(caps, 0)
        settings = await self._read_optional(chars["user_settings"])
        if settings and len(settings) >= 3:
            status.water_hardness = settings[2]

    async def _read_vmini(self, status: BleStatus, chars) -> None:
        header = await self._read_optional(chars["shadow_header"])
        data = await self._read_optional(chars["shadow_data"])
        if data is None:
            status.auth_required = True
            return
        self._apply(
            status,
            parse_vmini_shadow(
                decode_string(header) if header else None,
                decode_string(data),
            ),
        )
        serial = await self._read_optional(chars["serial"])
        if serial:
            status.serial_number = decode_string(serial) or None
        assets = await self._read_optional(chars["asset_versions"])
        versions = parse_asset_versions(decode_string(assets) if assets else None)
        status.firmware_version = versions.get("fmw-main")
        status.connectivity_fw_version = versions.get("fmw-connectivity")
        if not status.firmware_version:
            fw = await self._read_optional(chars["fw_rev"])
            if fw:
                status.firmware_version = decode_string(fw) or None
        wifi = await self._read_optional(chars["wifi_current"])
        if wifi:
            try:
                self._apply(status, parse_wifi_current(wifi))
            except ValueError:
                match = re.search(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b", wifi)
                if match:
                    status.wifi_ip = match.group().decode()

    @staticmethod
    def _apply(status: BleStatus, fields: dict) -> None:
        for key, value in fields.items():
            if hasattr(status, key):
                setattr(status, key, value)
