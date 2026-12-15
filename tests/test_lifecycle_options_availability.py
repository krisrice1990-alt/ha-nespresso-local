"""Regression tests for lifecycle, options and availability (.15).

Lifecycle close/unload, persistent/send-TX/force-brew options, and
transport-vs-readable-status availability. Simulated HA objects only;
not live machine verification.
"""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"
ADDRESS = "AA:BB:CC:DD:EE:FF"

# Reuse the HA stubs + fake BLE client from the action-client tests.
_spec = importlib.util.spec_from_file_location(
    "test_action_clients_base", Path(__file__).with_name(
        "test_action_clients.py"))
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

ble = base.ble
coordinator_mod = base.coordinator_mod
# Other test files reload ble_client into sys.modules; align the
# exception class with the one the coordinator module captured.
ble.BleUnavailable = coordinator_mod.BleUnavailable
UpdateFailed = sys.modules[
    "homeassistant.helpers.update_coordinator"].UpdateFailed


def _coordinator(options=None, name="Vertuo Next"):
    base._FakeBleClient.instances = []
    return coordinator_mod.NespressoCoordinator(
        object(),
        {"address": ADDRESS, "family": "vertuo_next", "name": name,
         "auth_token": "8a1b2c3d4e5f6071"},
        options=options or {}, entry_id="test-entry",
    )


def _run(coro):
    return asyncio.run(coro)


# -- options wiring / client ownership ----------------------------------

def test_options_reach_client_and_nonpersistent_closes_each_session():
    coord = _coordinator({"persistent_connection": False,
                          "send_tx_level": False})

    async def run():
        await coord._async_update_data()
        await coord.async_scan_wifi()
        clients = base._FakeBleClient.instances
        assert len(clients) == 2
        assert clients[0] is not clients[1]
        for client in clients:
            assert client.persistent is False
            assert client.send_tx_level is False
            assert client.device_provider is not None
            assert client.closed is True
        await coord.async_close()

    base._with_fake_client(lambda: _run(run()))


def test_persistent_reuses_one_client_until_close():
    coord = _coordinator({"persistent_connection": True,
                          "send_tx_level": True})

    async def run():
        await coord._async_update_data()
        await coord.async_brew()
        await coord.async_scan_wifi()
        clients = base._FakeBleClient.instances
        assert len(clients) == 1
        assert clients[0].persistent is True
        assert clients[0].send_tx_level is True
        assert clients[0].closed is False
        await coord.async_close()
        assert clients[0].closed is True

    base._with_fake_client(lambda: _run(run()))


# -- lifecycle ------------------------------------------------------------

def test_close_idempotent_flushes_counters_and_blocks_operations():
    coord = _coordinator({"persistent_connection": True})

    async def run():
        await coord.async_load_counters()
        coord.brew_total = 7
        await coord._async_update_data()
        client = base._FakeBleClient.instances[0]
        await coord.async_close()
        await coord.async_close()
        assert client.closed is True
        store = sys.modules["homeassistant.helpers.storage"].Store
        assert store.saved["brew_total"] == 7
        for make_coro in (coord._async_update_data, coord.async_brew,
                          coord.async_scan_wifi):
            try:
                await make_coro()
            except (UpdateFailed, ble.BleUnavailable):
                pass
            else:
                raise AssertionError("operation after close succeeded")
        try:
            coord.async_reset_descaling()
        except ble.BleUnavailable:
            pass
        else:
            raise AssertionError("reset after close succeeded")

    base._with_fake_client(lambda: _run(run()))


def test_close_cancels_inflight_poll():
    started = asyncio.Event()

    class SlowClient(base._FakeBleClient):
        async def async_status(self):
            started.set()
            await asyncio.sleep(60)

    coord = _coordinator({"persistent_connection": True})
    original = coordinator_mod.NespressoBleClient
    coordinator_mod.NespressoBleClient = SlowClient
    try:
        async def run():
            poll = asyncio.create_task(coord._async_update_data())
            await started.wait()
            await coord.async_close()
            assert poll.cancelled() or poll.done()
            assert SlowClient.instances[-1].closed is True

        _run(run())
    finally:
        coordinator_mod.NespressoBleClient = original


def _integration_module():
    if "homeassistant.config_entries" not in sys.modules:
        config_entries = types.ModuleType("homeassistant.config_entries")
        config_entries.ConfigEntry = object
        sys.modules["homeassistant.config_entries"] = config_entries
    mod = types.ModuleType("nespresso_local_integration")
    mod.__package__ = "nespresso_local"
    mod.__file__ = str(PKG / "__init__.py")
    code = compile((PKG / "__init__.py").read_text(),
                   str(PKG / "__init__.py"), "exec")
    exec(code, mod.__dict__)
    return mod


class _FakeEntry:
    entry_id = "test-entry"
    title = "Vertuo Next"
    data = {"address": ADDRESS, "family": "vertuo_next",
            "name": "Vertuo Next"}
    options = {}


class _FakeHass:
    def __init__(self, coordinator, unload_result=True):
        self.data = {"nespresso_local": {"test-entry": coordinator}}
        outer = self

        class _ConfigEntries:
            async def async_unload_platforms(self, entry, platforms):
                return unload_result

        self.config_entries = _ConfigEntries()
        assert outer is self


def test_unload_closes_coordinator_and_tolerates_missing():
    integration = _integration_module()
    coord = _coordinator({"persistent_connection": True})

    async def run():
        base._with_fake_client(lambda: None)
        async with coord._ble_session():
            pass
        hass = _FakeHass(coord)
        assert await integration.async_unload_entry(
            hass, _FakeEntry()) is True
        assert coord.closed is True
        assert hass.data["nespresso_local"] == {}
        # Missing coordinator / missing domain must not crash reload.
        hass.data = {}
        assert await integration.async_unload_entry(
            hass, _FakeEntry()) is True

    base._with_fake_client(lambda: _run(run()))


def test_failed_platform_unload_does_not_close_coordinator():
    integration = _integration_module()
    coord = _coordinator()
    hass = _FakeHass(coord, unload_result=False)

    async def run():
        assert await integration.async_unload_entry(
            hass, _FakeEntry()) is False
        assert coord.closed is False
        await coord.async_close()

    _run(run())


# -- force_brew_button semantics -------------------------------------------

def _entity_module():
    if "nespresso_local.entity" in sys.modules:
        return sys.modules["nespresso_local.entity"]
    if "homeassistant.config_entries" not in sys.modules:
        config_entries = types.ModuleType("homeassistant.config_entries")
        config_entries.ConfigEntry = object
        sys.modules["homeassistant.config_entries"] = config_entries
    helpers = sys.modules["homeassistant.helpers"]
    device_registry = types.ModuleType(
        "homeassistant.helpers.device_registry")
    device_registry.DeviceInfo = dict
    sys.modules["homeassistant.helpers.device_registry"] = device_registry
    helpers.device_registry = device_registry
    update = sys.modules["homeassistant.helpers.update_coordinator"]

    class _CoordinatorEntity:
        def __init__(self, coordinator):
            self.coordinator = coordinator

        def __class_getitem__(cls, item):
            return cls

        @property
        def available(self):
            return self.coordinator.last_update_success

    update.CoordinatorEntity = _CoordinatorEntity
    spec = importlib.util.spec_from_file_location(
        "nespresso_local.entity", PKG / "entity.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["nespresso_local.entity"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_force_brew_button_gates_unknown_and_no_brew_models():
    entity = _entity_module()
    entry = _FakeEntry()
    # Unknown Venus model: unverified, hidden by default (.17);
    # explicit force opt-in exposes the experimental control.
    assert entity.supports_brewing(entry, _coordinator()) is False
    forced_unknown = _coordinator({"force_brew_button": True})
    assert entity.supports_brewing(entry, forced_unknown) is True
    # Known Vertuo Next platform code: hidden unless forced.
    coord = _coordinator(name="Vertuo Next CV1")
    entry.data = {**entry.data, "name": "Vertuo Next CV1"}
    assert entity.supports_brewing(entry, coord) is False
    forced = _coordinator({"force_brew_button": True},
                          name="Vertuo Next CV1")
    assert entity.supports_brewing(entry, forced) is True
    # Expert always supports brewing.
    expert = _coordinator(name="Vertuo Expert CV1")
    entry.data = {**entry.data, "name": "Vertuo Expert CV1"}
    assert entity.supports_brewing(entry, expert) is True


def test_descaling_age_unknown_until_reset_records_baseline():
    storage = sys.modules["homeassistant.helpers.storage"]
    coord = _coordinator()
    storage.Store.stored = {}
    storage.Store.saved = None

    async def run():
        await coord.async_load_counters()
        # No seeding from setup/load time, nothing saved as history.
        assert coord.last_descaling is None
        assert coord.descaling_baseline_known is False
        assert coord.days_since_descaling is None
        assert coord.days_until_descaling is None
        assert coord.brews_since_descaling is None
        assert coord.brews_until_descaling is None
        assert storage.Store.saved is None
        # Explicit reset records the baseline; counters then compute.
        coord.async_reset_descaling()
        assert coord.descaling_baseline_known is True
        assert coord.days_since_descaling == 0
        assert coord.days_until_descaling == coord.descaling_days
        assert coord.brews_since_descaling == 0
        assert coord.brews_until_descaling == coord.descaling_capsules
        assert storage.Store.saved["last_descaling"] is not None
        await coord.async_close()

    _run(run())


def test_descaling_stored_baseline_is_kept_not_deleted():
    # Pre-.17 entries may hold a setup-seeded timestamp that cannot
    # be distinguished from a real one; it is kept, not silently
    # deleted, and reset_descaling re-baselines.
    import time as _time
    storage = sys.modules["homeassistant.helpers.storage"]
    coord = _coordinator()
    seeded = _time.time() - 10 * 86400
    storage.Store.stored = {
        "brew_total": 5, "brews_since_descaling": 5,
        "last_descaling": seeded,
    }
    storage.Store.saved = None

    async def run():
        await coord.async_load_counters()
        assert coord.last_descaling == seeded
        assert coord.days_since_descaling == 10
        assert coord.brews_since_descaling == 5
        await coord.async_close()

    _run(run())


# -- availability / status distinction --------------------------------------

class _StatusClient(base._FakeBleClient):
    mode = "ok"

    async def async_status(self):
        if self.mode == "unavailable":
            raise ble.BleUnavailable("not seen")
        status = ble.BleStatus(host=self.address, reachable=True,
                               transport_reachable=True)
        if self.mode == "ok":
            status.status_readable = True
            status.machine_state = "ready"
        elif self.mode == "auth":
            status.auth_required = True
            status.failure_reason = "auth_required"
        elif self.mode == "encryption":
            status.auth_required = True
            status.encryption_required = True
            status.failure_reason = "encryption_required"
        return status


def _with_status_client(mode, fn):
    _StatusClient.mode = mode
    original = coordinator_mod.NespressoBleClient
    coordinator_mod.NespressoBleClient = _StatusClient
    try:
        return fn()
    finally:
        coordinator_mod.NespressoBleClient = original


def test_success_is_readable_and_not_stale():
    coord = _coordinator()

    async def run():
        data = await coord._async_update_data()
        assert data.transport_reachable is True
        assert data.status_readable is True
        assert data.stale is False
        assert data.failure_reason is None
        assert coord.last_status_data is data
        await coord.async_close()

    _with_status_client("ok", lambda: _run(run()))


def test_auth_failure_is_update_failed_not_reachable_success():
    coord = _coordinator()

    async def run():
        try:
            await coord._async_update_data()
        except UpdateFailed:
            pass
        else:
            raise AssertionError("auth failure presented as success")
        last = coord.last_status_data
        assert last.transport_reachable is True
        assert last.status_readable is False
        assert last.auth_required is True
        assert last.encryption_required is False
        assert last.failure_reason == "auth_required"
        await coord.async_close()

    _with_status_client("auth", lambda: _run(run()))


def test_encryption_failure_distinct_from_auth():
    coord = _coordinator()

    async def run():
        try:
            await coord._async_update_data()
        except UpdateFailed:
            pass
        else:
            raise AssertionError("encryption failure as success")
        last = coord.last_status_data
        assert last.transport_reachable is True
        assert last.status_readable is False
        assert last.encryption_required is True
        assert last.failure_reason == "encryption_required"
        await coord.async_close()

    _with_status_client("encryption", lambda: _run(run()))


def test_unavailable_and_stale_after_success():
    coord = _coordinator()

    async def run():
        await coord._async_update_data()
        _StatusClient.mode = "unavailable"
        try:
            await coord._async_update_data()
        except UpdateFailed:
            pass
        else:
            raise AssertionError("unavailable presented as success")
        last = coord.last_status_data
        assert last.transport_reachable is False
        assert last.status_readable is False
        assert last.stale is True
        assert last.failure_reason == "unavailable"
        assert coord.last_successful_data.machine_state == "ready"
        await coord.async_close()

    _with_status_client("ok", lambda: _run(run()))


def test_diagnostics_distinguish_and_do_not_leak():
    if "homeassistant.config_entries" not in sys.modules:
        config_entries = types.ModuleType("homeassistant.config_entries")
        config_entries.ConfigEntry = object
        sys.modules["homeassistant.config_entries"] = config_entries
    spec = importlib.util.spec_from_file_location(
        "nespresso_local.diagnostics", PKG / "diagnostics.py")
    diagnostics = importlib.util.module_from_spec(spec)
    sys.modules["nespresso_local.diagnostics"] = diagnostics
    spec.loader.exec_module(diagnostics)
    coord = _coordinator({"persistent_connection": True,
                          "send_tx_level": False,
                          "force_brew_button": True})
    coord.last_update_success = False

    async def run():
        try:
            await coord._async_update_data()
        except UpdateFailed:
            pass
        hass = _FakeHass(coord)
        result = await diagnostics.async_get_config_entry_diagnostics(
            hass, _FakeEntry())
        assert result["transport_reachable"] is True
        assert result["status_readable"] is False
        assert result["encryption_required"] is True
        assert result["failure_reason"] == "encryption_required"
        assert result["options"] == {
            "persistent_connection": True, "send_tx_level": False,
            "force_brew_button": True}
        assert ADDRESS not in repr(result)
        assert "8a1b2c3d4e5f6071" not in repr(result)
        await coord.async_close()

    _with_status_client("encryption", lambda: _run(run()))
