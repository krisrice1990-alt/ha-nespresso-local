"""Regression tests (.24): machine setup must not await BLE refresh.

A stalled Bluetooth transaction must not hold up Home Assistant
startup or machine-confirm Submit: platforms/entities set up
unavailable, the first refresh runs as an owned background task,
and unload cancels it. Simulated HA objects only; this does not
prove live UI timing or the Discovered-card chain.
"""
import asyncio
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"


def _stub(name, **attrs):
    mod = sys.modules.get(name)
    if mod is None:
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
    for key, value in attrs.items():
        if not hasattr(mod, key):
            setattr(mod, key, value)
    return mod


_stub("homeassistant")
_stub("homeassistant.config_entries", ConfigEntry=object)
_stub("homeassistant.core", HomeAssistant=object)
_pkg = types.ModuleType("nespresso_local")
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", _pkg)
# Real ble_client/const (no HA imports at module level beyond stubs
# already provided by sibling test modules when run together).
import importlib.util  # noqa: E402

for _name in ("ble_client", "const"):
    if f"nespresso_local.{_name}" not in sys.modules:
        _spec = importlib.util.spec_from_file_location(
            f"nespresso_local.{_name}", PKG / f"{_name}.py")
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules[f"nespresso_local.{_name}"] = _mod
        _spec.loader.exec_module(_mod)


class _FakeCoordinator:
    """Refresh behaviour controlled per test via class attributes."""

    mode = "stall"
    release = None
    instances = []

    def __init__(self, hass, data, options=None, entry_id=""):
        self.hass = hass
        self.data = None
        self.entry_data = data
        self.options = options
        self.entry_id = entry_id
        self.last_update_success = True  # HA default; setup must clear
        self.closed = False
        self.refresh_started = False
        _FakeCoordinator.instances.append(self)

    async def async_load_counters(self):
        return None

    async def async_refresh(self):
        self.refresh_started = True
        if _FakeCoordinator.mode == "stall":
            await _FakeCoordinator.release.wait()
        self.data = types.SimpleNamespace(machine_state="ready")
        self.last_update_success = True

    async def async_close(self):
        self.closed = True


def _integration_module():
    coord = types.ModuleType("nespresso_local.coordinator")
    coord.NespressoCoordinator = _FakeCoordinator
    previous = sys.modules.get("nespresso_local.coordinator")
    sys.modules["nespresso_local.coordinator"] = coord
    try:
        mod = types.ModuleType("nespresso_local_integration24")
        mod.__package__ = "nespresso_local"
        mod.__file__ = str(PKG / "__init__.py")
        exec(compile((PKG / "__init__.py").read_text(),
                     str(PKG / "__init__.py"), "exec"), mod.__dict__)
    finally:
        if previous is not None:
            sys.modules["nespresso_local.coordinator"] = previous
        else:
            sys.modules.pop("nespresso_local.coordinator", None)
    return mod


class _Entry:
    def __init__(self, entry_id="machine-entry", background=True):
        self.entry_id = entry_id
        self.title = "Vertuo Next"
        self.data = {
            "address": "AA:BB:CC:DD:EE:01",
            "family": "vertuo_next",
            "name": "Vertuo Next",
            "auth_token": "8a1b2c3d4e5f6071",
        }
        self.options = {}
        self.on_unload = []
        if not background:
            self.async_create_background_task = None

    def add_update_listener(self, listener):
        return lambda: None

    def async_on_unload(self, callback):
        self.on_unload.append(callback)

    def async_create_background_task(self, hass, coro, name):
        return asyncio.create_task(coro, name=name)


class _Hass:
    def __init__(self):
        self.data = {}
        self.forwarded = []
        self.unloaded = []
        self.services = types.SimpleNamespace(
            has_service=lambda domain, service: True)
        outer = self

        class _CE:
            async def async_forward_entry_setups(self, entry, platforms):
                outer.forwarded.append((entry.entry_id, list(platforms)))

            async def async_unload_platforms(self, entry, platforms):
                outer.unloaded.append((entry.entry_id, list(platforms)))
                return True

            def async_update_entry(self, entry, data=None):
                entry.data = data

        self.config_entries = _CE()

    def async_create_task(self, coro, name=None):
        return asyncio.create_task(coro, name=name)


def _reset(mode):
    _FakeCoordinator.mode = mode
    _FakeCoordinator.instances = []
    _FakeCoordinator.release = asyncio.Event()


def test_setup_returns_promptly_while_refresh_stalled():
    async def run():
        _reset("stall")
        integration = _integration_module()
        hass, entry = _Hass(), _Entry()
        # Stalled BLE forever: setup must still return promptly.
        assert await asyncio.wait_for(
            integration.async_setup_entry(hass, entry), timeout=1) is True
        assert hass.forwarded == [(entry.entry_id, integration.PLATFORMS)]
        coordinator = _FakeCoordinator.instances[0]
        # Truthful unavailable until first data arrives.
        assert coordinator.last_update_success is False
        assert coordinator.data is None
        task = integration._INITIAL_REFRESH_TASKS[entry.entry_id]
        await asyncio.sleep(0)
        assert coordinator.refresh_started and not task.done()
        # Later success updates the coordinator (entities/capability
        # listeners are notified by HA's async_refresh in real HA).
        _FakeCoordinator.release.set()
        await asyncio.wait_for(task, timeout=1)
        assert coordinator.data.machine_state == "ready"
        assert coordinator.last_update_success is True
        assert entry.entry_id not in integration._INITIAL_REFRESH_TASKS
        assert await integration.async_unload_entry(hass, entry) is True
        assert coordinator.closed

    asyncio.run(run())


def test_unload_cancels_stalled_initial_refresh():
    async def run():
        _reset("stall")
        integration = _integration_module()
        hass, entry = _Hass(), _Entry()
        assert await asyncio.wait_for(
            integration.async_setup_entry(hass, entry), timeout=1) is True
        task = integration._INITIAL_REFRESH_TASKS[entry.entry_id]
        await asyncio.sleep(0)
        assert not task.done()
        assert await asyncio.wait_for(
            integration.async_unload_entry(hass, entry), timeout=1) is True
        assert task.done() and task.cancelled()
        assert integration._INITIAL_REFRESH_TASKS == {}
        assert _FakeCoordinator.instances[0].closed
        assert hass.data["nespresso_local"] == {}

    asyncio.run(run())


def test_background_task_fallback_without_entry_helper():
    async def run():
        _reset("succeed")
        integration = _integration_module()
        hass = _Hass()
        entry = _Entry()
        # Simulate older HA: entry has no async_create_background_task,
        # so hass.async_create_task must be used instead.
        plain = types.SimpleNamespace(
            entry_id=entry.entry_id, title=entry.title,
            data=entry.data, options={},
            add_update_listener=lambda listener: (lambda: None),
            async_on_unload=lambda callback: None)
        assert await asyncio.wait_for(
            integration.async_setup_entry(hass, plain), timeout=1) is True
        task = integration._INITIAL_REFRESH_TASKS[plain.entry_id]
        await asyncio.wait_for(task, timeout=1)
        assert _FakeCoordinator.instances[0].data.machine_state == "ready"
        assert await integration.async_unload_entry(hass, plain) is True

    asyncio.run(run())


def test_manifest_bluetooth_matchers_match_reference():
    manifest = json.loads((PKG / "manifest.json").read_text())
    uuids = {m["service_uuid"] for m in manifest["bluetooth"]}
    assert uuids == {
        "65241910-0253-11e7-93ae-92361f002671",  # Barista
        "06aa1910-f22a-11e3-9daa-0002a5d5c51b",  # Venus
        "96600100-526e-4676-a11a-af1eb848165b",  # VMini
    }
    assert "bluetooth" in manifest["dependencies"]
    source = (PKG / "config_flow.py").read_text()
    # Discovered-card path: title placeholders for the card,
    # unique-id dedupe, already-configured abort.
    assert 'self.context["title_placeholders"]' in source
    assert "async_set_unique_id" in source
    assert "_abort_if_unique_id_configured" in source
