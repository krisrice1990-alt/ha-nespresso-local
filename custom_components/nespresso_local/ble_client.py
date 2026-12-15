"""Bluetooth client, connecting the Nespresso Smart way.

Modelled on renaudallard/homeassistant_nespresso_smart v2026.12.2 and its
docs/ble-protocol.md (byte layouts verified there against the official
app). This is our own implementation, not a copy: discovery by advertised
service UUID, connect through Home Assistant's Bluetooth stack (adapter or
proxy), authenticate with a CMID token (user-supplied pairing key/token, or one
the integration generates itself for a never-paired machine, exactly as
Nespresso Smart does), then
read status/info/Wi-Fi characteristics. Brew and settings writes happen
only from explicit entity actions (button press / select / number set),
never automatically or at startup; no cleaning/descaling commands. The
only other writes are the auth token (CMID / machine token) and, when
onboarding an unpaired machine with that token, the
TX-level pairing request the official app sends first.
"""
from __future__ import annotations

import asyncio
import binascii
import logging
import re
import secrets
import time
import weakref
from dataclasses import dataclass

from .client import MachineStatus

_LOGGER = logging.getLogger(__name__)

BLE_OP_TIMEOUT = 10.0
BLE_PAIR_TIMEOUT = 35.0

# ATT errors a machine returns when it will not answer over a plain
# link (5 = insufficient authentication, 15 = insufficient encryption).
ATT_NEEDS_ENCRYPTION = frozenset({5, 15})

# Pairing backoff, modelled on Nespresso Smart: after four failed
# pairing requests, ask only sparsely (one attempt in twenty) instead
# of on every connection. A short time gate on top keeps a failing
# poll from burning the pair timeout plus several GATT timeouts every
# cycle; an explicit user action may still try immediately.
PAIR_QUIET_AFTER = 4
PAIR_RETRY_EVERY = 20
PAIR_BACKOFF_DELAYS = (45.0, 120.0, 300.0, 600.0)
# Local-adapter onboard timeouts: BlueZ owns security there and we
# never call pair() (see _att_code), so the only lever is to stop
# re-testing every poll until the user pairs once via bluetoothctl.
LOCAL_ENCRYPTION_BACKOFF_DELAYS = (120.0, 300.0, 600.0, 900.0)

_SERVICE_DISCOVERY_ERROR = "service discovery has not been performed yet"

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
        "profile_version": "65243a11-0253-11e7-93ae-92361f002671",
        "recipe_info": "65243a49-0253-11e7-93ae-92361f002671",
        "recipe_selection": "65243a19-0253-11e7-93ae-92361f002671",
        "language": "65243a1a-0253-11e7-93ae-92361f002671",
        "command_req": "65243a29-0253-11e7-93ae-92361f002671",
        "command_rsp": "65243a39-0253-11e7-93ae-92361f002671",
    },
    FAMILY_VERTUO_NEXT: {
        "status": "06aa3a12-f22a-11e3-9daa-0002a5d5c51b",
        "info": "06aa3a21-f22a-11e3-9daa-0002a5d5c51b",
        "serial": "06aa3a31-f22a-11e3-9daa-0002a5d5c51b",
        "auth": "06aa3a41-f22a-11e3-9daa-0002a5d5c51b",
        "onboard": "06aa3a51-f22a-11e3-9daa-0002a5d5c51b",
        "pair": "06aa3a61-f22a-11e3-9daa-0002a5d5c51b",
        "profile_version": "06aa3a11-f22a-11e3-9daa-0002a5d5c51b",
        "error_selection": "06aa3a13-f22a-11e3-9daa-0002a5d5c51b",
        "error_info": "06aa3a23-f22a-11e3-9daa-0002a5d5c51b",
        "wifi_current": "06aa3a29-f22a-11e3-9daa-0002a5d5c51b",
        "wifi_setup": "06aa3a19-f22a-11e3-9daa-0002a5d5c51b",
        "wifi_scan_select": "06aa3a39-f22a-11e3-9daa-0002a5d5c51b",
        "wifi_scan_result": "06aa3a49-f22a-11e3-9daa-0002a5d5c51b",
        "iot_market": "06aa3a79-f22a-11e3-9daa-0002a5d5c51b",
        "caps_counter": "06aa3a15-f22a-11e3-9daa-0002a5d5c51b",
        "user_settings": "06aa3a44-f22a-11e3-9daa-0002a5d5c51b",
        "command_req": "06aa3a42-f22a-11e3-9daa-0002a5d5c51b",
        "command_rsp": "06aa3a52-f22a-11e3-9daa-0002a5d5c51b",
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
        "fota_status": "e0f00302-5c88-455f-98ba-cfe7db1a7d1d",
        "fota_command": "e0f00301-5c88-455f-98ba-cfe7db1a7d1d",
    },
}

# CMID pairing-key states (byte 0 of onboard characteristic; also bits 5-6
# of status byte 0). 0/3 = machine holds no usable token.
CMID_UNPAIRED = frozenset({0, 3})
CMID_STATE_NAMES = {0: "none", 1: "temporary", 2: "final",
                    3: "undefined", 255: "unknown"}
# Onboarding: the app repeats TX -> CMID -> poll up to four times;
# Nespresso Smart uses two and lets the poll cycle supply the rest.
ONBOARD_ATTEMPTS = 2
ONBOARD_POLL_ATTEMPTS = 10
ONBOARD_RETRY_DELAY = 2.0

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

MILK_UNIT_STATES = {0: "offline", 1: "ready", 2: "frothing",
                    3: "milk_cleaning_due", 4: "cleaning",
                    10: "cleaning_menu"}
FOTA_STATUSES = {0: "no_update", 1: "update_available",
                 2: "downloading", 3: "verifying"}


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


def generate_auth_token() -> str:
    """Random CMID for a never-paired machine, as Nespresso Smart does.

    Every CMID the official app writes starts with nibble 8 (format
    marker); firmware can reject a token without it, so generated tokens
    carry it too: "8" + 15 random hex chars.
    """
    return "8" + secrets.token_hex(8)[1:]


def resolve_auth_token(text: str | None) -> str | None:
    """Token to store for the confirm step, matching Nespresso Smart.

    Empty -> generate our own token (machine never paired; onboarding
    writes it). 16/32 hex -> normalized CMID. Anything else -> None,
    so the form can flag invalid_auth_token.
    """
    if not (text or "").strip():
        return generate_auth_token()
    return normalize_auth_token(text)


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
        # b2 low nibble = milk unit status; b0 bit3 LED, b1 bit4 frother
        # (ble-protocol.md, measured on Creatista).
        "milk_unit_state": MILK_UNIT_STATES.get(b2 & 0x0F, "unknown"),
        "led_signaling": _bit(b0, 3),
        "milk_frother_running": _bit(b1, 4) or (b2 & 0x0F) == 2,
    }


def parse_barista_status(data: bytes) -> dict:
    if len(data) < 2:
        raise ValueError("Barista status needs >= 2 bytes")
    return {
        "machine_state": BARISTA_STATES.get((data[1] & 0xFC) >> 2, "unknown"),
        "error_present": _bit(data[0], 3),
        "induction_heating": _bit(data[0], 5),
    }


def parse_machine_info(family: str, data: bytes) -> dict:
    """hw/bootloader/fw are u16be version2; Venus adds recipe + conn fw."""
    if len(data) < 8:
        raise ValueError("Machine info needs >= 8 bytes")
    info = {
        "hardware_version": _version2(_u16be(data, 0)),
        "bootloader_version": _version2(_u16be(data, 2)),
        "firmware_version": _version2(_u16be(data, 4)),
    }
    if family == FAMILY_BARISTA:
        info["bluetooth_version"] = _version2(_u16be(data, 6))
    if family == FAMILY_VERTUO_NEXT and len(data) >= 10:
        info["recipe_db_version"] = _version2(_u16be(data, 6))
        info["connectivity_fw_version"] = _version3(_u16be(data, 8))
    return info


def parse_profile_version(data: bytes) -> str:
    if len(data) < 2:
        raise ValueError("Profile version needs >= 2 bytes")
    return _version2(_u16be(data, 0))


def parse_recipe_count(data: bytes) -> int:
    """Barista recipe info: byte0 = max recipes."""
    if len(data) < 8:
        raise ValueError("Recipe info needs >= 8 bytes")
    return data[0]


def parse_fota_status(data: bytes) -> dict:
    if len(data) < 1:
        raise ValueError("FOTA status needs >= 1 byte")
    return {"fota_status": FOTA_STATUSES.get(data[0], "unknown"),
            "fota_progress": data[2] if len(data) >= 3 else 0}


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
    # byte0 = slot index (0 error_code, 1 error_list_code), code u16le.
    field = {0: "error_code", 1: "error_list_code"}.get(data[0], "error_code")
    return {field: data[1] | (data[2] << 8)}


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
    out["error_code_text"] = error if out["error_present"] else None
    import json as _json
    out["shadow_data"] = _json.dumps(shadow)
    return out


def parse_asset_versions(text: str | None) -> dict[str, str]:
    versions = {}
    for asset in (text or "").split(";"):
        parts = asset.split(",")
        if len(parts) >= 2 and parts[0]:
            versions[parts[0]] = parts[1]
    return versions


# -- brew / settings encoders (ble-protocol.md) --------------------------
# Brew types/temperatures are the Expert capture values Nespresso Smart
# sends on Venus machines. Honest limit from ble-protocol.md: only an
# Expert is known to brew with this frame; a Vertuo Next/Creatista on
# fw 17.3 acknowledged it and stayed idle, and the Vertuo app has no BLE
# brew command at all. The button is offered so it can be tried on a
# real machine; a refusal/no-answer is reported, never faked.
BREW_TYPES = {"ristretto": 0, "espresso": 1, "lungo": 2,
              "hot_water": 4, "americano": 5}
BREW_TEMPERATURES = {"low": 1, "medium": 0, "high": 2}
BARISTA_RECIPES = ["espresso", "lungo", "extra_lungo", "cappuccino",
                   "latte_macchiato", "custom"]
BARISTA_LANGUAGES = ["en", "fr", "de", "it", "es", "pt", "nl",
                     "ja", "ko", "zh", "ru"]
WATER_HARDNESS_MAX = 4
CAPS_COUNTER_MAX = 0xFFFF
COMMAND_FRAME_LEN = 19

COMMAND_RESPONSE_CODES = {0x20: "ack", 0x24: "conditions_not_fulfilled",
                          0x36: "out_of_range", 0xFF: "invalid"}
COMMAND_REFUSAL_REASONS = {
    1: "invalid_state", 2: "invalid_state", 3: "capsule_container_full",
    4: "obstacle_detected", 5: "descaling_on", 6: "last_action_not_finished",
    7: "not_abortable", 8: "slider_open", 9: "no_programmed_brew",
    16: "pump_running", 17: "motor_running", 18: "slider_not_opened",
}


def build_command_frame(cmd_id: int, sub_cmd_id: int, data: bytes) -> bytes:
    """CCommandReq: 3 header bytes + fixed 16-byte data array (19 total)."""
    if len(data) > COMMAND_FRAME_LEN - 3:
        raise ValueError("command payload too long")
    frame = bytearray(COMMAND_FRAME_LEN)
    frame[0], frame[1], frame[2] = cmd_id, sub_cmd_id, len(data)
    frame[3:3 + len(data)] = data
    return bytes(frame)


def build_brew_command(brew_type: str, temperature: str) -> bytes:
    """cmdID=3, subCmdID=5, data=[4,0,0,0,0,temp,brew_type]."""
    if brew_type not in BREW_TYPES:
        raise ValueError(f"unknown brew type {brew_type!r}")
    if temperature not in BREW_TEMPERATURES:
        raise ValueError(f"unknown temperature {temperature!r}")
    return build_command_frame(
        3, 5, bytes([4, 0, 0, 0, 0,
                     BREW_TEMPERATURES[temperature], BREW_TYPES[brew_type]]))


def parse_command_response(data: bytes) -> tuple[str, str | None]:
    """Byte 3 = code, byte 4 = refusal reason (ble-protocol.md)."""
    if len(data) < 4:
        return "unknown", None
    code = COMMAND_RESPONSE_CODES.get(data[3], "unknown")
    if code != "conditions_not_fulfilled":
        return code, None
    reason = COMMAND_REFUSAL_REASONS.get(data[4]) if len(data) > 4 else None
    return (code, reason) if reason else ("unknown", None)


def build_water_hardness(level: int) -> bytes:
    """App frame FF FF <level> FF: APO/standby fields left unset."""
    if not 0 <= level <= WATER_HARDNESS_MAX:
        raise ValueError(f"water hardness 0-{WATER_HARDNESS_MAX}, got {level}")
    return bytes((0xFF, 0xFF, level, 0xFF))


def parse_user_settings(data: bytes) -> dict:
    if len(data) < 3:
        raise ValueError("user settings needs >= 3 bytes")
    return {"water_hardness": data[2]}


def build_caps_counter(value: int) -> bytes:
    if not 0 <= value <= CAPS_COUNTER_MAX:
        raise ValueError(f"capsule counter 0-{CAPS_COUNTER_MAX}, got {value}")
    return value.to_bytes(2, "big")


def parse_caps_counter(data: bytes) -> int:
    if len(data) < 2:
        raise ValueError("capsule counter needs >= 2 bytes")
    return _u16be(data, 0)


# --- Wi-Fi setup / scan / raw command (services, explicit call only) ---
# Frame layout from ble-protocol.md / official app, same as Nespresso
# Smart's configure_wifi: market code first, then the 119-byte setup
# frame (DHCP, SSID at 1..32, security at 33, passphrase at 34..97,
# connection index at 118). Passphrase is never logged.
WIFI_SECURITY_TYPES = {"open": 0, "wep": 1, "wpa": 2, "wpa2": 3,
                       "wpa_enterprise": 5, "wpa3": 6, "wpa2_wpa3": 7}
WIFI_SECURITY_NAMES = {v: k for k, v in WIFI_SECURITY_TYPES.items()}
WIFI_SETUP_FRAME_LEN = 119
WIFI_SCAN_MAX_ENTRIES = 30
WIFI_SCAN_END = 0xFF
COMMAND_CHANNELS = {  # family -> (command char key, response char key)
    FAMILY_BARISTA: ("command_req", "command_rsp"),
    FAMILY_VERTUO_NEXT: ("command_req", "command_rsp"),
    FAMILY_VMINI: ("fota_command", "fota_status"),
}
MAX_COMMAND_PAYLOAD = 64


def build_wifi_setup_frame(ssid: str, password: str, security_type: int,
                           connection_index: int = 255) -> bytes:
    """119-byte CHAR_WIFI_SETUP payload for a DHCP network.

    Lengths are refused, never truncated: an over-long SSID/passphrase
    would overwrite the next field on a real machine.
    """
    ssid_b, key_b = ssid.encode("utf-8"), password.encode("utf-8")
    if not 1 <= len(ssid_b) <= 32:
        raise ValueError(f"SSID must be 1 to 32 bytes, got {len(ssid_b)}")
    if len(key_b) > 64:
        raise ValueError(f"Passphrase must be at most 64 bytes, got {len(key_b)}")
    if security_type not in WIFI_SECURITY_NAMES:
        raise ValueError(f"Unknown security type: {security_type}")
    if not 0 <= connection_index <= 255:
        raise ValueError(f"Connection index out of range: {connection_index}")
    frame = bytearray(WIFI_SETUP_FRAME_LEN)  # byte 0 = 0 (DHCP)
    frame[1:1 + len(ssid_b)] = ssid_b
    frame[33] = security_type
    frame[34:34 + len(key_b)] = key_b
    frame[118] = connection_index
    return bytes(frame)


def validate_market(market: str) -> str:
    code = (market or "").strip().upper()
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        raise ValueError(f"Market must be two ASCII letters, got {market!r}")
    return code


def parse_wifi_scan_entry(data: bytes) -> dict | None:
    """One scan-result entry, or None at the end sentinel (42 bytes:
    security, SSID 1-32, signal 33-34 BE signed, index 35, BSSID)."""
    if len(data) < 36:
        raise ValueError(f"WiFi scan entry requires >= 36 bytes, got {len(data)}")
    ssid = data[1:33].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    if data[0] == WIFI_SCAN_END and not ssid:
        return None
    return {"ssid": ssid,
            "security": WIFI_SECURITY_NAMES.get(data[0], "unknown"),
            "security_type": data[0],
            "signal_strength": int.from_bytes(data[33:35], "big", signed=True),
            "connection_index": data[35]}


def parse_command_payload(text: str) -> bytes:
    """Hex payload for send_command; spaces/colons tolerated."""
    cleaned = (text or "").replace(" ", "").replace(":", "")
    try:
        payload = bytes.fromhex(cleaned)
    except ValueError as err:
        raise ValueError(f"payload is not hex: {text}") from err
    if not payload:
        raise ValueError("payload is empty")
    if len(payload) > MAX_COMMAND_PAYLOAD:
        raise ValueError(
            f"payload too long: {len(payload)} bytes (max {MAX_COMMAND_PAYLOAD})")
    return payload


@dataclass
class BleStatus(MachineStatus):
    serial_number: str | None = None
    water_hardness: int | None = None
    caps_counter: int | None = None
    wifi_ip: str | None = None
    auth_required: bool = False
    encryption_required: bool = False
    # True when encryption_required is inferred from a timeout or
    # blank refusal rather than proved by ATT 5/15 or a failed
    # pairing attempt; diagnostics must then say "possible cause".
    encryption_inferred: bool = False


class BleAuthError(Exception):
    """Machine refused: auth token missing or wrong."""


class BleEncryptionError(BleAuthError):
    """Protected reads need an encrypted link we could not raise."""


class BleUnavailable(Exception):
    """Machine asleep, out of range, or not advertising."""


def _att_code(err: BaseException) -> int | None:
    """ATT code from a Bluetooth proxy error, or None.

    Deliberately only the proxy shape (aioesphomeapi error on the cause
    chain), like Nespresso Smart: on a local adapter BlueZ raises link
    security itself, and matching bleak's typed ``code`` there made us
    call ``pair()`` on BlueZ, which fails with AuthenticationFailed and
    masked the real read. Pairing is ours to ask for only via a proxy.
    """
    cause: BaseException | None = err
    while cause is not None:
        code = getattr(getattr(cause, "error", None), "error", None)
        if isinstance(code, int):
            return code
        cause = cause.__cause__
    return None


# Encryption memory, shared across the fresh client object every poll
# and action builds (the .13 factory), keyed by machine address.
#
# _NEEDS_ENCRYPTION: machines that have refused a plain-link operation
# (ATT 5/15 through a proxy, or the onboard/status timeout-or-blank
# refusal pattern from live logs). A proxy clears its paired flag on
# every connection, so a known machine is paired pre-emptively on the
# next connection instead of learning from a failed read each time.
# The coordinator persists this flag with its counters Store, so a
# restart does not relearn it the noisy way. It is deliberately not
# cleared by a successful pairing: the next proxy connection starts
# plain again and still needs the request. Pairing success clears
# only the failure backoff below.
_NEEDS_ENCRYPTION: set[str] = set()
# Clients we already asked to pair on this connection, and clients
# whose link actually encrypted. Weak sets: a fresh BleakClient per
# connection must not inherit either mark.
_ELEVATED_CLIENTS: weakref.WeakSet = weakref.WeakSet()
_ENCRYPTED_CLIENTS: weakref.WeakSet = weakref.WeakSet()
# Failed pairing requests per address (lost on restart, like the
# reference), plus the earliest monotonic time to ask again.
_PAIR_FAILURES: dict[str, int] = {}
_PAIR_NEXT_ATTEMPT: dict[str, float] = {}
# Local-adapter unencrypted-link timeouts per address, same idea:
# BlueZ cannot be asked to pair from here, so re-testing is sparse.
_LOCAL_ENCRYPTION_FAILURES: dict[str, int] = {}
_LOCAL_ENCRYPTION_NEXT_ATTEMPT: dict[str, float] = {}


def needs_encryption(address: str | None) -> bool:
    """True when this machine has refused a plain-link operation."""
    return bool(address) and address in _NEEDS_ENCRYPTION


def remember_encryption(address: str | None) -> None:
    """Restore what needs_encryption said before a restart."""
    if address:
        _NEEDS_ENCRYPTION.add(address)


def forget_encryption(address: str | None) -> None:
    """Drop encryption memory for an address (machine/entry changed)."""
    if not address:
        return
    _NEEDS_ENCRYPTION.discard(address)
    _PAIR_FAILURES.pop(address, None)
    _PAIR_NEXT_ATTEMPT.pop(address, None)
    _LOCAL_ENCRYPTION_FAILURES.pop(address, None)
    _LOCAL_ENCRYPTION_NEXT_ATTEMPT.pop(address, None)


def _is_service_discovery_error(err: BaseException) -> bool:
    return _SERVICE_DISCOVERY_ERROR in str(err).lower()


class NespressoBleClient:
    """One BLE session per poll or explicit user action, like Nespresso Smart."""

    def __init__(self, address, family, auth_token=None, device_provider=None, send_tx_level=True, persistent=False, encryption_learned_callback=None):
        self.address = address
        self.family = family or FAMILY_VERTUO_NEXT
        self.auth_token = normalize_auth_token(auth_token) if auth_token else None
        self._device_provider = device_provider
        self._encryption_learned_callback = encryption_learned_callback
        self.send_tx_level = send_tx_level
        self.persistent = persistent
        self._client = None
        # Set when this session proved the link is plain and could not
        # be encrypted, so callers stop spending GATT timeouts on
        # protected reads that cannot answer.
        self._encryption_blocked = False
        self._encryption_inferred = False
        self._explicit_action = False

    async def async_close(self):
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    # -- transport ------------------------------------------------------
    async def _connect(self):
        device = self._device_provider() if self._device_provider else None
        if device is None:
            raise BleUnavailable(f"{self.address} not seen by Bluetooth")
        try:
            from bleak_retry_connector import establish_connection
            from bleak import BleakClient

            client = await establish_connection(
                BleakClient, device, self.address, max_attempts=3
            )
        except ImportError:
            from bleak import BleakClient

            client = BleakClient(device, timeout=15)
            await client.connect()
        # Never write the CMID on a client whose services were never
        # discovered: that is the live-log failure where the token
        # write and status read both came back "Service Discovery
        # has not been performed yet".
        await self._ensure_services(client)
        return client

    async def _ensure_services(self, client=None, force: bool = False) -> bool:
        """Make sure GATT services are discovered on this client."""
        client = client if client is not None else self._client
        if client is None:
            return False
        if not force:
            try:
                if getattr(client, "services", None):
                    return True
            except Exception:  # noqa: BLE001 - undiscovered cache
                pass
        get_services = getattr(client, "get_services", None)
        if not callable(get_services):
            # Backends without an explicit discovery call discover on
            # connect; a missing/empty cache alone is not proof of
            # failure there, and _op recovers if an operation says so.
            return not force
        try:
            await asyncio.wait_for(get_services(), BLE_OP_TIMEOUT)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Service discovery for %s failed: %s", self.address, err)
            return False
        try:
            return bool(getattr(client, "services", True))
        except Exception:  # noqa: BLE001
            return False

    async def _reconnect_fresh(self) -> bool:
        """Replace a stale/undiscovered client with a fresh session."""
        old = self._client
        self._client = None
        if old is not None:
            try:
                await old.disconnect()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._client = await self._connect()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Fresh reconnect to %s failed: %s", self.address, err)
            return False
        if needs_encryption(self.address) and not self._is_local_adapter():
            return await self._prepare_link()
        return True

    async def _recover_service_discovery(self) -> bool:
        """Rediscover services, or reconnect fresh, after that error."""
        if await self._ensure_services(force=True):
            return True
        _LOGGER.debug(
            "Service discovery still unavailable for %s; "
            "reconnecting fresh before retrying", self.address)
        return await self._reconnect_fresh()

    def _is_local_adapter(self, client=None) -> bool:
        client = client if client is not None else self._client
        return getattr(client, "backend_id", None) == "bluez_dbus"

    def _mark_needs_encryption(self, source: str) -> None:
        if self.address in _NEEDS_ENCRYPTION:
            return
        _NEEDS_ENCRYPTION.add(self.address)
        _LOGGER.debug(
            "Coffee maker %s needs an encrypted Bluetooth link (%s); "
            "remembering it for later connections",
            self.address, source)
        if self._encryption_learned_callback is not None:
            try:
                self._encryption_learned_callback()
            except Exception:  # noqa: BLE001 - persistence is best effort
                _LOGGER.debug("Encryption-memory save callback failed",
                              exc_info=True)

    async def _prepare_link(self) -> bool:
        """Encrypt before protected reads on a machine known to want it.

        True means protected operations are worth attempting. False
        means this machine has refused a plain link before and this
        connection is still plain (pairing failed or is backing
        off), so attempting them would only burn GATT timeouts.

        Local adapter (BlueZ): never call pair() here. BlueZ raises
        security itself and has no pairing agent to answer a request
        from the integration; Nespresso Smart deliberately avoids it
        and the one-time fix is bluetoothctl on the HA host. A known
        local machine is re-tested only sparsely (see
        _record_local_encryption_failure) so polls stay fast until
        that pairing exists; an explicit user action re-tests now.
        """
        client = self._client
        if client is None or not needs_encryption(self.address):
            return True
        if client in _ENCRYPTED_CLIENTS:
            return True
        # Remembered need may itself have been inferred from a
        # timeout/blank refusal; only a pairing attempt failing
        # this session (in _pair) upgrades it to proved. An
        # already-elevated client keeps whichever it earned.
        if client not in _ELEVATED_CLIENTS:
            self._encryption_inferred = True
        if self._is_local_adapter(client):
            next_attempt = _LOCAL_ENCRYPTION_NEXT_ATTEMPT.get(
                self.address, 0.0)
            if (not self._explicit_action
                    and time.monotonic() < next_attempt):
                self._encryption_blocked = True
                self._encryption_inferred = True
                _LOGGER.debug(
                    "Protected reads from %s previously timed out or "
                    "were refused, possibly because the link is not "
                    "encrypted; local-adapter re-testing is backing "
                    "off, skipping protected reads this poll",
                    self.address)
                return False
            return True
        if client in _ELEVATED_CLIENTS:
            self._encryption_blocked = True
            return False
        _LOGGER.debug(
            "Encrypting the Bluetooth link to %s up front", self.address)
        if await self._pair():
            await self._ensure_services()
            return True
        self._encryption_blocked = True
        return False

    async def _pair(self) -> bool:
        """Ask a proxy transport to encrypt the link. True when it did.

        One request per connection while they work, progressively
        fewer once they do not (reference backoff), plus a time gate
        so a failing machine is not asked again on the very next
        poll. Success clears the failure count; the needs-encryption
        memory stays, because the next proxy connection starts plain.
        """
        client = self._client
        if client is None or self._is_local_adapter(client):
            return False
        _ELEVATED_CLIENTS.add(client)
        failures = _PAIR_FAILURES.get(self.address, 0)
        if failures >= PAIR_QUIET_AFTER and failures % PAIR_RETRY_EVERY:
            _PAIR_FAILURES[self.address] = failures + 1
            _LOGGER.debug(
                "Not asking %s to pair again yet, %d requests have failed",
                self.address, failures)
            return False
        if (not self._explicit_action
                and time.monotonic()
                < _PAIR_NEXT_ATTEMPT.get(self.address, 0.0)):
            _LOGGER.debug(
                "Pairing %s is backing off after %d failed requests; "
                "skipping this connection", self.address, failures)
            return False
        level = (logging.WARNING
                 if failures == 0 or failures >= PAIR_QUIET_AFTER
                 else logging.DEBUG)
        try:
            await asyncio.wait_for(client.pair(), BLE_PAIR_TIMEOUT)
        except NotImplementedError:
            self._encryption_inferred = False
            self._record_pair_failure()
            _LOGGER.log(
                level,
                "The Bluetooth proxy serving %s cannot pair. Set "
                "'active: true' under bluetooth_proxy in the proxy "
                "configuration and update its ESPHome firmware, then "
                "restart Home Assistant. Protected reads stay "
                "unknown until the link can be encrypted.",
                self.address)
            return False
        except Exception as pair_err:  # noqa: BLE001
            self._encryption_inferred = False
            self._record_pair_failure()
            _LOGGER.log(
                level,
                "Could not encrypt the Bluetooth link to %s (%s); "
                "the machine will keep refusing protected reads "
                "until the link is encrypted. Through an ESPHome "
                "proxy this needs 'active: true' under "
                "bluetooth_proxy. Pairing retries back off instead "
                "of asking on every poll.",
                self.address, pair_err or type(pair_err).__name__)
            return False
        _PAIR_FAILURES.pop(self.address, None)
        _PAIR_NEXT_ATTEMPT.pop(self.address, None)
        _ENCRYPTED_CLIENTS.add(client)
        _LOGGER.info("Encrypted the Bluetooth link to %s", self.address)
        return True

    def _record_pair_failure(self) -> None:
        failures = _PAIR_FAILURES.get(self.address, 0) + 1
        _PAIR_FAILURES[self.address] = failures
        delay = PAIR_BACKOFF_DELAYS[
            min(failures - 1, len(PAIR_BACKOFF_DELAYS) - 1)]
        _PAIR_NEXT_ATTEMPT[self.address] = time.monotonic() + delay

    def _record_local_encryption_failure(self) -> None:
        failures = _LOCAL_ENCRYPTION_FAILURES.get(self.address, 0) + 1
        _LOCAL_ENCRYPTION_FAILURES[self.address] = failures
        delay = LOCAL_ENCRYPTION_BACKOFF_DELAYS[
            min(failures - 1, len(LOCAL_ENCRYPTION_BACKOFF_DELAYS) - 1)]
        _LOCAL_ENCRYPTION_NEXT_ATTEMPT[self.address] = (
            time.monotonic() + delay)

    def _clear_local_encryption_failure(self) -> None:
        _LOCAL_ENCRYPTION_FAILURES.pop(self.address, None)
        _LOCAL_ENCRYPTION_NEXT_ATTEMPT.pop(self.address, None)

    async def _handle_encryption_signal(self, err, source: str) -> bool:
        """Pair after a plain-link refusal; True means retry the op.

        Raises BleEncryptionError when the link stays plain, so the
        caller stops instead of spending more GATT timeouts proving
        the same thing on the CMID write and status read.
        """
        self._mark_needs_encryption(source)
        # ATT 5/15 proves the link needs encryption. A timeout or
        # blank refusal only suggests it: a dropped link, RF loss or
        # an unresponsive machine looks the same, so wording for
        # those must present encryption as a possible cause.
        inferred = source != "ATT error"
        self._encryption_inferred = inferred
        if self._is_local_adapter():
            self._record_local_encryption_failure()
            self._encryption_blocked = True
            if inferred:
                _LOGGER.warning(
                    "A protected Bluetooth operation for %s timed "
                    "out or was refused without an error code. An "
                    "unencrypted link is a possible cause; a dropped "
                    "link, RF loss or an unresponsive machine can "
                    "look the same. If the machine is powered on, "
                    "awake and in range on a local adapter, pair it "
                    "once from a terminal on the Home Assistant host "
                    "(bluetoothctl, agent NoInputNoOutput, pair %s); "
                    "the integration cannot pair through BlueZ "
                    "itself. Protected reads are skipped while this "
                    "backs off, so polls stay fast until then.",
                    self.address, self.address)
                raise BleEncryptionError(
                    "protected Bluetooth operation timed out or was "
                    "refused; an unencrypted link is a possible "
                    "cause (a dropped link or unresponsive machine "
                    "can look the same) - if the machine is awake "
                    "and in range, pair it once with bluetoothctl "
                    "on the Home Assistant host"
                ) from err
            _LOGGER.warning(
                "The Bluetooth link to %s is not encrypted "
                "(insufficient-encryption error). On a local "
                "adapter pair the machine once from a terminal on "
                "the Home Assistant host (bluetoothctl, agent "
                "NoInputNoOutput, pair %s); the integration cannot "
                "pair through BlueZ itself. Protected reads are "
                "skipped while this backs off, so polls stay fast "
                "until then.",
                self.address, self.address)
            raise BleEncryptionError(
                "Bluetooth link is not encrypted; pair the machine "
                "once with bluetoothctl on the Home Assistant host"
            ) from err
        if self._client in _ENCRYPTED_CLIENTS:
            raise err
        if self._client in _ELEVATED_CLIENTS:
            self._encryption_blocked = True
            raise BleEncryptionError(
                "Bluetooth link is still not encrypted after pairing"
            ) from err
        if await self._pair():
            await self._ensure_services()
            return True
        self._encryption_blocked = True
        if self._encryption_inferred:
            raise BleEncryptionError(
                "protected Bluetooth operation timed out or was "
                "refused; an unencrypted link is a possible cause "
                "(a dropped link or unresponsive machine can look "
                "the same) and pairing is backing off - through an "
                "ESPHome proxy this needs 'active: true' under "
                "bluetooth_proxy"
            ) from err
        raise BleEncryptionError(
            "could not encrypt the Bluetooth link; through an ESPHome "
            "proxy this needs 'active: true' under bluetooth_proxy"
        ) from err

    async def _op(self, coro_factory, *, signal_encryption: bool = False):
        """Run a GATT op with timeout, encrypting the link if asked.

        ATT 5/15 through a proxy always signals encryption. For the
        protected auth/onboard/status operations the caller also sets
        signal_encryption, because live logs show the same plain link
        can instead leave the read unanswered (timeout) or refused
        with a blank error and no ATT code at all. Only idempotent
        auth/status operations opt in, so a brew command write is
        never retried after a timeout.

        Only through a Bluetooth proxy is pairing ours to ask for:
        on a local adapter (BlueZ) the stack raises security itself
        and a pair() request from here fails, so never ask there
        (Nespresso Smart does the same); instead remember it, warn
        with the bluetoothctl remedy, and back off.
        """
        try:
            return await asyncio.wait_for(coro_factory(), BLE_OP_TIMEOUT)
        except Exception as err:  # noqa: BLE001
            if _is_service_discovery_error(err):
                if await self._recover_service_discovery():
                    return await asyncio.wait_for(
                        coro_factory(), BLE_OP_TIMEOUT)
                raise BleUnavailable(
                    "Bluetooth service discovery did not complete; "
                    "reconnect and try again") from err
            if _att_code(err) in ATT_NEEDS_ENCRYPTION:
                if self._is_local_adapter():
                    raise
                if await self._handle_encryption_signal(
                        err, "ATT error"):
                    return await asyncio.wait_for(
                        coro_factory(), BLE_OP_TIMEOUT)
                raise
            if signal_encryption and (
                isinstance(err, TimeoutError)
                or (str(err).strip() == ""
                    and getattr(self._client, "is_connected", False))
            ):
                source = ("onboard/status timeout"
                          if isinstance(err, TimeoutError)
                          else "blank protected-read refusal")
                if await self._handle_encryption_signal(err, source):
                    return await asyncio.wait_for(
                        coro_factory(), BLE_OP_TIMEOUT)
            raise

    async def _read(self, char: str, *,
                    signal_encryption: bool = False) -> bytes:
        return bytes(await self._op(
            lambda: self._client.read_gatt_char(char),
            signal_encryption=signal_encryption))

    async def _read_optional(self, char: str) -> bytes | None:
        try:
            return await self._read(char)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Optional read %s failed: %s", char, err)
            return None

    async def _write(self, char: str, data: bytes, *,
                     signal_encryption: bool = False) -> None:
        await self._op(
            lambda: self._client.write_gatt_char(char, data, response=True),
            signal_encryption=signal_encryption)

    # -- auth -----------------------------------------------------------
    async def _authenticate(self) -> bool:
        """Write our token; onboard first if machine is unpaired.

        The token is user-supplied or generated at setup for a
        never-paired machine. Onboarding (TX-level -> CMID -> poll
        onboard state) runs only while the machine holds no usable
        token; a machine paired to a different token keeps it, the
        verify read is refused, and False is returned (never raised)
        with a warning naming the pairing state, like Nespresso
        Smart, so the caller can still try the status read.
        """
        # Encrypt first on a machine known to want it, before any
        # protected onboard/CMID/status operation spends a timeout
        # rediscovering that. False here means the link is plain and
        # pairing failed or is backing off: stop fast.
        if not await self._prepare_link():
            return False
        if not self.auth_token:
            return False
        chars = CHARS[self.family]
        if self.family == FAMILY_VMINI:
            token = self.auth_token.encode()[:36].ljust(36, b"\x00")
            try:
                await self._write(chars["auth"], token,
                                  signal_encryption=True)
            except BleEncryptionError:
                return False
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "VMini machine-token write to %s failed: %s",
                    self.address, err,
                )
                return False
            return True
        auth_bytes = binascii.unhexlify(self.auth_token)
        try:
            state = await self._onboard_state()
            if state in CMID_UNPAIRED:
                state = await self._onboard(chars, auth_bytes, state)
        except BleEncryptionError:
            return False
            if not getattr(self._client, "is_connected", True):
                return False
        # Final CMID write + verify, even if onboarding did not take
        # or the TX-level request was refused: the TX write is a radio
        # power hint, not a precondition for pairing, and a machine
        # that refused it can still accept the token here. (Before
        # .10 a refused TX write aborted auth before any CMID write,
        # so such a machine could never pair.)
        try:
            await self._write(chars["auth"], auth_bytes,
                              signal_encryption=True)
        except BleEncryptionError:
            return False
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Auth token (CMID) write to %s failed: %s",
                self.address, err,
            )
            return False
        try:
            await self._read(chars["status"],
                             signal_encryption=True)  # verify
        except BleEncryptionError:
            return False
        except Exception as err:  # noqa: BLE001
            self._warn_refused(state, err)
            return False
        self._clear_local_encryption_failure()
        _LOGGER.debug("Auth succeeded for %s", self.address)
        return True

    def _warn_refused(self, state: int | None, err: Exception) -> None:
        """Say why a protected read was refused, given the pairing state."""
        name = CMID_STATE_NAMES.get(state, "unreadable") if state is not None else "unreadable"
        if state in (1, 2):  # temporary / final: holds someone else's token
            _LOGGER.warning(
                "Coffee maker %s is onboarded with a different auth "
                "token (pairing state %s) and refuses to answer (%s). "
                "A generated token only works on a never-paired "
                "machine. If the Nespresso app paired it, paste its "
                "32-character pairing key via Reconfigure on this "
                "entry; otherwise factory reset the machine to clear "
                "the stored token, then this entry's token is written "
                "again. Sensors stay unknown until then.",
                self.address, name, err,
            )
        elif state == 3:  # undefined: treated as unpaired, onboard tried
            _LOGGER.warning(
                "Coffee maker %s reports pairing state undefined "
                "and refuses protected reads (%s). That state is "
                "treated as unpaired, so onboarding with this "
                "entry's auth token was attempted and did not "
                "complete. Leave it powered on, awake and within "
                "about a metre of the Bluetooth adapter or proxy "
                "while it onboards (the pairing sequence lowers "
                "the machine's radio power), and let the "
                "integration keep trying each poll. Sensors stay "
                "unknown until onboarding completes.",
                self.address, err,
            )
        elif state == 0:  # none: onboarding never took
            _LOGGER.warning(
                "Coffee maker %s never accepted an auth token "
                "(pairing state none) and refuses to answer (%s). "
                "This is a pairing that did not complete, not a "
                "machine paired to somebody else: leave it powered "
                "on, awake and within about a metre of the Bluetooth "
                "adapter or proxy while it onboards (the pairing "
                "sequence lowers the machine's radio power), and let "
                "the integration keep trying each poll.",
                self.address, err,
            )
        else:
            _LOGGER.warning(
                "Coffee maker %s refuses to answer (%s) and would "
                "not say whether it holds an auth token (pairing "
                "state %s). Check it is powered on, awake and in "
                "Bluetooth range; a debug log for "
                "custom_components.nespresso_local shows the "
                "onboard-status read.",
                self.address, err, name,
            )

    async def _onboard(self, chars, auth_bytes: bytes,
                       state: int | None) -> int | None:
        """Give an unpaired machine our token; return its last state."""
        _LOGGER.info(
            "Onboarding coffee maker %s (%s) with a new auth token",
            self.address, self.family,
        )
        for attempt in range(1, ONBOARD_ATTEMPTS + 1):
            state, tx_acknowledged = await self._onboard_once(
                chars, auth_bytes, state
            )
            if not getattr(self._client, "is_connected", True):
                if tx_acknowledged:
                    _LOGGER.warning(
                        "Coffee maker %s acknowledged the TX-level "
                        "pairing request and then dropped the link. "
                        "That request lowers the machine's radio "
                        "power, so an adapter or proxy that is not "
                        "close stops hearing it: move the adapter or "
                        "proxy within about a metre of the machine "
                        "for onboarding (it can go back afterwards).",
                        self.address,
                    )
                else:
                    _LOGGER.warning(
                        "Coffee maker %s dropped the connection "
                        "before onboarding finished; the next poll "
                        "will try again.",
                        self.address,
                    )
                return state
            if state is None:
                _LOGGER.debug(
                    "Onboarding %s: machine stopped answering",
                    self.address,
                )
                return None
            if state not in CMID_UNPAIRED:
                _LOGGER.info(
                    "Onboarded coffee maker %s on attempt %d "
                    "(pairing state %s)",
                    self.address, attempt,
                    CMID_STATE_NAMES.get(state, state),
                )
                return state
            _LOGGER.debug(
                "Onboarding %s attempt %d of %d left pairing state %s",
                self.address, attempt, ONBOARD_ATTEMPTS,
                CMID_STATE_NAMES.get(state, state),
            )
            if attempt < ONBOARD_ATTEMPTS:
                await asyncio.sleep(ONBOARD_RETRY_DELAY)
        _LOGGER.warning(
            "Onboarding coffee maker %s did not take after %d "
            "attempts (pairing state still %s)",
            self.address, ONBOARD_ATTEMPTS,
            CMID_STATE_NAMES.get(state, state),
        )
        return state

    async def _onboard_once(self, chars, auth_bytes: bytes,
                            state: int | None) -> tuple[int | None, bool]:
        """One TX -> CMID -> poll sequence; also report TX acknowledgement."""
        tx_acknowledged = False
        if not self.send_tx_level:
            tx_acknowledged = True  # option off: CMID write only
        try:
            if self.send_tx_level:
                await self._write(chars["pair"], bytes([1]),
                                  signal_encryption=True)
            tx_acknowledged = True
        except BleEncryptionError:
            raise
        except Exception as err:  # noqa: BLE001
            # Abandon this attempt, not auth altogether: the caller
            # still writes the CMID once more after onboarding.
            _LOGGER.debug(
                "TX level write to %s failed: %s", self.address, err
            )
            return state, False
        try:
            await self._write(chars["auth"], auth_bytes,
                              signal_encryption=True)
        except BleEncryptionError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Onboarding auth token write to %s failed: %s",
                self.address, err,
            )
            return state, tx_acknowledged
        # The write is acknowledged before the machine decides; poll
        # the state once a second until it leaves none/undefined.
        state = await self._onboard_state()
        for _ in range(ONBOARD_POLL_ATTEMPTS):
            if state is None or state not in CMID_UNPAIRED:
                break
            await asyncio.sleep(1)
            state = await self._onboard_state()
        return state, tx_acknowledged

    async def _onboard_state(self) -> int | None:
        try:
            raw = await self._read(CHARS[self.family]["onboard"],
                                   signal_encryption=True)
        except BleEncryptionError:
            # Encryption signal handled: proved by ATT/pairing
            # failure, or inferred from a timeout/blank refusal
            # and backing off. Propagate so auth stops here instead
            # of spending CMID/status timeouts repeating it, which
            # is what made live polls take ~65 seconds.
            raise
        except TimeoutError:
            # Reached only when the link already encrypted (or the
            # timeout was not treated as an encryption signal): the
            # plain-link timeout is handled in _op, which pairs
            # through a proxy or warns/back off on a local adapter.
            _LOGGER.warning(
                "Reading onboard status from %s timed out; check it "
                "is powered on, awake and in Bluetooth range.",
                self.address,
            )
            return None
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Could not read onboard status from %s: %s",
                self.address, err,
            )
            return None
        if not raw:
            return None
        self._clear_local_encryption_failure()
        _LOGGER.debug(
            "Onboard status for %s: %s",
            self.address, CMID_STATE_NAMES.get(raw[0], raw[0]),
        )
        return raw[0]

    # -- poll -----------------------------------------------------------
    async def async_status(self) -> BleStatus:
        """One poll; on auth refusal, reconnect and retry once.

        Nespresso Smart authenticates twice per poll cycle: a fresh
        connection covers a link dropped by the TX-level power
        reduction, a stale bond, and transient refusals that a
        same-connection retry cannot.
        """
        status = await self._connect_and_read()
        if not status.auth_required or status.encryption_required:
            # No same-poll reconnect when encryption failed or is
            # backing off: it would only repeat the pair request /
            # plain-link timeouts. The next poll (or an explicit
            # action) is the retry, after backoff.
            return status
        _LOGGER.info(
            "Auth failed for %s, reconnecting for one retry",
            self.address,
        )
        try:
            return await self._connect_and_read()
        except BleUnavailable:
            return status

    async def _connect_and_read(self) -> BleStatus:
        self._encryption_blocked = False
        self._encryption_inferred = False
        self._explicit_action = False
        if not (self.persistent and self._client is not None
                and getattr(self._client, "is_connected", False)):
            try:
                self._client = await self._connect()
            except BleUnavailable:
                raise
            except Exception as err:  # noqa: BLE001
                raise BleUnavailable(str(err)) from err
        try:
            return await self._read_all()
        finally:
            if not self.persistent:
                await self.async_close()

    async def _read_all(self) -> BleStatus:
        chars = CHARS[self.family]
        # Transport connected. status_readable stays False until a
        # protected machine-status read actually parses below.
        status = BleStatus(host=self.address, reachable=True,
                           transport_reachable=True)
        try:
            auth_ok = await self._authenticate()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Bluetooth auth for %s failed unexpectedly: %s",
                self.address, err,
            )
            auth_ok = False

        if self._encryption_blocked:
            status.auth_required = True
            status.encryption_required = True
            status.encryption_inferred = self._encryption_inferred
            status.failure_reason = "encryption_required"
            return status

        if self.family == FAMILY_VMINI:
            await self._read_vmini(status, chars)
            if status.machine_state is None:
                status.auth_required = True
                status.encryption_required = self._encryption_blocked
                status.encryption_inferred = (
                    self._encryption_blocked
                    and self._encryption_inferred)
                status.failure_reason = (
                    "encryption_required" if status.encryption_required
                    else "auth_required")
            else:
                status.status_readable = True
                status.auth_required = False
                status.encryption_required = False
            return status

        # Try the status read even when auth reported failure, like
        # Nespresso Smart: a refused verify can be transient, and
        # this read is the one that decides whether fields populate.
        try:
            raw_status = await self._read(chars["status"],
                                          signal_encryption=True)
        except BleEncryptionError:
            status.auth_required = True
            status.encryption_required = True
            status.encryption_inferred = self._encryption_inferred
            status.failure_reason = "encryption_required"
            return status
        except Exception as err:  # noqa: BLE001
            if auth_ok:
                _LOGGER.warning(
                    "Machine %s refused status read (%s) after auth "
                    "succeeded; fields stay unknown this poll.",
                    self.address, err,
                )
            else:
                _LOGGER.debug(
                    "Status read from %s also refused: %s",
                    self.address, err,
                )
            status.auth_required = True
            status.encryption_required = self._encryption_blocked
            status.encryption_inferred = (
                self._encryption_blocked and self._encryption_inferred)
            status.failure_reason = (
                "encryption_required" if status.encryption_required
                else "auth_required")
            return status
        parser = (
            parse_vertuo_status
            if self.family == FAMILY_VERTUO_NEXT
            else parse_barista_status
        )
        try:
            self._apply(status, parser(raw_status))
        except ValueError as err:
            _LOGGER.warning(
                "Could not parse status from %s (%s, raw=%s); "
                "fields stay unknown this poll.",
                self.address, err, bytes(raw_status).hex(),
            )
            status.failure_reason = "parse_error"
            return status
        status.status_readable = True
        status.auth_required = False
        status.encryption_required = False
        status.failure_reason = None

        info = await self._read_optional(chars["info"])
        if info:
            try:
                self._apply(status, parse_machine_info(self.family, info))
            except ValueError:
                pass
        serial = await self._read_optional(chars["serial"])
        if serial:
            status.serial_number = decode_string(serial) or None

        profile = await self._read_optional(chars.get("profile_version", ""))
        if profile:
            try:
                status.profile_version = parse_profile_version(profile)
            except ValueError:
                pass
        if self.family == FAMILY_BARISTA:
            recipe = await self._read_optional(chars.get("recipe_info", ""))
            if recipe:
                try:
                    status.recipe_count = parse_recipe_count(recipe)
                except ValueError:
                    pass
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
        # Error list is slot 1 of the same characteristic: select it,
        # read, then select slot 0 back. Read-only in effect.
        try:
            await self._write(chars["error_selection"], bytes([1]))
            listed = await self._read_optional(chars["error_info"])
            if listed:
                try:
                    self._apply(status, parse_error_info(listed))
                except ValueError:
                    pass
            await self._write(chars["error_selection"], bytes([0]))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Error list read failed: %s", err)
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
        fota = await self._read_optional(chars.get("fota_status", ""))
        if fota:
            try:
                self._apply(status, parse_fota_status(fota))
            except ValueError:
                pass

    @staticmethod
    def _apply(status: BleStatus, fields: dict) -> None:
        for key, value in fields.items():
            if hasattr(status, key):
                setattr(status, key, value)


    # -- explicit user actions (never called automatically) -------------
    async def _session(self, action):
        self._encryption_blocked = False
        self._encryption_inferred = False
        # A person just pressed/ran this: pairing backoff for polls
        # must not make the action fail without even trying.
        self._explicit_action = True
        if self.persistent and self._client is not None and getattr(
                self._client, "is_connected", False):
            pass  # reuse the persistent link
        else:
            try:
                self._client = await self._connect()
            except BleUnavailable:
                raise
            except Exception as err:  # noqa: BLE001
                raise BleUnavailable(str(err)) from err
        try:
            try:
                auth_ok = await self._authenticate()
            except Exception as err:  # noqa: BLE001
                raise BleAuthError(
                    "auth token needed or wrong; paste the pairing key "
                    "from your Nespresso account in the integration setup"
                ) from err
            if not auth_ok:
                if self._encryption_blocked:
                    if self._encryption_inferred:
                        raise BleEncryptionError(
                            "protected Bluetooth operation timed out "
                            "or was refused; an unencrypted link is "
                            "a possible cause (a dropped link or "
                            "unresponsive machine can look the "
                            "same). If the machine is awake and in "
                            "range: through an ESPHome proxy set "
                            "'active: true' under bluetooth_proxy, "
                            "on a local adapter pair the machine "
                            "once with bluetoothctl on the Home "
                            "Assistant host"
                        )
                    raise BleEncryptionError(
                        "Bluetooth link is not encrypted, so the "
                        "machine refuses protected operations; through "
                        "an ESPHome proxy set 'active: true' under "
                        "bluetooth_proxy, on a local adapter pair the "
                        "machine once with bluetoothctl on the Home "
                        "Assistant host"
                    )
                raise BleAuthError(
                    "auth token needed or wrong; paste the pairing key "
                    "from your Nespresso account in the integration setup"
                )
            return await action()
        finally:
            if not self.persistent:
                await self.async_close()

    async def async_brew(self, brew_type: str, temperature: str):
        """Send the brew command; return (code, reason) or (None, None).

        Explicit button press only. Subscribes to CHAR_COMMAND_RSP first
        (the machine only answers with a subscription, per protocol doc)
        and waits briefly for the answer.
        """
        if self.family != FAMILY_VERTUO_NEXT:
            raise BleUnavailable("brew command only documented for Venus family")
        frame = build_brew_command(brew_type, temperature)
        chars = CHARS[self.family]

        async def action():
            answer: asyncio.Future = asyncio.get_running_loop().create_future()

            def on_notify(_sender, data):
                if not answer.done() and len(data) >= 4 and any(data):
                    answer.set_result(bytes(data))

            subscribed = False
            try:
                await self._op(lambda: self._client.start_notify(
                    chars["command_rsp"], on_notify))
                subscribed = True
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Command response subscribe failed: %s", err)
            try:
                await self._write(chars["command_req"], frame)
                try:
                    rsp = await asyncio.wait_for(answer, 5.0)
                except TimeoutError:
                    return None, None  # acknowledged write, no answer
                return parse_command_response(rsp)
            finally:
                if subscribed:
                    try:
                        await self._client.stop_notify(chars["command_rsp"])
                    except Exception:  # noqa: BLE001
                        pass

        return await self._session(action)

    async def async_set_water_hardness(self, level: int) -> int | None:
        """Write hardness the app way, then read back and return it."""
        frame = build_water_hardness(level)
        chars = CHARS[self.family]

        async def action():
            await self._write(chars["user_settings"], frame)
            raw = await self._read_optional(chars["user_settings"])
            if raw and len(raw) >= 3:
                return parse_user_settings(raw)["water_hardness"]
            return None

        return await self._session(action)

    async def async_set_caps_counter(self, value: int) -> int | None:
        frame = build_caps_counter(value)
        chars = CHARS[self.family]

        async def action():
            await self._write(chars["caps_counter"], frame)
            raw = await self._read_optional(chars["caps_counter"])
            return parse_caps_counter(raw) if raw and len(raw) >= 2 else None

        return await self._session(action)

    async def async_write_raw(self, char_key: str, data: bytes) -> None:
        """Write one documented characteristic (Barista recipe/language,
        VMini FOTA check). Explicit entity action only."""
        char = CHARS[self.family][char_key]
        await self._session(lambda: self._write(char, data))
    async def async_scan_wifi(self) -> list[dict]:
        """Networks the machine can see (Vertuo only, like reference)."""
        if self.family != FAMILY_VERTUO_NEXT:
            raise BleUnavailable("WiFi setup is only supported on Vertuo machines")
        chars = CHARS[self.family]

        async def action():
            networks = []
            for index in range(WIFI_SCAN_MAX_ENTRIES):
                await self._write(chars["wifi_scan_select"],
                                  index.to_bytes(2, "little"))
                await asyncio.sleep(0.2)
                entry = parse_wifi_scan_entry(
                    await self._read(chars["wifi_scan_result"]))
                if entry is None:
                    break
                networks.append(entry)
            return networks

        return await self._session(action)

    async def async_configure_wifi(self, market: str, ssid: str,
                                   password: str, security_type: int,
                                   connection_index: int = 255) -> dict:
        """Put the machine on a Wi-Fi network, app sequence: market
        code first, then setup frame; read back current Wi-Fi status.
        Explicit service call only; password never logged/returned."""
        if self.family != FAMILY_VERTUO_NEXT:
            raise BleUnavailable("WiFi setup is only supported on Vertuo machines")
        code = validate_market(market)
        frame = build_wifi_setup_frame(ssid, password, security_type,
                                       connection_index)
        chars = CHARS[self.family]

        async def action():
            await self._write(chars["iot_market"], code.encode("ascii"))
            await self._write(chars["wifi_setup"], frame)
            _LOGGER.info("WiFi credentials for %s written to %s, "
                         "watch the WiFi status sensor", ssid, self.address)
            raw = await self._read_optional(chars["wifi_current"])
            return parse_wifi_current(raw) if raw else {}

        return await self._session(action)

    async def async_send_command(self, payload: bytes) -> dict:
        """Raw frame to the family command characteristic, explicit
        service call only; report what came back (reference record)."""
        channel = COMMAND_CHANNELS.get(self.family)
        if channel is None:
            raise BleUnavailable(f"{self.family} has no command channel")
        chars = CHARS[self.family]
        cmd_uuid, rsp_uuid = chars[channel[0]], chars[channel[1]]
        record = {"request": payload.hex(),
                  "command_characteristic": cmd_uuid,
                  "response_characteristic": rsp_uuid,
                  "subscribed": False, "write": None,
                  "notifications": {}, "response": None}

        async def action():
            answer: asyncio.Future = asyncio.get_running_loop().create_future()

            def on_notify(_sender, data):
                record["notifications"][rsp_uuid] = bytes(data).hex()
                if not answer.done() and any(data):
                    answer.set_result(bytes(data))

            try:
                await self._op(lambda: self._client.start_notify(
                    rsp_uuid, on_notify))
                record["subscribed"] = True
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Command response subscribe failed: %s", err)
            try:
                await self._write(cmd_uuid, payload)  # written once only
                record["write"] = "accepted"
                if record["subscribed"]:
                    try:
                        rsp = await asyncio.wait_for(answer, 10.0)
                        record["response"] = rsp.hex()
                    except TimeoutError:
                        pass  # accepted, machine said nothing
            except Exception as err:  # noqa: BLE001
                record["write"] = f"refused: {err}"
                raise
            finally:
                if record["subscribed"]:
                    try:
                        await self._client.stop_notify(rsp_uuid)
                    except Exception:  # noqa: BLE001
                        pass
            return record

        return await self._session(action)

