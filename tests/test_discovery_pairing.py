"""Regression tests (.19/.21): narrow LAN discovery + setup screen.

No active subnet scan; no pairing acknowledgement checkbox; runtime
English translations ship so setup labels/instructions render.
Simulated HA objects only; not live verification.
"""
import asyncio
import importlib.util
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


# -- voluptuous stub (not installed in the test env) -------------------
class _Marker:
    def __init__(self, key, default=None):
        self.key = key
        self.default = default

    def __hash__(self):
        return hash(self.key)

    def __eq__(self, other):
        return isinstance(other, _Marker) and other.key == self.key


_vol = _stub(
    "voluptuous",
    Schema=lambda schema: schema,
    Required=lambda key, default=None: _Marker(key, default),
    Optional=lambda key, default=None: _Marker(key, default),
    All=lambda *a: a[-1] if a else None,
    Coerce=lambda t: t,
    Range=lambda **kw: None,
)

# -- Home Assistant stubs needed by config_flow ------------------------
class _ConfigFlow:
    def __init_subclass__(cls, domain=None, **kw):
        super().__init_subclass__(**kw)
        cls._domain = domain

    def __init__(self):
        self.context = {}

    async def async_set_unique_id(self, uid):
        self._unique_id = uid

    def _abort_if_unique_id_configured(self):
        pass

    def async_create_entry(self, title=None, data=None):
        return {"type": "create_entry", "title": title, "data": data}

    def async_show_form(self, step_id=None, data_schema=None,
                        description_placeholders=None, errors=None):
        return {"type": "form", "step_id": step_id,
                "data_schema": data_schema, "errors": errors or {}}

    def add_suggested_values_to_schema(self, schema, values):
        return schema


class _OptionsFlow:
    pass


_ha = _stub("homeassistant")
_ce = _stub("homeassistant.config_entries",
            ConfigFlow=_ConfigFlow, OptionsFlow=_OptionsFlow,
            ConfigEntry=object)
_const = _stub("homeassistant.const", CONF_HOST="host")
_helpers = _stub("homeassistant.helpers")
_selector = _stub("homeassistant.helpers.selector")


class _SelectSelector:
    def __init__(self, config=None):
        self.config = config


_selector.SelectSelector = getattr(_selector, "SelectSelector",
                                   _SelectSelector)
_selector.SelectSelectorConfig = getattr(
    _selector, "SelectSelectorConfig", lambda **kw: kw)
_selector.SelectSelectorMode = getattr(
    _selector, "SelectSelectorMode",
    types.SimpleNamespace(LIST="list"))
_selector.SelectOptionDict = getattr(
    _selector, "SelectOptionDict", lambda **kw: kw)
_ha.config_entries = _ce
_ha.const = _const
_ha.helpers = _helpers
_helpers.selector = _selector

_pkg = types.ModuleType("nespresso_local")
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("nespresso_local", _pkg)
for _name in ("client", "ble_client", "const", "config_flow"):
    if f"nespresso_local.{_name}" not in sys.modules:
        _spec = importlib.util.spec_from_file_location(
            f"nespresso_local.{_name}", PKG / f"{_name}.py")
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules[f"nespresso_local.{_name}"] = _mod
        _spec.loader.exec_module(_mod)

client = sys.modules["nespresso_local.client"]
config_flow = sys.modules["nespresso_local.config_flow"]
const = sys.modules["nespresso_local.const"]


# -- 1. narrow LAN discovery -------------------------------------------
def test_no_subnet_scan_machinery_remains():
    assert not hasattr(client, "local_subnets")
    assert not hasattr(client, "_probe_host")
    assert not hasattr(client, "DISCOVERY_PORTS")
    source = (PKG / "client.py").read_text()
    assert "/24" not in source
    assert "net.hosts()" not in source


def test_async_discover_only_mdns_ssdp_candidates():
    async def fake_mdns(wait=2.0):
        return [client.DiscoveredMachine(host="192.0.2.10",
                                         hostname="Nespresso (mDNS)")]

    async def fake_ssdp(wait=2.0):
        return [
            client.DiscoveredMachine(host="192.0.2.10",
                                     hostname="Nespresso (SSDP)"),
            client.DiscoveredMachine(host="192.0.2.11",
                                     hostname="Nespresso (SSDP)"),
        ]

    orig = (client._mdns_discover, client._ssdp_discover)
    client._mdns_discover, client._ssdp_discover = fake_mdns, fake_ssdp
    try:
        found = asyncio.run(client.async_discover())
    finally:
        client._mdns_discover, client._ssdp_discover = orig
    assert [d.host for d in found] == ["192.0.2.10", "192.0.2.11"]
    assert all(d.likely for d in found)


# -- 2. setup screen: no checkbox, translations ship ------------------
def _flow():
    flow = config_flow.NespressoLocalConfigFlow()
    flow._ble_address = "AA:BB:CC:DD:EE:FF"
    flow._ble_family = "vertuo_next"
    flow._ble_name = "Vertuo Next"
    return flow


def _confirm(user_input):
    return asyncio.run(_flow().async_step_bluetooth_confirm(user_input))


def test_blank_token_creates_entry_without_checkbox():
    result = _confirm({"auth_token": ""})
    assert result["type"] == "create_entry"
    assert len(result["data"]["auth_token"]) == 16
    result = _confirm({"auth_token": "  "})
    assert result["type"] == "create_entry"


def test_supplied_token_creates_entry():
    result = _confirm({"auth_token": "8a1b2c3d4e5f6071"})
    assert result["type"] == "create_entry"
    assert result["data"]["auth_token"] == "8a1b2c3d4e5f6071"


def test_invalid_token_still_rejected():
    result = _confirm({"auth_token": "not-a-token"})
    assert result["type"] == "form"
    assert result["errors"]["auth_token"] == "invalid_auth_token"


def _keys(obj, prefix=""):
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(prefix + k)
            out |= _keys(v, prefix + k + ".")
    return out


def test_translations_en_mirrors_strings_and_no_checkbox():
    strings = json.loads((PKG / "strings.json").read_text())
    en_path = PKG / "translations" / "en.json"
    assert en_path.is_file(), "translations/en.json must ship"
    en = json.loads(en_path.read_text())
    assert _keys(strings) <= _keys(en)
    assert en == strings
    bc = en["config"]["step"]["bluetooth_confirm"]
    assert "never been paired" in bc["description"]
    assert "pairing key" in bc["description"]
    assert "factory reset" in bc["description"]
    assert bc["data"]["auth_token"]
    for text in (json.dumps(strings), json.dumps(en)):
        assert "pairing_ack" not in text
        assert "Nespresso Smart Local" not in text
    assert not hasattr(const, "CONF_PAIRING_ACK")
