"""Synthetic-byte tests for BLE parsing — not live machine verification."""
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"

# Load client + ble_client without Home Assistant.
pkg = types.ModuleType("nespresso_local")
pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", pkg)
for name in ("client", "ble_client"):
    spec = importlib.util.spec_from_file_location(
        f"nespresso_local.{name}", PKG / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"nespresso_local.{name}"] = mod
    spec.loader.exec_module(mod)

ble = sys.modules["nespresso_local.ble_client"]


def test_family_from_uuid():
    assert ble.family_from_service_uuids(
        ["06AA1910-F22A-11E3-9DAA-0002A5D5C51B"]
    ) == "vertuo_next"
    assert ble.family_from_service_uuids(["96600100-526e-4676-a11a-af1eb848165b"]) == "vmini"
    assert ble.family_from_service_uuids(["65241910-0253-11e7-93ae-92361f002671"]) == "barista"
    assert ble.family_from_service_uuids(["0000180a-0000-1000-8000-00805f9b34fb"]) is None


def test_normalize_auth_token():
    assert ble.normalize_auth_token("8a1b2c3d4e5f6071") == "8a1b2c3d4e5f6071"
    # 32-char pairing key -> 8 + first 15
    assert ble.normalize_auth_token("a1b2c3d4e5f60718293a4b5c6d7e8f90") == "8a1b2c3d4e5f6071"
    assert ble.normalize_auth_token("not-hex!") is None
    assert ble.normalize_auth_token("") is None


def test_vertuo_status_ready_water_empty():
    # b0: water empty (bit0) + descaling (bit2); b1: state 2 ready,
    # lever closed (bit7), capsule full (bit6); b2: state high 0
    data = bytes([0b00000101, 0b11000010, 0x00, 0, 1, 0, 0x3F, 0])
    s = ble.parse_vertuo_status(data)
    assert s["machine_state"] == "ready"
    assert s["water_tank_empty"] is True
    assert s["descaling_needed"] is True
    assert s["cleaning_needed"] is False
    assert s["error_present"] is False
    assert s["capsule_container_full"] is True
    assert s["brewing_unit_closed"] is True


def test_vertuo_status_power_save_and_high_state():
    # state 9 power_save; state 19 tank_empty = low 3 + high 0x10
    assert ble.parse_vertuo_status(bytes([0, 9, 0]))["machine_state"] == "power_save"
    assert ble.parse_vertuo_status(bytes([0, 3, 0x10]))["machine_state"] == "tank_empty"


def test_barista_status():
    # b0 error bit3; b1 state 1 ready <<2
    s = ble.parse_barista_status(bytes([0b00001000, 1 << 2]))
    assert s["machine_state"] == "ready" and s["error_present"] is True


def test_machine_info_vertuo():
    # hw 21.2=2120? version2: 2120//100=21, %100=20 -> use 2102; fw 17.3 -> 1703
    def u16(v):
        return v.to_bytes(2, "big")

    data = u16(2102) + u16(100) + u16(1703) + u16(200) + u16(31404) + b"\x01\x02\x03\x04\x05\x06"
    info = ble.parse_machine_info("vertuo_next", data)
    assert info["hardware_version"] == "21.2"
    assert info["firmware_version"] == "17.3"
    assert info["connectivity_fw_version"] == "3.14.4"


def test_wifi_current_connected_with_ip():
    data = bytearray(60)
    data[:8] = b"HomeWiFi"
    data[32] = 0
    data[33] = 2  # connected
    data[34:38] = bytes([192, 168, 1, 123])
    w = ble.parse_wifi_current(bytes(data))
    assert w == {"wifi_status": "connected", "wifi_ssid": "HomeWiFi",
                 "wifi_ip": "192.168.1.123"}


def test_wifi_current_additional_info_wins():
    data = bytearray(60)
    data[32] = 26  # wrong_password beats status byte
    data[33] = 0
    assert ble.parse_wifi_current(bytes(data))["wifi_status"] == "wrong_password"


def test_error_info_little_endian():
    assert ble.parse_error_info(bytes([0, 0x34, 0x12]))["error_code"] == 0x1234


def test_vmini_shadow():
    header = "machineStatus,str;descalingAlert,bool;errorCode,str;waterHardness,int"
    s = ble.parse_vmini_shadow(header, "ready,1,no error,2")
    assert s["machine_state"] == "ready"
    assert s["descaling_needed"] is True
    assert s["error_present"] is False
    assert s["water_hardness"] == 2


def test_asset_versions():
    v = ble.parse_asset_versions("fmw-main,4.5.3,1.1.0;fmw-connectivity,3.18.0,2.0.0")
    assert v == {"fmw-main": "4.5.3", "fmw-connectivity": "3.18.0"}


def test_brew_command_frame():
    frame = ble.build_brew_command("espresso", "medium")
    assert len(frame) == 19
    assert frame[:10] == bytes([3, 5, 7, 4, 0, 0, 0, 0, 0, 1])
    assert frame[10:] == bytes(9)
    # temperature low=1 high=2; lungo=2, hot_water=4, americano=5
    assert ble.build_brew_command("lungo", "high")[8:10] == bytes([2, 2])
    assert ble.build_brew_command("hot_water", "low")[8:10] == bytes([1, 4])
    assert ble.build_brew_command("americano", "medium")[9] == 5
    for bad in (("nope", "medium"), ("espresso", "warm")):
        try:
            ble.build_brew_command(*bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_command_response_codes():
    assert ble.parse_command_response(bytes.fromhex("83050120") + bytes(16)) == ("ack", None)
    assert ble.parse_command_response(bytes([0x83, 5, 2, 0x24, 18])) == (
        "conditions_not_fulfilled", "slider_not_opened")
    assert ble.parse_command_response(bytes([0x83, 5, 1, 0x36])) == ("out_of_range", None)
    assert ble.parse_command_response(bytes([0x83, 5, 1, 0xFF])) == ("invalid", None)
    assert ble.parse_command_response(b"\x83\x05") == ("unknown", None)
    assert ble.parse_command_response(bytes(19)) == ("unknown", None)


def test_water_hardness_encode_decode():
    assert ble.build_water_hardness(0) == bytes([0xFF, 0xFF, 0, 0xFF])
    assert ble.build_water_hardness(4) == bytes([0xFF, 0xFF, 4, 0xFF])
    assert ble.parse_user_settings(bytes([0xFF, 0xFF, 3, 0xFF])) == {"water_hardness": 3}
    for bad in (-1, 5):
        try:
            ble.build_water_hardness(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_caps_counter_encode_decode():
    assert ble.build_caps_counter(0) == b"\x00\x00"
    assert ble.build_caps_counter(0x1234) == b"\x12\x34"
    assert ble.parse_caps_counter(b"\x12\x34") == 0x1234
    assert ble.parse_caps_counter(ble.build_caps_counter(65535)) == 65535
    try:
        ble.build_caps_counter(65536)
        raise AssertionError("overflow")
    except ValueError:
        pass


def test_generate_auth_token():
    tokens = {ble.generate_auth_token() for _ in range(50)}
    assert len(tokens) == 50  # random, not a constant
    for token in tokens:
        assert len(token) == 16 and token[0] == "8"  # CMID marker nibble
        assert set(token) <= set("0123456789abcdef")
        assert ble.normalize_auth_token(token) == token


def test_resolve_auth_token_empty_generates():
    # Empty confirm field (never paired) -> generated token, stored.
    for empty in ("", "   ", None):
        token = ble.resolve_auth_token(empty)
        assert token is not None and len(token) == 16 and token[0] == "8"
    assert ble.resolve_auth_token("") != ble.resolve_auth_token("")


def test_resolve_auth_token_supplied_and_invalid():
    assert ble.resolve_auth_token("8a1b2c3d4e5f6071") == "8a1b2c3d4e5f6071"
    assert ble.resolve_auth_token(
        "a1b2c3d4e5f60718293a4b5c6d7e8f90") == "8a1b2c3d4e5f6071"
    assert ble.resolve_auth_token("not-a-token") is None
    assert ble.resolve_auth_token("abcd") is None


# -- auth sequence (fake GATT client, no hardware) -----------------------
import asyncio


class _FakeGatt:
    """Venus machine stub: onboard state, TX/CMID writes, status read."""

    def __init__(self, state=0, tx_fails=False, cmid_fails=0,
                 accepts=True, backend_id="partial"):
        self.state = state
        self.tx_fails = tx_fails
        self.cmid_fails = cmid_fails
        self.accepts = accepts
        self.backend_id = backend_id
        self.is_connected = True
        self.writes = []
        self.pair_calls = 0
        chars = ble.CHARS[ble.FAMILY_VERTUO_NEXT]
        self._by_uuid = {v: k for k, v in chars.items()}

    async def read_gatt_char(self, uuid):
        key = self._by_uuid[uuid]
        if key == "onboard":
            return bytes([self.state])
        if key == "status":
            if self.state in (1, 2) and self.accepts:
                return bytes([0, 0b10000010, 0])  # ready, lever closed
            raise Exception("Read not permitted")
        return b""

    async def write_gatt_char(self, uuid, data, response=True):
        key = self._by_uuid[uuid]
        self.writes.append((key, bytes(data)))
        if key == "pair" and self.tx_fails:
            raise Exception("TX write refused")
        if key == "auth":
            if self.cmid_fails:
                self.cmid_fails -= 1
                raise Exception("CMID write refused")
            if self.state in ble.CMID_UNPAIRED and self.accepts:
                self.state = 2

    async def pair(self):
        self.pair_calls += 1

    async def disconnect(self):
        self.is_connected = False


def _auth_client(fake):
    client = ble.NespressoBleClient(
        "AA:BB:CC:DD:EE:FF", ble.FAMILY_VERTUO_NEXT, "8a1b2c3d4e5f6071"
    )
    client._client = fake
    return client


def test_auth_tx_refused_still_writes_cmid():
    # Regression (.10): a refused TX-level write used to abort auth
    # before any CMID write, so the machine could never pair.
    ble.ONBOARD_RETRY_DELAY = 0
    fake = _FakeGatt(state=0, tx_fails=True)
    assert asyncio.run(_auth_client(fake)._authenticate()) is True
    assert [k for k, _ in fake.writes].count("auth") >= 1
    assert fake.state == 2


def test_auth_onboard_retries_after_cmid_failure():
    ble.ONBOARD_RETRY_DELAY = 0
    fake = _FakeGatt(state=0, cmid_fails=1)
    assert asyncio.run(_auth_client(fake)._authenticate()) is True
    assert [k for k, _ in fake.writes].count("pair") == 2


def test_auth_app_paired_machine_refuses_without_raising():
    # FINAL with somebody else's token: no onboarding/TX, verify
    # refused, False returned (caller reports auth_required).
    fake = _FakeGatt(state=2, accepts=False)
    assert asyncio.run(_auth_client(fake)._authenticate()) is False
    assert "pair" not in [k for k, _ in fake.writes]


def test_op_never_pairs_on_local_adapter():
    # BlueZ raises link security itself; pair() there only fails and
    # masks the read. A bleak typed code must not trigger it.
    fake = _FakeGatt(backend_id="bluez_dbus")
    client = _auth_client(fake)
    err = Exception("insufficient authentication")
    err.code = 5

    async def refused():
        raise err

    try:
        asyncio.run(client._op(refused))
        raise AssertionError("should have raised")
    except Exception as raised:
        assert raised is err
    assert fake.pair_calls == 0
    assert ble._att_code(err) is None


def test_op_pairs_once_through_proxy_on_att_error():
    fake = _FakeGatt(backend_id="partial")
    client = _auth_client(fake)
    calls = []

    class _ProxyError(Exception):
        pass

    cause = Exception("proxy")
    cause.error = type("E", (), {"error": 5})()
    err = _ProxyError("insufficient authentication")
    err.__cause__ = cause

    async def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise err
        return b"ok"

    assert asyncio.run(client._op(flaky)) == b"ok"
    assert fake.pair_calls == 1


def test_async_status_reconnects_once_on_auth_refusal():
    client = _auth_client(_FakeGatt())
    results = [
        ble.BleStatus(host="x", reachable=True, auth_required=True),
        ble.BleStatus(host="x", reachable=True, machine_state="ready"),
    ]
    calls = []

    async def fake_connect_and_read():
        calls.append(1)
        return results[len(calls) - 1]

    client._connect_and_read = fake_connect_and_read
    status = asyncio.run(client.async_status())
    assert status.machine_state == "ready"
    assert len(calls) == 2
