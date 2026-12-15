"""Regression tests (.20): capability entities + device metadata.

Capsule-counter / milk entities must appear when a later refresh
first establishes support (failed first refresh at setup), exactly
once, and device model/name must reflect the known family/platform
and discovered machine name. Simulated HA objects only; not live
machine verification.
"""
import asyncio
import enum
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"

# Reuse HA stubs + coordinator/ble/const/models from action tests.
_spec = importlib.util.spec_from_file_location(
    "test_action_clients_base2", Path(__file__).with_name(
        "test_action_clients.py"))
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)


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


class _Entity:
    pass


import dataclasses


@dataclasses.dataclass(frozen=True, kw_only=True)
class _Description:
    key: str = ""
    translation_key: str | None = None
    name: str | None = None
    icon: str | None = None
    entity_category: object = None
    device_class: object = None
    state_class: object = None
    native_unit_of_measurement: str | None = None
    entity_registry_enabled_default: bool = True


def _enum(name, *members):
    return enum.Enum(name, {m: m.lower() for m in members})


_stub("homeassistant.config_entries", ConfigEntry=object)
_stub("homeassistant.const",
      EntityCategory=_enum("EntityCategory", "DIAGNOSTIC", "CONFIG"))
_stub("homeassistant.exceptions", HomeAssistantError=Exception)
_core = sys.modules["homeassistant.core"]
_core.callback = getattr(_core, "callback", lambda fn: fn)
_core.CALLBACK_TYPE = getattr(_core, "CALLBACK_TYPE", object)
_helpers = sys.modules["homeassistant.helpers"]
_stub("homeassistant.helpers.device_registry", DeviceInfo=dict)
_stub("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
_stub("homeassistant.helpers.event",
      async_track_time_interval=lambda *a, **kw: (lambda: None))
_update = sys.modules["homeassistant.helpers.update_coordinator"]


class _CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    def __class_getitem__(cls, item):
        return cls

    @property
    def available(self):
        return self.coordinator.last_update_success


if not hasattr(_update, "CoordinatorEntity"):
    _update.CoordinatorEntity = _CoordinatorEntity
_components = sys.modules["homeassistant.components"]
_stub("homeassistant.components.sensor",
      SensorDeviceClass=_enum("SensorDeviceClass", "DURATION"),
      SensorEntity=_Entity, SensorEntityDescription=_Description,
      SensorStateClass=_enum("SensorStateClass", "TOTAL_INCREASING"))
_stub("homeassistant.components.binary_sensor",
      BinarySensorDeviceClass=_enum(
          "BinarySensorDeviceClass", "PROBLEM", "RUNNING",
          "CONNECTIVITY", "OPENING"),
      BinarySensorEntity=_Entity,
      BinarySensorEntityDescription=_Description)
_stub("homeassistant.components.number",
      NumberEntity=_Entity,
      NumberMode=_enum("NumberMode", "SLIDER", "BOX"))

for _name in ("entity", "timer_sensor", "sensor", "binary_sensor",
              "number"):
    if f"nespresso_local.{_name}" not in sys.modules:
        _s = importlib.util.spec_from_file_location(
            f"nespresso_local.{_name}", PKG / f"{_name}.py")
        _m = importlib.util.module_from_spec(_s)
        sys.modules[f"nespresso_local.{_name}"] = _m
        _s.loader.exec_module(_m)

entity_mod = sys.modules["nespresso_local.entity"]
sensor_mod = sys.modules["nespresso_local.sensor"]
binary_mod = sys.modules["nespresso_local.binary_sensor"]
number_mod = sys.modules["nespresso_local.number"]


class _Data:
    def __init__(self, caps_counter=None, milk_unit_state=None):
        self.caps_counter = caps_counter
        self.milk_unit_state = milk_unit_state
        self.serial_number = None
        self.iot_market_name = None


class _Coordinator:
    def __init__(self, family="vertuo_next", name="Vertuo Next",
                 data=None):
        self.address = "AA:BB:CC:DD:EE:FF"
        self.host = self.address
        self.family = family
        self.machine_name = name
        self.data = data
        self.last_successful_data = data
        self.last_status_data = data
        self.last_update_success = data is not None
        self.listeners = []

    def async_add_listener(self, callback):
        self.listeners.append(callback)

        def _unsub():
            if callback in self.listeners:
                self.listeners.remove(callback)
        return _unsub

    def notify(self, data):
        self.data = data
        self.last_successful_data = data
        self.last_status_data = data
        self.last_update_success = True
        for callback in list(self.listeners):
            callback()


class _Entry:
    def __init__(self, name="Vertuo Next", title=None):
        self.entry_id = "test-entry"
        self.title = title if title is not None else name
        self.data = {"address": "AA:BB:CC:DD:EE:FF",
                     "family": "vertuo_next", "name": name}
        self.unload_callbacks = []

    def async_on_unload(self, callback):
        self.unload_callbacks.append(callback)
        return callback

    def unload(self):
        for callback in self.unload_callbacks:
            callback()


def _setup(module, coordinator, entry):
    hass = types.SimpleNamespace(
        data={"nespresso_local": {entry.entry_id: coordinator}})
    added = []
    asyncio.run(module.async_setup_entry(
        hass, entry, lambda entities: added.extend(entities)))
    return added


def _keys(entities):
    return [getattr(e, "_attr_unique_id", "") for e in entities]


# -- 1. capability entities after recovery ------------------------------
def test_capsule_counter_added_once_after_recovery():
    coord = _Coordinator(data=None)  # failed first refresh
    entry = _Entry()
    added = _setup(number_mod, coord, entry)
    assert not any("caps_counter" in k for k in _keys(added))
    assert len(coord.listeners) == 1
    coord.notify(_Data(caps_counter=42))
    coord.notify(_Data(caps_counter=43))  # no duplicate
    caps = [e for e in added if "caps_counter" in e._attr_unique_id]
    assert len(caps) == 1
    assert caps[0].native_value == 42.0 or caps[0].native_value == 43.0
    # Listener cleanup on unload.
    entry.unload()
    assert coord.listeners == []


def test_capsule_counter_absent_when_unsupported():
    coord = _Coordinator(data=_Data(caps_counter=None))
    entry = _Entry()
    added = _setup(number_mod, coord, entry)
    coord.notify(_Data(caps_counter=None))
    assert not any("caps_counter" in k for k in _keys(added))


def test_milk_entities_added_once_after_recovery():
    coord = _Coordinator(data=None)
    entry = _Entry(name="Vertuo Next")  # name gives no milk hint
    sensors = _setup(sensor_mod, coord, entry)
    binaries = _setup(binary_mod, coord, entry)
    assert not any("milk" in k for k in _keys(sensors + binaries))
    assert len(coord.listeners) == 2
    coord.notify(_Data(milk_unit_state="ready"))
    coord.notify(_Data(milk_unit_state="frothing"))
    assert [k for k in _keys(sensors) if "milk" in k] == [
        "test-entry_milk_unit_state"]
    assert [k for k in _keys(binaries) if "milk" in k] == [
        "test-entry_milk_frother_running"]
    entry.unload()
    assert coord.listeners == []


def test_milk_entities_absent_when_unsupported():
    coord = _Coordinator(data=_Data(milk_unit_state="offline"))
    entry = _Entry()
    sensors = _setup(sensor_mod, coord, entry)
    binaries = _setup(binary_mod, coord, entry)
    coord.notify(_Data(milk_unit_state="offline"))
    assert not any("milk" in k for k in _keys(sensors + binaries))


# -- 2. device metadata --------------------------------------------------
def _device_info(family, name, title=None):
    coord = _Coordinator(family=family, name=name)
    entry = _Entry(name=name, title=title)
    entry.data["family"] = family
    ent = entity_mod.NespressoEntity(coord, entry)
    return ent._attr_device_info


def test_device_model_from_family_and_platform():
    assert _device_info("barista", "Barista")["model"] == "Barista"
    assert _device_info("vmini", "Vertuo Up")["model"] == "VMini"
    assert _device_info(
        "vertuo_next", "Vertuo Expert")["model"] == "Vertuo Expert"
    assert _device_info(
        "vertuo_next", "Vertuo Next CV1")["model"] == "Vertuo Next"
    assert _device_info(
        "vertuo_next", "Vertuo Creatista CV5")["model"] == \
        "Vertuo Creatista"
    # Unknown Venus: family only, no invented commercial model.
    assert _device_info("vertuo_next", "Nespresso")["model"] == "Vertuo"
    assert _device_info(None, "")["model"] == "Coffee maker"


def test_device_name_prefers_discovered_and_ids_preserved():
    info = _device_info("barista", "Kitchen Barista")
    assert info["name"] == "Kitchen Barista"
    assert info["identifiers"] == {
        ("nespresso_local", "AA:BB:CC:DD:EE:FF")}
    assert info["manufacturer"] == "Nespresso"
    # No discovered name anywhere: integration name fallback.
    coord = _Coordinator(family="barista", name="")
    entry = _Entry(name="", title="")
    assert entity_mod.device_name(entry, coord) == "Nespresso Local"
