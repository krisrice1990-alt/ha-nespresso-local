"""Simulated regression tests for Bluetooth encryption pairing.

Live pattern being regressed: discovery finds the machine, onboard
status read times out on a plain link, CMID write fails (sometimes
"Service Discovery has not been performed yet"), status read is
refused, and every poll repeats it. Simulated only — not live
machine verification. Fake addresses only.
"""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"

pkg = types.ModuleType("nespresso_local")
pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", pkg)
for name in ("client", "ble_client"):
    if f"nespresso_local.{name}" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            f"nespresso_local.{name}", PKG / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"nespresso_local.{name}"] = mod
        spec.loader.exec_module(mod)

ble = sys.modules["nespresso_local.ble_client"]
CHARS = ble.CHARS[ble.FAMILY_VERTUO_NEXT]
BY_UUID = {v: k for k, v in CHARS.items()}
TOKEN = "8a1b2c3d4e5f6071"
_counter = [0]


def _address():
    _counter[0] += 1
    return f"AA:BB:CC:DD:EE:{_counter[0]:02X}"


class _FakeGatt:
    """Plain link until pair() succeeds; then protected ops answer."""

    def __init__(self, backend_id="partial", plain_mode="timeout",
                 pair_fails=False, discovery_error_once=False,
                 discovery_recovers=True):
        self.backend_id = backend_id
        self.plain_mode = plain_mode  # timeout | blank | att | none
        self.pair_fails = pair_fails
        self.discovery_error_once = discovery_error_once
        self.discovery_recovers = discovery_recovers
        self.is_connected = True
        self.encrypted = plain_mode == "none"
        self.pair_calls = 0
        self.get_services_calls = 0
        self.services = [object()]
        self.events = []
        self.writes = []

    def _plain_error(self):
        if self.plain_mode == "timeout":
            raise TimeoutError()
        if self.plain_mode == "blank":
            raise Exception("")
        if self.plain_mode == "att":
            cause = Exception("proxy")
            cause.error = type("E", (), {"error": 15})()
            err = Exception("insufficient encryption")
            err.__cause__ = cause
            raise err
        raise AssertionError("plain error in encrypted mode")

    async def pair(self):
        self.pair_calls += 1
        self.events.append("pair")
        if self.pair_fails:
            raise Exception("Pairing failed due to error: 99")
        self.encrypted = True

    async def get_services(self):
        self.get_services_calls += 1
        self.events.append("get_services")
        if self.discovery_recovers:
            self.services = [object()]
        return self.services

    async def read_gatt_char(self, uuid):
        key = BY_UUID[uuid]
        self.events.append(f"read:{key}")
        if key in ("onboard", "status") and not self.encrypted:
            self._plain_error()
        if key == "onboard":
            return bytes([2])  # final: holds a token
        if key == "status":
            return bytes([0, 0b10000010, 0])  # ready, lever closed
        return b""

    async def write_gatt_char(self, uuid, data, response=True):
        key = BY_UUID[uuid]
        self.events.append(f"write:{key}")
        self.writes.append((key, bytes(data)))
        if key == "auth" and self.discovery_error_once:
            self.discovery_error_once = False
            self.services = []
            raise Exception(
                "Service Discovery has not been performed yet")
        if key == "auth" and not self.encrypted:
            self._plain_error()

    async def disconnect(self):
        self.is_connected = False


def _client(address, fake, persistent=True):
    client = ble.NespressoBleClient(
        address, ble.FAMILY_VERTUO_NEXT, TOKEN, persistent=persistent)
    client._client = fake
    return client


def test_onboard_timeout_through_proxy_pairs_and_retries():
    address = _address()
    fake = _FakeGatt(plain_mode="timeout")
    try:
        assert asyncio.run(_client(address, fake)._authenticate()) is True
        assert fake.pair_calls == 1
        assert ble.needs_encryption(address) is True
        # Pair happens after the timed-out onboard read, before the
        # retried onboard read and any CMID write.
        assert fake.events[:4] == [
            "read:onboard", "pair", "read:onboard", "write:auth"]
    finally:
        ble.forget_encryption(address)


def test_blank_and_att_refusals_also_pair_through_proxy():
    for mode in ("blank", "att"):
        address = _address()
        fake = _FakeGatt(plain_mode=mode)
        try:
            assert asyncio.run(
                _client(address, fake)._authenticate()) is True
            assert fake.pair_calls == 1
            assert ble.needs_encryption(address) is True
        finally:
            ble.forget_encryption(address)


def test_remembered_encryption_pairs_before_protected_reads():
    address = _address()
    ble.remember_encryption(address)
    fake = _FakeGatt(plain_mode="timeout")
    try:
        assert asyncio.run(_client(address, fake)._authenticate()) is True
        assert fake.events[0] == "pair"
        assert fake.events[1] == "read:onboard"
    finally:
        ble.forget_encryption(address)


def test_failed_pairing_backs_off_and_poll_stops_fast():
    address = _address()
    fake = _FakeGatt(plain_mode="timeout", pair_fails=True)
    try:
        status = asyncio.run(_client(address, fake).async_status())
        assert status.encryption_required is True
        assert status.auth_required is True
        assert fake.pair_calls == 1
        # No CMID write / status read spent on the plain link, and
        # async_status does not reconnect-retry the same poll.
        assert "write:auth" not in fake.events
        assert "read:status" not in fake.events

        # Next poll immediately: remembered, but pairing backs off
        # and no protected read is attempted at all.
        fake2 = _FakeGatt(plain_mode="timeout", pair_fails=True)
        status2 = asyncio.run(_client(address, fake2).async_status())
        assert status2.encryption_required is True
        assert fake2.pair_calls == 0
        assert fake2.events == []

        # An explicit user action bypasses poll backoff and tries.
        fake3 = _FakeGatt(plain_mode="timeout", pair_fails=True)
        client3 = _client(address, fake3)
        try:
            asyncio.run(client3._session(lambda: asyncio.sleep(0)))
            raise AssertionError("expected BleEncryptionError")
        except ble.BleEncryptionError:
            pass
        assert fake3.pair_calls == 1
    finally:
        ble.forget_encryption(address)


def test_service_discovery_error_rediscovers_before_cmid_retry():
    address = _address()
    fake = _FakeGatt(plain_mode="none", discovery_error_once=True)
    try:
        assert asyncio.run(_client(address, fake)._authenticate()) is True
        assert fake.get_services_calls >= 1
        # CMID attempted, discovery recovered, CMID retried, verify.
        auth_writes = [e for e in fake.events if e == "write:auth"]
        assert len(auth_writes) == 2
        assert fake.events.index("get_services") > fake.events.index(
            "write:auth")
    finally:
        ble.forget_encryption(address)


def test_service_discovery_error_reconnects_fresh_if_needed():
    address = _address()
    stale = _FakeGatt(plain_mode="none", discovery_error_once=True,
                      discovery_recovers=False)
    fresh = _FakeGatt(plain_mode="none")
    client = _client(address, stale)

    async def fake_connect():
        return fresh

    client._connect = fake_connect
    try:
        assert asyncio.run(client._authenticate()) is True
        assert client._client is fresh
        assert ("auth", bytes.fromhex(TOKEN)) in fresh.writes
        assert stale.is_connected is False
    finally:
        ble.forget_encryption(address)


def test_successful_encrypted_session_reads_status():
    address = _address()
    fake = _FakeGatt(plain_mode="timeout")
    try:
        status = asyncio.run(_client(address, fake).async_status())
        assert status.machine_state == "ready"
        assert status.auth_required is False
        assert status.encryption_required is False
        assert fake.pair_calls == 1
    finally:
        ble.forget_encryption(address)


def test_local_adapter_timeout_never_pairs_and_backs_off():
    address = _address()
    fake = _FakeGatt(backend_id="bluez_dbus", plain_mode="timeout")
    try:
        status = asyncio.run(_client(address, fake).async_status())
        assert status.encryption_required is True
        assert fake.pair_calls == 0  # BlueZ owns security; no pair()
        assert ble.needs_encryption(address) is True
        assert "write:auth" not in fake.events

        # Next poll backs off: no onboard timeout spent again.
        fake2 = _FakeGatt(backend_id="bluez_dbus", plain_mode="timeout")
        status2 = asyncio.run(_client(address, fake2).async_status())
        assert status2.encryption_required is True
        assert fake2.events == []
        assert fake2.pair_calls == 0
    finally:
        ble.forget_encryption(address)


def test_encryption_memory_forget_clears_backoff():
    address = _address()
    ble.remember_encryption(address)
    ble._PAIR_FAILURES[address] = 3
    ble.forget_encryption(address)
    assert ble.needs_encryption(address) is False
    assert address not in ble._PAIR_FAILURES
