"""Synthetic tests: extra parsing, descaling math, transitions."""
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "nespresso_local"
pkg = types.ModuleType("nespresso_local")
pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", pkg)
for name in ("client", "ble_client", "models"):
    if f"nespresso_local.{name}" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            f"nespresso_local.{name}", PKG / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"nespresso_local.{name}"] = mod
        spec.loader.exec_module(mod)
ble = sys.modules["nespresso_local.ble_client"]
models = sys.modules["nespresso_local.models"]


def test_vertuo_milk_led_frother_bits():
    # b0: LED bit3; b1: state ready(2)+frother bit4; b2 milk nibble 2
    out = ble.parse_vertuo_status(bytes([0x08, 0x12, 0x02]))
    assert out["machine_state"] == "ready"
    assert out["led_signaling"] is True
    assert out["milk_unit_state"] == "frothing"
    assert out["milk_frother_running"] is True


def test_barista_induction_bit():
    out = ble.parse_barista_status(bytes([0x20, 0x04]))
    assert out["induction_heating"] is True


def test_info_extra_versions():
    data = bytes([0, 212, 0, 105, 0, 173, 0, 210, 122, 172])  # hw21.2 bl1.5 fw17.3
    v = ble.parse_machine_info("vertuo_next", data)
    assert v["bootloader_version"] == "1.5"
    assert v["recipe_db_version"] == "2.10"
    assert v["connectivity_fw_version"] == "3.14.4"
    b = ble.parse_machine_info("barista", data)
    assert b["bluetooth_version"] == "2.10"


def test_profile_recipe_fota_error_slot():
    assert ble.parse_profile_version(bytes([0, 105])) == "1.5"
    assert ble.parse_recipe_count(bytes([12, 3, 0, 64, 8, 4, 16, 8])) == 12
    assert ble.parse_fota_status(bytes([2, 0, 55])) == {
        "fota_status": "downloading", "fota_progress": 55}
    assert ble.parse_error_info(bytes([1, 7, 0])) == {"error_list_code": 7}
    assert ble.parse_error_info(bytes([0, 7, 0])) == {"error_code": 7}


def test_vmini_shadow_extras():
    out = ble.parse_vmini_shadow(
        "machineStatus,s;errorCode,s;descalingAlert,s",
        "ready,No error,1")
    assert out["descaling_needed"] is True
    assert out["error_code_text"] is None
    assert "machineStatus" in out["shadow_data"]


def test_descaling_math():
    assert models.brews_until_descaling(300, 250) == 50
    assert models.brews_until_descaling(300, 400) == 0
    assert models.brews_until_descaling(300, None) is None
    assert models.days_until_descaling(90, 10) == 80
    assert models.days_until_descaling(90, None) is None


def _data(state, **kw):
    return models.NespressoMachineData(host="x", machine_state=state, **kw)


def test_counts_as_brew():
    assert models.counts_as_brew("ready", "brewing")
    assert models.counts_as_brew("ready", "brew/running")
    assert not models.counts_as_brew("ready", "capsule_reading")
    assert not models.counts_as_brew("brewing", "brewing")
    assert not models.counts_as_brew("brew/running", "brew/top up")
    assert not models.counts_as_brew(None, "brewing")


def test_machine_triggers():
    assert models.machine_triggers(_data("ready"), _data("brewing")) == [
        "brewing_started"]
    assert models.machine_triggers(_data("brewing"), _data("ready")) == [
        "brewing_finished", "ready"]
    assert models.machine_triggers(_data("ready"), _data("error")) == [
        "error_occurred"]
    assert models.machine_triggers(
        _data("ready"), _data("ready", water_tank_empty=True)) == [
        "water_tank_empty"]
    assert models.machine_triggers(None, _data("ready")) == []
