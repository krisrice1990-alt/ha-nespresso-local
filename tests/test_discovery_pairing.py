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
                "data_schema": data_schema, "errors": errors or {},
                "description_placeholders": description_placeholders}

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
    en_ca = json.loads(
        (PKG / "translations" / "en-CA.json").read_text())
    assert en_ca == en == strings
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
    user = en["config"]["step"]["user"]
    assert user["title"] == "Set up Nespresso Local"
    assert "Press Submit to finish" in user["description"]
    assert "Discovered" in user["description"]
    assert "pick" not in en["config"]["step"]
    assert "not_found" not in en["config"]["step"]
    for text in (json.dumps(strings), json.dumps(en)):
        assert "pairing_ack" not in text
        assert "Nespresso Smart Local" not in text
    assert not hasattr(const, "CONF_PAIRING_ACK")


# -- 3. Uncle workflow: instance -> Submit -> Discovered -> login --
import time as _time
import types as _types

VENUS_UUID = "06aa1910-f22a-11e3-9daa-0002a5d5c51b"


def _info(address, name="Vertuo Next", uuids=(VENUS_UUID,)):
    return _types.SimpleNamespace(
        address=address, name=name, service_uuids=list(uuids),
        connectable=True)


def _workflow_flow(configured=()):
    flow = config_flow.NespressoLocalConfigFlow()
    flow.context = {}
    flow._configured_ids = set(configured)
    return flow


def test_user_form_then_submit_instant_creates_instance_no_search():
    flow = _workflow_flow()
    form = asyncio.run(flow.async_step_user())
    assert form["type"] == "form" and form["step_id"] == "user"
    assert form["description_placeholders"] == {}
    assert form["errors"] == {}
    start = _time.monotonic()
    result = asyncio.run(flow.async_step_user({}))
    elapsed = _time.monotonic() - start
    assert elapsed < 1.0, f"Submit took {elapsed:.3f}s"
    assert result == {"type": "create_entry", "title": "Nespresso Local",
                      "data": {"instance": True}}
    assert flow._unique_id == "nespresso_local_instance"
    source = (PKG / "config_flow.py").read_text()
    # No in-dialog search/picker/abort-only path remains.
    for banned in ("async_discovered_service_info", "_search",
                   "async_step_pick", "async_step_not_found",
                   "bluetooth_only", "async_step_dhcp",
                   "async_step_zeroconf"):
        assert banned not in source, banned
    manifest = json.loads((PKG / "manifest.json").read_text())
    assert manifest["version"] == "0.1.0"
    assert manifest["dependencies"] == ["bluetooth"]
    assert [m["service_uuid"] for m in manifest["bluetooth"]] == [
        "65241910-0253-11e7-93ae-92361f002671",
        "06aa1910-f22a-11e3-9daa-0002a5d5c51b",
        "96600100-526e-4676-a11a-af1eb848165b",
    ]
    assert "dhcp" not in manifest and "zeroconf" not in manifest


def test_second_instance_submit_aborts_already_configured():
    flow = _workflow_flow(configured={"nespresso_local_instance"})
    try:
        asyncio.run(flow.async_step_user({}))
        raise AssertionError("second instance must abort")
    except _AbortFlow:
        pass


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


def _bt_discovery_stub(cached):
    comp = _stub("homeassistant.components")
    bt = types.ModuleType("homeassistant.components.bluetooth")
    bt.registered = []
    bt.unregistered = []

    class _Matcher:
        def __init__(self, service_uuid=None, connectable=None, **kw):
            self.service_uuid = service_uuid
            self.connectable = connectable

    def _register(hass, callback, matcher, mode):
        bt.registered.append((callback, matcher, mode))
        def _unsub():
            bt.unregistered.append(matcher.service_uuid)
        return _unsub

    bt.BluetoothCallbackMatcher = _Matcher
    bt.BluetoothScanningMode = _types.SimpleNamespace(
        ACTIVE="active", PASSIVE="passive")
    bt.async_register_callback = _register
    bt.async_discovered_service_info = (
        lambda hass, connectable=True: list(cached))
    sys.modules["homeassistant.components.bluetooth"] = bt
    comp.bluetooth = bt
    return bt


def _instance_hass(cached=(), configured=()):
    dispatched = []

    class _Flow:
        async def async_init(self, domain, context=None, data=None):
            dispatched.append((domain, context, data))
            return {"type": "form", "step_id": "bluetooth_confirm"}

        def async_progress_by_handler(self, domain):
            return []

    class _CE:
        flow = _Flow()

        def async_entries(self, domain):
            return [_types.SimpleNamespace(unique_id=uid, data={})
                    for uid in configured]

        async def async_forward_entry_setups(self, e, platforms):
            raise AssertionError("instance must not forward platforms")

        async def async_unload_platforms(self, e, platforms):
            raise AssertionError("instance must not unload platforms")

    hass = _types.SimpleNamespace(data={}, config_entries=_CE())
    hass.async_create_task = (
        lambda coro, name=None: asyncio.ensure_future(coro))
    return hass, dispatched


def _instance_entry():
    entry = _types.SimpleNamespace(
        entry_id="instance-entry", title="Nespresso Local",
        data={"instance": True}, options={})
    entry.unload_callbacks = []
    entry.async_on_unload = entry.unload_callbacks.append
    return entry


def test_instance_setup_registers_discovery_and_replays_cached():
    integration = _integration_module()
    bt = _bt_discovery_stub([
        _info("AA:BB:CC:DD:EE:09", name="TV", uuids=()),
        _info("AA:BB:CC:DD:EE:01"),
        _info("AA:BB:CC:DD:EE:02", name="Vertuo Pop"),
    ])
    hass, dispatched = _instance_hass(
        configured={"AA:BB:CC:DD:EE:02"})

    async def run():
        entry = _instance_entry()
        start = _time.monotonic()
        assert await integration.async_setup_entry(hass, entry) is True
        assert _time.monotonic() - start < 1.0
        # Background replay: wait for the dispatch instead of a
        # fixed sleep, which raced on CI (dispatched still empty
        # after 0.05s there).
        for _ in range(200):
            if dispatched:
                break
            await asyncio.sleep(0.01)
        return entry

    entry = asyncio.run(run())
    # One callback per Nespresso service UUID, active scanning.
    assert [m.service_uuid for _, m, _ in bt.registered] == [
        "65241910-0253-11e7-93ae-92361f002671",
        "06aa1910-f22a-11e3-9daa-0002a5d5c51b",
        "96600100-526e-4676-a11a-af1eb848165b",
    ]
    assert all(mode == "active" for _, _, mode in bt.registered)
    assert hass.data == {}
    # Replay: unrelated ignored, configured ignored, machine carded.
    assert len(dispatched) == 1
    domain, context, data = dispatched[0]
    assert domain == "nespresso_local"
    assert context == {"source": "bluetooth"}
    assert data.address == "AA:BB:CC:DD:EE:01"
    # Live advertisement callback dispatches a later machine once,
    # and repeats are throttled (no card spam).
    callback = bt.registered[1][0]

    async def advertise():
        callback(_info("AA:BB:CC:DD:EE:03", name="Vertuo Up",
                       uuids=("96600100-526e-4676-a11a-af1eb848165b",)),
                 None)
        callback(_info("AA:BB:CC:DD:EE:03", name="Vertuo Up",
                       uuids=("96600100-526e-4676-a11a-af1eb848165b",)),
                 None)
        callback(_info("AA:BB:CC:DD:EE:09", name="TV", uuids=()), None)
        for _ in range(200):
            if len(dispatched) >= 2:
                break
            await asyncio.sleep(0.01)

    asyncio.run(advertise())
    assert [d[2].address for d in dispatched] == [
        "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:03"]
    # Unload unregisters every callback; reload re-registers cleanly.
    assert asyncio.run(
        integration.async_unload_entry(hass, entry)) is True
    assert len(bt.unregistered) == 3
    assert integration._DISCOVERY_UNSUBS == {}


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
    created = asyncio.run(flow.async_step_bluetooth_confirm(
        {"auth_token": ""}))
    assert created["type"] == "create_entry"
    assert created["data"]["address"] == "AA:BB:CC:DD:EE:01"
    assert len(created["data"]["auth_token"]) == 16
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

def test_first_discovery_dispatch_on_freshly_booted_host():
    # Regression: monotonic() is seconds since boot. With a 0.0
    # default for "last dispatched", a host up for under 300s
    # (a fresh CI runner, or HA right after a reboot) suppressed
    # the first discovery card entirely.
    integration = _integration_module()
    integration.time = _types.SimpleNamespace(monotonic=lambda: 10.0)
    hass, dispatched = _instance_hass()

    async def run():
        assert integration._dispatch_discovery(
            hass, _info("AA:BB:CC:DD:EE:01")) is True
        for _ in range(200):
            if dispatched:
                break
            await asyncio.sleep(0.01)
        # Repeat inside the throttle window stays suppressed.
        assert integration._dispatch_discovery(
            hass, _info("AA:BB:CC:DD:EE:01")) is False

    asyncio.run(run())
    assert [d[2].address for d in dispatched] == ["AA:BB:CC:DD:EE:01"]
