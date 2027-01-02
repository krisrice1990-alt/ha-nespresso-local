<div align="center">

<img src="custom_components/nespresso_local/brand/logo.png" width="112" alt="Nespresso Local">

# Nespresso Local

### Nespresso smart machines in Home Assistant over local Bluetooth

[![Home Assistant Integration](https://img.shields.io/badge/HOME%20ASSISTANT-INTEGRATION-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/)
[![Latest release](https://img.shields.io/github/v/release/krisrice1990-alt/ha-nespresso-local?style=for-the-badge&logo=github&logoColor=white&label=RELEASE&labelColor=555555&color=22C55E)](https://github.com/krisrice1990-alt/ha-nespresso-local/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/krisrice1990-alt/ha-nespresso-local/total?style=for-the-badge&logo=github&logoColor=white&label=DOWNLOADS&labelColor=555555&color=8A2BE2)](https://github.com/krisrice1990-alt/ha-nespresso-local/releases)
[![Build](https://img.shields.io/github/actions/workflow/status/krisrice1990-alt/ha-nespresso-local/tests.yaml?branch=main&style=for-the-badge&label=BUILD&labelColor=555555)](https://github.com/krisrice1990-alt/ha-nespresso-local/actions/workflows/tests.yaml)
[![License](https://img.shields.io/github/license/krisrice1990-alt/ha-nespresso-local?style=for-the-badge&labelColor=555555)](LICENSE)

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=krisrice1990-alt&repository=ha-nespresso-local&category=integration)
[![Support](https://img.shields.io/badge/support-PayPal-00457C?logo=paypal&logoColor=white)](https://paypal.me/ricearoni420)
<!-- ha-marketplace:exclude-end -->

</div>

Setup/device screenshots are pending live verification — none are
shown rather than faking them.

## Install
Settings -> Marketplace -> search **Nespresso Local** -> Install,
then restart Home Assistant. If it does not show in search yet,
use **Add from link** in the Marketplace and paste
`https://github.com/krisrice1990-alt/ha-nespresso-local`, then
install **Nespresso Local** and restart.

This is an early release: the integration is built and tested with
simulated machines (94 tests), but a live machine read has not
been verified yet. Please report what happens on a real machine
in an issue, with the Home Assistant log lines for `nespresso`
and diagnostics attached (diagnostics never include your auth
token or Wi-Fi password).

## Setup
Settings -> Devices & services -> Add integration -> Nespresso
Local -> **Submit**. Submit finishes instantly -- it does not
search or wait for the machine. Supported Nespresso machines
nearby then appear automatically under **Discovered** at the top
of Devices & services (only Nespresso machines, never other
devices; already-configured machines are not offered again).
Tap the machine's Discovered card to get the Nespresso Smart
login screen, "Confirm Nespresso Machine": leave the token field
empty on a machine that has never been paired and the integration
generates its own token, or paste the 32 character pairing key
from your Nespresso account if the Nespresso app already paired
it. Submit adds the machine; setup does not wait for the first
Bluetooth read. No checkbox, no IP/MAC entry.

The initial Submit creates one small Nespresso Local instance
entry. It has no entities; its job is background discovery --
registering Bluetooth advertisement callbacks and checking
machines Home Assistant has already heard -- so the Discovered
card appears even if the machine was heard before setup. Keep
that entry; deleting it stops new-machine discovery (machines
already added keep working). If no card appears, wake the
machine and make sure it is near Home Assistant or a Bluetooth
proxy; the card appears when its advertisement is heard.

## What it does now
- Connects over **Bluetooth the way Nespresso Smart does**: discovery by
  advertised Nespresso service UUID (only the coffee maker is ever shown,
  never other devices), confirm step, then one read-only BLE session per
  60-second poll through Home Assistant's Bluetooth adapter or a
  Bluetooth proxy.
- Reads machine state, water tank, cleaning/descaling needed, capsule
  container, brewing unit, error present/code, firmware, hardware and
  connectivity firmware, serial, Wi-Fi status/SSID/IP and IoT market
  (Venus/Vertuo Next family; Barista and VMini/Vertuo Up basics included).
- LAN fallback is narrow: reachability/open-port probing only
  (no verified LAN protocol exists), and only of the Wi-Fi address
  the machine itself reports or a host from an older entry. There
  is **no active subnet scan** and no DHCP/zeroconf discovery:
  setup never sweeps your /24 or probes other LAN devices.
- Handles unavailable-at-startup, sleep/reconnect, reload/unload.
  Unknown stays unknown, never fake-healthy. Machine setup does
  **not** wait for the first Bluetooth read: platforms/entities set
  up unavailable and the initial refresh runs as a cancellable
  background task (cancelled on unload), so a slow/asleep machine
  cannot hold up Home Assistant startup or adding the machine.
  Entities and capability-dependent entities update when that
  refresh (or a later poll) succeeds.
- **Brew + settings, the Nespresso Smart way**: Brew button with brew-type (ristretto/espresso/lungo/
  hot water/americano) and temperature (low/medium/high) selects,
  shown only on an identified Expert (the only model known to brew
  over Bluetooth); on other or unrecognised Vertuo models they are
  never shown — there is no opt-in, because those machines may
  acknowledge the command and stay idle; water-hardness (0-4) and capsule-counter numbers
  written with readback confirmation; Barista recipe/language selects;
  VMini firmware-update-check button. Writes happen **only** when you
  press/set them — never automatically, never at startup. No cleaning
  or descaling commands, no cloud.
- **Brew safety:** put a cup under the spout, fresh capsule in, lever
  closed, water tank filled before pressing Brew. The button refuses
  unless the machine reports `ready`, and one press = one brew.
- **Honest brew limitation:** the brew frame is the Expert capture
  Nespresso Smart sends. Only a Nespresso Expert is known to brew with
  it; a Vertuo Next/Creatista on fw 17.3 acknowledged it and stayed
  idle, and the Vertuo app has no Bluetooth brew command at all
  (docs/ble-protocol.md in the reference). If your machine takes the
  command and does nothing, that is this limitation, not a setup error.
  There is also no documented stop/cancel, power-save/auto-off, or
  cup-volume setting, so none is offered.

## Auth token
Setup follows Nespresso Smart. The
confirm step ("Confirm Nespresso Machine") says: if the Nespresso
app already paired this machine, paste the 32 character pairing key
from your Nespresso account so both keep working, or the 16
character auth token from a Bluetooth capture. **Warning:** leaving
the token empty on a machine that has never been paired makes the
integration generate its own token and write that new pairing to the
machine, which may then reject other tokens and the Nespresso app
until it is factory reset — so only leave it empty for a machine
that has never been paired. On a never-paired machine, the generated
token is stored in
the config entry and written to the machine on first connect
(TX-level request, CMID, poll onboard state, the app's sequence).
A machine paired to a different token keeps that token and refuses
reads: machine entities go unavailable, the diagnostic Auth required /
Encryption required / Status readable binary sensors show why, and the log
explains. Use **Reconfigure** on the entry to paste the pairing key
later; a machine the integration paired with a token of its own
accepts no other until it is factory reset. Token values are never
logged or shown in diagnostics. Protected reads also need an
encrypted Bluetooth link: through an ESPHome proxy the integration
asks the proxy to pair (the proxy needs `active: true` under
`bluetooth_proxy`) and remembers machines that want encryption, so
later connections pair up front, with backoff if pairing keeps
failing. On a local adapter BlueZ owns security and the integration
never calls pair() there; pair the machine once with `bluetoothctl`
(agent `NoInputNoOutput`) on the Home Assistant host instead. A
protected-read timeout or blank refusal is reported as an
unencrypted link being a *possible* cause (a dropped link, RF loss
or an unresponsive machine can look the same); only an
insufficient-encryption error or a failed pairing attempt is
reported as proved. If sensors stay unknown, search the
Home Assistant log for `nespresso`: onboarding, the pairing state
(none/temporary/final/undefined) behind a refusal, unavailability,
and the first successful report are all logged at warning/info
level (.10).

## Bluetooth adapter use
Bluetooth polling uses Home Assistant's Bluetooth adapter (or a proxy)
briefly every 60 seconds. If other Bluetooth devices share that adapter,
watch their latency while testing; a Bluetooth proxy near the machine
keeps the main adapter free.

## Capability table
| Capability | Status | Evidence |
|---|---|---|
| Bluetooth discovery (coffee maker only) | Built | Manifest matchers + config flow |
| BLE status/info/Wi-Fi parsing | Built, synthetic tests pass | tests/test_ble_parsing.py |
| Live machine read | Not yet verified | Needs live test below |
| LAN reachability / open ports | Built, simulated tests pass | tests/test_client.py |
| Brew button + type/temperature selects | Built, synthetic tests pass | Expert frame; Vertuo brew unproven, see limitation |
| Water hardness / capsule counter | Built, readback-confirmed | App frame FF FF <level> FF |
| Barista recipe/language, VMini FOTA check | Built | Documented characteristics |

## Entities, events, options, services (v0.1.0)
Matched to Nespresso Smart's set, family-gated (Venus/Vertuo Next,
Barista, VMini/Vertuo Up; milk entities only on Creatista/Lattissima):
extra diagnostic sensors (profile/bootloader/bluetooth/recipe-db
versions, recipe count, error list code, milk unit state, shadow data,
FOTA status/progress), LED-signaling / milk-frother / induction-heating
binary sensors, brew counters counted from state transitions and
persisted (brew total; brews since/until descaling and days
since/until descaling stay unknown until a descaling is recorded
with the `reset_descaling` service — they are never seeded from
setup time, and the capsule/day thresholds are reminder estimates,
not measured history; entries created before .17 may hold a
setup-seeded baseline that cannot be told apart from a real one, so
it is kept rather than silently deleted and `reset_descaling`
re-baselines it), a brewing-duration timer sensor, a state-change event
entity, device triggers (brewing started/finished, error, ready,
standby, descaling needed, water tank empty), and an options flow
(scan interval, persistent connection, send TX level, descaling
capsule/day thresholds). The options are wired:
persistent connection reuses one coordinator-owned Bluetooth client/link
until unload (non-persistent disconnects after each poll/action), and send
TX level reaches onboarding. Brew gating is stricter than Nespresso
Smart: only an identified Expert gets brew controls; known Vertuo
Next/Pop/Creatista platform codes and unknown Venus platforms never
do (the earlier experimental opt-in was removed in .18; a stale
stored option is ignored). Capability-dependent entities (capsule
counter, milk unit) are added when a later refresh first shows
support, so a machine asleep at startup gains them on recovery
without a reload; the device model/name come from the known
family/platform and discovered machine name.
Live acceptance is still pending: simulated tests prove setup
returns while a refresh is stalled and unload cancels it, but the
actual Discovered-card appearance, Submit-to-close timing, and
machine reads in the target Home Assistant still need live
verification — they are not claimed proven here.
Transport Reachable is diagnostic only: if authenticated machine status
cannot be read (auth, encryption, unavailable, or the LAN port probe),
the coordinator update fails and machine entities are unavailable rather
than Reachable-on with everything Unknown; local counters and brew
type/temperature selections stay available. Unload/reload/options
changes cancel in-flight Bluetooth work, disconnect, and flush counters.
Services (all admin-only, like Nespresso Smart): `watch`,
`reset_descaling`, `scan_wifi` (networks the machine can see),
`configure_wifi`, and `send_command`.

Safety: `configure_wifi` changes the machine's network — only call it
with the SSID/passphrase of a network you actually want it on (the
passphrase is sent to the machine in clear, exactly as the official
app sends it, and is never logged). `send_command` writes a raw hex
frame to the machine's command characteristic: advanced/debugging
only, a frame can brew or change settings, so only send frames you
understand.

## Testing on a real machine
1. Install or update in the Marketplace, restart Home Assistant.
2. Wake the coffee maker, keep it in Bluetooth range.
3. Settings -> Devices & services -> Add integration ->
   "Nespresso Local", press Submit (dialog closes right away),
   then add the machine from its Discovered card at the top of
   Devices & services.
4. "Confirm Nespresso Machine": paste the 32 character pairing key
   if the app already paired it. Only if the machine was never
   paired, leave the token empty
   (a new pairing is generated/written and may lock out other
   tokens/the app until a factory reset), then Submit.
5. Check the entities: machine state, water, firmware, Wi-Fi status.
   If auth is refused, check the log lines for the reason.
6. Brew test (identified Expert only — other/unrecognised Vertuo
   models have no brew controls): cup under
   spout, fresh capsule, lever closed, machine
   `ready`. Pick brew type/temperature, press **Brew** once. Report
   whether it brewed, refused (exact message), or did nothing.
7. Settings test: change **Water hardness** by one level and confirm
   it stays at the new value after a refresh (readback).

## Modelled on Nespresso Smart v2026.12.2
This build follows
renaudallard/homeassistant_nespresso_smart v2026.12.2 as the
instruction/template: same integration structure (coordinator, entity
base, models, diagnostics, sensor/binary_sensor descriptions with the
same keys), same 60s scan interval, same device model fields, and BLE
byte layouts from its docs/ble-protocol.md. The BLE client here is our
own implementation, not copied code. Changes: domain
`nespresso_local` (no clash), name "Nespresso Local", version
`0.1.0`.

How this one differs: setup is an instant Submit followed by a
**Discovered** card for the machine (only Nespresso machines are
ever shown, never other Bluetooth devices), there is no IP or
MAC entry and no subnet scan, brew controls are stricter (only an
identified Expert gets them), unknown readings stay unknown
instead of showing fake-healthy, and diagnostics never include
the auth token, Wi-Fi password, or machine address.
