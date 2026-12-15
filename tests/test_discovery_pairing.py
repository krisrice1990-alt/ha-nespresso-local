"""Regression tests (.19/.21/.23): narrow LAN discovery + setup.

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
    In=lambda options: options,
)

# -- Home Assistant stubs needed by config_flow ------------------------
class _ConfigFlow:
    def __init_subclass__(cls, domain=None, **kw):
        super().__init_subclass__(**kw)
        cls._domain = domain

    def __init__(self):
        self.context = {}
        self._configured_ids = set()

    async def async_set_unique_id(self, uid):
        self._unique_id = uid

    def _async_current_ids(self):
        return set(self._configured_ids)

    def _abort_if_unique_id_configured(self):
        if getattr(self, "_unique_id", None) in self._configured_ids:
            raise _AbortFlow("already_configured")

    def async_abort(self, reason=None):
        return {"type": "abort", "reason": reason}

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


class _AbortFlow(Exception):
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
    assert bc == {
        "title": "Confirm Nespresso Machine",
        "description": (
            "Found {name}. Leave this empty on a machine that has "
            "never been paired and the integration generates its own "
            "token. If the Nespresso app already paired this machine, "
            "paste the 32 character pairing key from your Nespresso "
            "account so both keep working, or the 16 character auth "
            "token from a Bluetooth capture."),
        "data": {"auth_token": "Auth token or pairing key (optional)"},
    }
    assert "bluetooth_only" not in en["config"]["abort"]
    nf = en["config"]["step"]["not_found"]
    assert nf["title"] == "No Nespresso machine found"
    assert "press Submit to search again" in nf["description"]
    assert en["config"]["step"]["pick"]["data"] == {"address": "Machine"}
    for text in (json.dumps(strings), json.dumps(en)):
        assert "pairing_ack" not in text
        assert "Nespresso Smart Local" not in text
    assert not hasattr(const, "CONF_PAIRING_ACK")


# -- 3. Nespresso Smart login: bluetooth discovery only (.25) ------
import types as _types

VENUS_UUID = "06aa1910-f22a-11e3-9daa-0002a5d5c51b"


def _info(address, name="Vertuo Next", uuids=(VENUS_UUID,)):
    return _types.SimpleNamespace(
        address=address, name=name, service_uuids=list(uuids))


def _workflow_flow(configured=()):
    flow = config_flow.NespressoLocalConfigFlow()
    flow.context = {}
    flow._configured_ids = set(configured)
    return flow


def _bt_stub(infos):
    comp = _stub("homeassistant.components")
    bt = types.ModuleType("homeassistant.components.bluetooth")
    bt.async_discovered_service_info = (
        lambda hass, connectable=True: list(infos))
    sys.modules["homeassistant.components.bluetooth"] = bt
    comp.bluetooth = bt
    return bt


def _search_flow(infos, configured=()):
    _bt_stub(infos)
    flow = _workflow_flow(configured)
    flow.hass = object()
    flow._search_timeout = 0.05
    flow._search_poll = 0.01
    return flow


def test_user_step_searches_finds_machine_then_login_creates():
    flow = _search_flow([
        _info("AA:BB:CC:DD:EE:09", name="TV", uuids=()),
        _info("AA:BB:CC:DD:EE:01"),
    ])
    result = asyncio.run(flow.async_step_user())
    assert result["step_id"] == "bluetooth_confirm"
    assert flow._ble_address == "AA:BB:CC:DD:EE:01"
    created = asyncio.run(flow.async_step_bluetooth_confirm(
        {"auth_token": ""}))
    assert created["type"] == "create_entry"
    assert created["data"]["address"] == "AA:BB:CC:DD:EE:01"
    assert len(created["data"]["auth_token"]) == 16
    source = (PKG / "config_flow.py").read_text()
    assert "INSTANCE_UNIQUE_ID" not in source
    assert "{CONF_INSTANCE: True}" not in source
    assert "bluetooth_only" not in source


def test_user_step_not_found_readable_retry():
    flow = _search_flow([_info("AA:BB:CC:DD:EE:09", uuids=())])
    result = asyncio.run(flow.async_step_user())
    assert result == {"type": "form", "step_id": "not_found",
                      "data_schema": {}, "errors": {}}
    # Retry after machine wakes: same flow finds it.
    _bt_stub([_info("AA:BB:CC:DD:EE:02")])
    result = asyncio.run(flow.async_step_not_found({}))
    assert result["step_id"] == "bluetooth_confirm"


def test_user_step_ignores_already_configured_and_picks_multiple():
    flow = _search_flow(
        [_info("AA:BB:CC:DD:EE:01")],
        configured={"AA:BB:CC:DD:EE:01"})
    assert asyncio.run(flow.async_step_user())["step_id"] == "not_found"
    flow = _search_flow([
        _info("AA:BB:CC:DD:EE:01"),
        _info("AA:BB:CC:DD:EE:02", name="Vertuo Pop"),
    ])
    assert asyncio.run(flow.async_step_user())["step_id"] == "pick"
    result = asyncio.run(flow.async_step_pick(
        {"address": "AA:BB:CC:DD:EE:02"}))
    assert result["step_id"] == "bluetooth_confirm"
    assert flow._ble_name == "Vertuo Pop"


def _integration_module():
    _stub("homeassistant.core", HomeAssistant=object)
    if "nespresso_local.coordinator" not in sys.modules:
        coord = types.ModuleType("nespresso_local.coordinator")
        coord.NespressoCoordinator = object
        sys.modules["nespresso_local.coordinator"] = coord
    mod = types.ModuleType("nespresso_local_integration23")
    mod.__package__ = "nespresso_local"
    mod.__file__ = str(PKG / "__init__.py")
    exec(compile((PKG / "__init__.py").read_text(),
                 str(PKG / "__init__.py"), "exec"), mod.__dict__)
    return mod


def test_instance_entry_setup_unload_no_entities():
    integration = _integration_module()
    entry = _types.SimpleNamespace(
        entry_id="instance-entry", title="Nespresso Local",
        data={"instance": True}, options={})
    forwarded = []

    class _CE:
        async def async_forward_entry_setups(self, e, platforms):
            forwarded.append(platforms)

        async def async_unload_platforms(self, e, platforms):
            forwarded.append(("unload", platforms))
            return True

    hass = _types.SimpleNamespace(data={}, config_entries=_CE())
    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True
    assert asyncio.run(integration.async_unload_entry(hass, entry)) is True
    # Reload = setup again after unload; still clean, nothing forwarded.
    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True
    assert forwarded == []
    assert hass.data == {}


def test_instance_options_and_reconfigure_graceful():
    options = config_flow.NespressoOptionsFlow()
    options.config_entry = _types.SimpleNamespace(
        data={"instance": True}, options={})
    # OptionsFlow stub has no async_create_entry; add HA-like behaviour.
    options.async_create_entry = lambda data=None: {
        "type": "create_entry", "data": data}
    assert asyncio.run(options.async_step_init()) == {
        "type": "create_entry", "data": {}}
    flow = _workflow_flow()
    flow._get_reconfigure_entry = lambda: _types.SimpleNamespace(
        data={"instance": True}, title="Nespresso Local")
    assert asyncio.run(flow.async_step_reconfigure()) == {
        "type": "abort", "reason": "instance_no_token"}


def test_bluetooth_discovered_card_path_and_duplicate_abort():
    flow = _workflow_flow()
    result = asyncio.run(flow.async_step_bluetooth(
        _info("AA:BB:CC:DD:EE:01")))
    assert result["step_id"] == "bluetooth_confirm"
    dup = _workflow_flow(configured={"AA:BB:CC:DD:EE:01"})
    try:
        asyncio.run(dup.async_step_bluetooth(_info("AA:BB:CC:DD:EE:01")))
        raise AssertionError("duplicate must abort")
    except _AbortFlow:
        pass
    unrelated = _workflow_flow()
    result = asyncio.run(unrelated.async_step_bluetooth(
        _info("AA:BB:CC:DD:EE:09", name="Nespresso", uuids=())))
    assert result == {"type": "abort", "reason": "not_supported"}
