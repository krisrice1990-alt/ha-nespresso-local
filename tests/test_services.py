"""Synthetic tests for configure_wifi / scan_wifi / send_command helpers."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))

from nespresso_local.ble_client import (  # noqa: E402
    WIFI_SECURITY_TYPES,
    build_wifi_setup_frame,
    parse_command_payload,
    parse_wifi_scan_entry,
    validate_market,
)


def _raises(fn):
    try:
        fn()
    except ValueError:
        return True
    return False


def test_wifi_frame_layout():
    frame = build_wifi_setup_frame("MyNetwork", "hunter2",
                                   WIFI_SECURITY_TYPES["wpa2"])
    assert len(frame) == 119
    assert frame[0] == 0  # DHCP
    assert frame[1:10] == b"MyNetwork"
    assert frame[33] == 3  # wpa2
    assert frame[34:41] == b"hunter2"
    assert frame[118] == 255  # manual connection index
    assert frame.count(0) == 119 - 9 - 1 - 7 - 1


def test_wifi_frame_validation():
    assert _raises(lambda: build_wifi_setup_frame("", "x", 3))
    assert _raises(lambda: build_wifi_setup_frame("x" * 33, "x", 3))
    assert _raises(lambda: build_wifi_setup_frame("ok", "x" * 65, 3))
    assert _raises(lambda: build_wifi_setup_frame("ok", "x", 4))  # no type 4
    assert _raises(lambda: build_wifi_setup_frame("ok", "x", 3, 256))
    # open network: empty passphrase fine
    assert build_wifi_setup_frame("ok", "", 0)[33] == 0


def test_market_validation():
    assert validate_market("ca") == "CA"
    assert validate_market(" GB ") == "GB"
    assert _raises(lambda: validate_market("CAN"))
    assert _raises(lambda: validate_market("C1"))


def test_scan_entry_parse_and_sentinel():
    entry = bytearray(42)
    entry[0] = 3
    entry[1:10] = b"MyNetwork"
    entry[33:35] = (-55).to_bytes(2, "big", signed=True)
    entry[35] = 7
    parsed = parse_wifi_scan_entry(bytes(entry))
    assert parsed == {"ssid": "MyNetwork", "security": "wpa2",
                      "security_type": 3, "signal_strength": -55,
                      "connection_index": 7}
    end = bytearray(42)
    end[0] = 0xFF
    assert parse_wifi_scan_entry(bytes(end)) is None
    assert _raises(lambda: parse_wifi_scan_entry(b"\x03short"))


def test_command_payload_parse():
    assert parse_command_payload(
        "03050704000000000002000000000000000000") == bytes.fromhex(
        "03050704000000000002000000000000000000")
    assert parse_command_payload("03 05:07") == b"\x03\x05\x07"
    assert _raises(lambda: parse_command_payload(""))
    assert _raises(lambda: parse_command_payload("zz"))
    assert _raises(lambda: parse_command_payload("030"))  # odd hex
    assert _raises(lambda: parse_command_payload("ab" * 65))  # too long
