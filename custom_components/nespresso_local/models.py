"""Data model modelled on Nespresso Smart v2026.12.2 (renaudallard).

Same field names as that integration's NespressoMachineData, so entities
line up 1:1. Difference: transport is Bluetooth like Nespresso Smart (LAN probe as fallback),
and fields stay None (unknown) when the machine does not report them.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class NespressoMachineData:
    host: str
    # reachable is transport only (a BLE link connected, or a LAN port
    # answered). It is not evidence that authenticated machine status
    # was read; status_readable is that evidence.
    reachable: bool = False
    transport_reachable: bool = False
    status_readable: bool = False
    stale: bool = False
    failure_reason: str | None = None
    open_ports: list[int] = field(default_factory=list)
    machine_state: str | None = None
    error_present: bool | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    connectivity_fw_version: str | None = None
    serial_number: str | None = None
    water_tank_empty: bool | None = None
    descaling_needed: bool | None = None
    cleaning_needed: bool | None = None
    capsule_container_full: bool | None = None
    brewing_unit_closed: bool | None = None
    wifi_status: str | None = None
    wifi_ssid: str | None = None
    iot_market_name: str | None = None
    error_code: int | None = None
    water_hardness: int | None = None
    caps_counter: int | None = None
    wifi_ip: str | None = None
    auth_required: bool = False
    encryption_required: bool = False
    # Inferred from timeout/blank refusal, not proved by ATT 5/15
    # or a failed pairing attempt; diagnostics say "possible".
    encryption_inferred: bool = False
    error_list_code: int | None = None
    profile_version: str | None = None
    bootloader_version: str | None = None
    bluetooth_version: str | None = None
    recipe_db_version: str | None = None
    recipe_count: int | None = None
    milk_unit_state: str | None = None
    milk_frother_running: bool | None = None
    led_signaling: bool | None = None
    induction_heating: bool | None = None
    shadow_data: str | None = None
    fota_status: str | None = None
    fota_progress: int | None = None
    error_code_text: str | None = None


# -- transition logic (events, device triggers, brew counting) ----------
# Modelled on Nespresso Smart's models.py behaviour: states fire on the
# way in, brewing also on the way out, flags fire when raised.

def is_brew_state(state: str | None) -> bool:
    """True while a brew is in progress (incl. VMini brew/* phases)."""
    return bool(state) and (state == "brewing" or state.startswith("brew/"))


def counts_as_brew(previous: str | None, current: str | None) -> bool:
    """True when previous -> current is a new extraction.

    Entering the pour state always counts; entering the brew namespace
    from outside counts too (a whole pour can fit between polls),
    except a barcode/capsule read, which may never reach a pour.
    """
    if not previous or not current or previous == current:
        return False
    if not is_brew_state(current):
        return False
    if current in ("brewing", "brew/running"):
        return True
    if not is_brew_state(previous):
        return not current.endswith(" reading")
    return previous.endswith(" reading") and current in (
        "brew/waiting for top up", "brew/top up")


def machine_triggers(old, new) -> list[str]:
    """Device-trigger types firing when old data gives way to new."""
    if old is None or new is None:
        return []
    out: list[str] = []
    if new.machine_state != old.machine_state:
        if is_brew_state(new.machine_state) and not is_brew_state(old.machine_state):
            out.append("brewing_started")
        if is_brew_state(old.machine_state) and not is_brew_state(new.machine_state):
            out.append("brewing_finished")
        if new.machine_state == "error":
            out.append("error_occurred")
        elif new.machine_state in ("ready", "standby"):
            out.append(new.machine_state)
    for flag in ("descaling_needed", "water_tank_empty"):
        if getattr(new, flag, None) and not getattr(old, flag, None):
            out.append(flag)
    return out


def brews_until_descaling(threshold: int,
                          since: int | None) -> int | None:
    if since is None:
        return None
    return max(0, threshold - since)


def days_until_descaling(threshold_days: int, days_since: int | None) -> int | None:
    if days_since is None:
        return None
    return max(0, threshold_days - days_since)
