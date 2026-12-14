# Nespresso Local WiFi — Home Assistant prototype

Built 2026-12-14 following the For Uncle handoff. **Read-only prototype.
No local protocol has been verified on real hardware yet, and deployment
to a household Home Assistant is pending approval.**

## What it does now
- Automatic LAN discovery in the config flow (scans Home Assistant's network, no IP entry needed; manual IP only as fallback), duplicate prevention by host.
- Polls the machine on the LAN (common TCP ports) every 60 seconds.
- Binary sensor: reachable on LAN. Sensor: open LAN ports.
- Handles unavailable-at-startup, sleep/reconnect, reload/unload.
- No startup writes. No brewing, cleaning, or descaling. No cloud. No Bluetooth.

## Capability table
| Capability | Status | Evidence |
|---|---|---|
| LAN reachability / open ports | Built, simulated tests pass | tests/test_client.py |
| Discovery (mDNS/SSDP) | Not verified | Needs lan_probe.py run on the real LAN |
| Sleep/awake, errors, water, capsule, cleaning, descaling, firmware | Unknown (shown as unknown, not healthy) | No verified local protocol yet |
| Writable settings | Not implemented | Handoff: only if supported + readback-confirmed |

## Why so limited
The official app (Nespresso Smart 1.3.3, decompiled) provisions Wi-Fi over
Bluetooth and the machine then talks to Nespresso's cloud; the app has no
LAN client. The four reference integrations are Bluetooth (x3) or cloud (x1).
Until the LAN probe runs against the real machine, inventing status values
would be fake data.

## Next test
Run `lan_probe.py <machine-ip> --full` from the same LAN (see test kit),
send back the output, model/product code, and firmware. If a local service
answers, the client grows a real protocol parser; then prove local operation
with Bluetooth unavailable and internet unavailable on an isolated network.

## Install via the Home Assistant Marketplace
Home Assistant 2026.11+ renamed the community store to the **Marketplace**
(Settings -> Marketplace). This repo is set up for it.

1. Settings -> Marketplace -> **Add from link**
2. Paste `https://github.com/krisrice1990-alt/ha-nespresso-local`
   (connect GitHub in the Marketplace if it asks — needed for custom repos)
3. Install **Nespresso Smart Local WiFi**, restart Home Assistant
4. Settings -> Devices & services -> Add integration ->
   "Nespresso Smart Local WiFi" — it scans your network and finds the
   machine automatically (wake the machine first). No IP entry needed.

## Modelled on Nespresso Smart v2026.12.2
Per owner instruction, this build follows renaudallard/homeassistant_nespresso_smart
v2026.12.2 as the instruction/template: same integration structure
(coordinator, entity base, models, diagnostics, sensor/binary_sensor
descriptions with the same keys), same 60s scan interval, same device model
fields. Changes: domain `nespresso_local` (no clash), name "Nespresso Smart
Local WiFi", version `2026.12.2-local.1`, Bluetooth transport replaced with
local Wi-Fi/LAN, and writable platforms (brew button, recipe/temperature
selects, water-hardness/capsule numbers) omitted until verified locally —
handoff forbids automatic brewing and unverified writes.
