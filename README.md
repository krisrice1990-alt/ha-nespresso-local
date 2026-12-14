# Nespresso Smart Local — Home Assistant prototype

Built 2026-12-14 following the For Uncle handoff. **Prototype, live verification pending.**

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
- LAN discovery/manual IP remain as a secondary fallback (reachability
  and open ports only — no verified LAN protocol exists).
- Handles unavailable-at-startup, sleep/reconnect, reload/unload.
  Unknown stays unknown, never fake-healthy.
- **Brew + settings, the Nespresso Smart way** (owner request
  2026-12-14): Brew button with brew-type (ristretto/espresso/lungo/
  hot water/americano) and temperature (low/medium/high) selects on
  Venus/Vertuo Next; water-hardness (0-4) and capsule-counter numbers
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
Protected Bluetooth reads need the CMID token the machine holds. If the
Nespresso app already paired the machine, paste the pairing key from
your Nespresso account (32 hex chars) or the CMID (16 hex chars) in the
confirm step. Leave it empty to try without one — if the machine
refuses, entities stay unknown and the log says a token is needed.
A machine only accepts a new token while unpaired; a machine paired to
a different token needs that token or a factory reset. No token is ever
generated or written without you supplying it.

## Bluetooth and the door lock
The original handoff wanted local Wi-Fi so Home Assistant's Bluetooth
adapter stays free for the front door lock. Bluetooth polling uses that
adapter (or a proxy) briefly every 60 seconds. Watch lock latency while
testing; a Bluetooth proxy near the machine keeps the main adapter free.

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

## Next test
1. Update in the Marketplace, restart Home Assistant.
2. Wake the coffee maker, keep it in Bluetooth range.
3. Settings -> Devices & services -> Add integration ->
   "Nespresso Smart Local" (or accept it under Discovered).
4. Confirm, pasting the pairing key if you have it.
5. Check the entities: machine state, water, firmware, Wi-Fi status.
   Send back what they show, or the log lines if auth is refused.
6. Brew test: cup under spout, fresh capsule, lever closed, machine
   `ready`. Pick brew type/temperature, press **Brew** once. Report
   whether it brewed, refused (exact message), or did nothing.
7. Settings test: change **Water hardness** by one level and confirm
   it stays at the new value after a refresh (readback).

## Install via the Home Assistant Marketplace
Home Assistant 2026.11+ renamed the community store to the **Marketplace**
(Settings -> Marketplace). This repo is set up for it.

1. Settings -> Marketplace -> **Add from link**
2. Paste `https://github.com/krisrice1990-alt/ha-nespresso-local`
   (connect GitHub in the Marketplace if it asks — needed for custom repos)
3. Install **Nespresso Smart Local**, restart Home Assistant
4. Add the integration as in Next test above. No IP entry needed.

## Modelled on Nespresso Smart v2026.12.2
Per owner instruction ("look how Nespresso Smart connects to the coffee
maker and do that way"), this build follows
renaudallard/homeassistant_nespresso_smart v2026.12.2 as the
instruction/template: same integration structure (coordinator, entity
base, models, diagnostics, sensor/binary_sensor descriptions with the
same keys), same 60s scan interval, same device model fields, and BLE
byte layouts from its docs/ble-protocol.md. The BLE client here is our
own implementation, not copied code. Changes: domain
`nespresso_local` (no clash), name "Nespresso Smart Local", version
`2026.12.2-local.8`.
