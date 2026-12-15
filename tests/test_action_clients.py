"""Regression tests: brew/settings/services must connect like polling.

Audit blocker B2: explicit-action BLE sessions must receive the Home
Assistant Bluetooth device_provider, exactly as polling does, or
NespressoBleClient._connect() can only raise "not seen by Bluetooth".
Simulated only — not live machine verification.
"""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"
ADDRESS = "AA:BB:CC:DD:EE:FF"
FAKE_DEVICE = object()
_provider_calls = []


# -- minimal Home Assistant stubs (coordinator imports HA) -------------
class _DataUpdateCoordinator:
    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass
        self.name = name
        self.update_interval = update_interval
        self.data = None
        self.last_update_success = True
        self.refresh_requests = 0
        self.shutdown_calls = 0

    def __class_getitem__(cls, item):
        return cls

    async def async_request_refresh(self):
        self.refresh_requests += 1

    def async_update_listeners(self):
        pass

    async def async_shutdown(self):
        self.shutdown_calls += 1


def _install_ha_stubs():
    if "homeassistant" in sys.modules:
        return
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    update_coordinator = types.ModuleType(
        "homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = _DataUpdateCoordinator

    class _UpdateFailed(Exception):
        pass

    update_coordinator.UpdateFailed = _UpdateFailed
    components = types.ModuleType("homeassistant.components")
    components.__path__ = []
    bluetooth = types.ModuleType("homeassistant.components.bluetooth")

    def async_ble_device_from_address(hass, address, connectable=True):
        _provider_calls.append((address, connectable))
        return FAKE_DEVICE

    bluetooth.async_ble_device_from_address = async_ble_device_from_address
    components.bluetooth = bluetooth
    storage = types.ModuleType("homeassistant.helpers.storage")

    class _Store:
        stored = {}
        saved = None

        def __init__(self, hass, version, key):
            self.key = key

        async def async_load(self):
            return dict(_Store.stored)

        def async_delay_save(self, data_fn, delay):
            _Store.saved = data_fn()

        async def async_save(self, data):
            _Store.saved = data

    storage.Store = _Store
    helpers.storage = storage
    ha.core = core
    ha.helpers = helpers
    ha.components = components
    sys.modules.update({
        "homeassistant": ha,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.update_coordinator": update_coordinator,
        "homeassistant.components": components,
        "homeassistant.components.bluetooth": bluetooth,
        "homeassistant.helpers.storage": storage,
    })


_install_ha_stubs()

_pkg = types.ModuleType("nespresso_local")
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", _pkg)
for _name in ("client", "ble_client", "const", "models", "coordinator"):
    if f"nespresso_local.{_name}" not in sys.modules:
        _spec = importlib.util.spec_from_file_location(
            f"nespresso_local.{_name}", PKG / f"{_name}.py")
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules[f"nespresso_local.{_name}"] = _mod
        _spec.loader.exec_module(_mod)

ble = sys.modules["nespresso_local.ble_client"]
coordinator_mod = sys.modules["nespresso_local.coordinator"]


class _FakeBleClient:
    """Records construction kwargs; every action succeeds."""

    instances = []

    def __init__(self, address, family, auth_token=None,
                 device_provider=None, send_tx_level=True,
                 persistent=False, encryption_learned_callback=None):
        self.address = address
        self.family = family
        self.auth_token = auth_token
        self.device_provider = device_provider
        self.send_tx_level = send_tx_level
        self.persistent = persistent
        self.closed = False
        self.encryption_learned_callback = encryption_learned_callback
        _FakeBleClient.instances.append(self)

    async def async_status(self):
        status = ble.BleStatus(host=self.address, reachable=True,
                               transport_reachable=True,
                               status_readable=True)
        status.machine_state = "ready"
        return status

    async def async_brew(self, brew_type, temperature):
        return ("ack", None)

    async def async_set_water_hardness(self, level):
        return level

    async def async_set_caps_counter(self, value):
        return value

    async def async_write_raw(self, char_key, data):
        return None

    async def async_scan_wifi(self):
        return []

    async def async_configure_wifi(self, market, ssid, password,
                                   security_type, connection_index=255):
        return {}

    async def async_send_command(self, payload):
        return {"request": payload.hex()}

    async def async_close(self):
        self.closed = True


def _coordinator():
    _FakeBleClient.instances = []
    _provider_calls.clear()
    coord = coordinator_mod.NespressoCoordinator(
        object(),
        {"address": ADDRESS, "family": "vertuo_next",
         "auth_token": "8a1b2c3d4e5f6071"},
        options={}, entry_id="test-entry",
    )
    return coord


def _with_fake_client(fn):
    original = coordinator_mod.NespressoBleClient
    coordinator_mod.NespressoBleClient = _FakeBleClient
    try:
        return fn()
    finally:
        coordinator_mod.NespressoBleClient = original


def test_client_factory_passes_device_provider():
    coord = _coordinator()

    def run():
        client = coord._client()
        assert client.address == ADDRESS
        assert client.family == "vertuo_next"
        assert client.device_provider is not None
        assert client.encryption_learned_callback is not None
        # The provider is the coordinator's HA Bluetooth lookup and
        # returns the connectable device for this address.
        assert client.device_provider() is FAKE_DEVICE
        assert _provider_calls == [(ADDRESS, True)]

    _with_fake_client(run)


def test_every_explicit_action_gets_device_provider():
    coord = _coordinator()

    async def run():
        # Brew, settings (numbers + raw writes for Barista selects /
        # VMini FOTA button) and services (scan/configure/send).
        assert await coord.async_brew() == ("ack", None)
        assert await coord.async_set_water_hardness(2) == 2
        assert await coord.async_set_caps_counter(10) == 10
        await coord.async_write_raw("fota_command", bytes([0x00]))
        assert await coord.async_scan_wifi() == []
        assert await coord.async_configure_wifi(
            "CA", "HomeWiFi", "secret", 3) == {}
        assert await coord.async_send_command(b"\x03\x05") == {
            "request": "0305"}

    _with_fake_client(lambda: asyncio.run(run()))
    assert len(_FakeBleClient.instances) == 7
    for client in _FakeBleClient.instances:
        assert client.device_provider is not None
        assert client.device_provider() is FAKE_DEVICE


def test_polling_uses_same_factory_with_device_provider():
    coord = _coordinator()

    async def run():
        data = await coord._async_ble_update()
        assert data.reachable is True
        assert data.machine_state == "ready"

    _with_fake_client(lambda: asyncio.run(run()))
    assert len(_FakeBleClient.instances) == 1
    assert _FakeBleClient.instances[0].device_provider() is FAKE_DEVICE


def test_action_session_connects_through_fake_provider():
    """Real NespressoBleClient._session/_connect with a fake provider."""
    seen = {}

    class _FakeGatt:
        is_connected = True

        async def disconnect(self):
            self.is_connected = False

    async def fake_establish_connection(client_cls, device, address,
                                        max_attempts=3):
        seen["device"] = device
        seen["address"] = address
        return _FakeGatt()

    retry = types.ModuleType("bleak_retry_connector")
    retry.establish_connection = fake_establish_connection
    bleak = types.ModuleType("bleak")
    bleak.BleakClient = object
    saved = {name: sys.modules.get(name)
             for name in ("bleak_retry_connector", "bleak")}
    sys.modules["bleak_retry_connector"] = retry
    sys.modules["bleak"] = bleak
    try:
        client = ble.NespressoBleClient(
            ADDRESS, "vertuo_next", auth_token="8a1b2c3d4e5f6071",
            device_provider=lambda: FAKE_DEVICE)

        async def fake_auth():
            return True

        client._authenticate = fake_auth

        async def action():
            return "connected"

        assert asyncio.run(client._session(action)) == "connected"
        assert seen == {"device": FAKE_DEVICE, "address": ADDRESS}

        # No provider / device not seen still fails closed.
        blind = ble.NespressoBleClient(ADDRESS, "vertuo_next")
        try:
            asyncio.run(blind._connect())
        except ble.BleUnavailable as err:
            assert "not seen by Bluetooth" in str(err)
        else:
            raise AssertionError("expected BleUnavailable")
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


def test_encryption_memory_persists_with_counters():
    """needs_encryption survives restart via the counters Store."""
    storage = sys.modules["homeassistant.helpers.storage"]
    coord = _coordinator()
    ble.forget_encryption(ADDRESS)
    storage.Store.stored = {
        "brew_total": 1, "brews_since_descaling": 1,
        "last_descaling": 1.0, "machine_state": "ready",
        "needs_encryption": True, "encryption_address": ADDRESS,
    }
    storage.Store.saved = None
    try:
        asyncio.run(coord.async_load_counters())
        assert ble.needs_encryption(ADDRESS) is True
        coord._save_counters()
        assert storage.Store.saved["needs_encryption"] is True
        assert storage.Store.saved["encryption_address"] == ADDRESS

        # A different machine under this entry does not inherit it.
        ble.forget_encryption(ADDRESS)
        storage.Store.stored["encryption_address"] = "AA:BB:CC:DD:EE:99"
        asyncio.run(coord.async_load_counters())
        assert ble.needs_encryption(ADDRESS) is False
    finally:
        ble.forget_encryption(ADDRESS)
