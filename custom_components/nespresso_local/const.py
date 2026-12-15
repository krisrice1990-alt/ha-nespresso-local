DOMAIN = "nespresso_local"
CONF_HOST = "host"
CONF_ADDRESS = "address"
CONF_FAMILY = "family"
CONF_NAME = "name"
CONF_AUTH_TOKEN = "auth_token"
CONF_INSTANCE = "instance"
INSTANCE_UNIQUE_ID = "nespresso_local_instance"
DEFAULT_SCAN_INTERVAL = 60  # seconds, same as Nespresso Smart v2026.12.2

# Options, same keys/defaults as Nespresso Smart.
CONF_SCAN_INTERVAL = "scan_interval"
CONF_PERSISTENT_CONNECTION = "persistent_connection"
CONF_SEND_TX_LEVEL = "send_tx_level"
CONF_DESCALING_CAPSULES = "descaling_capsules"
CONF_DESCALING_DAYS = "descaling_days"
DEFAULT_DESCALING_CAPSULES = 300
DEFAULT_DESCALING_DAYS = 90

FAMILY_BARISTA = "barista"
FAMILY_VERTUO_NEXT = "vertuo_next"
FAMILY_VMINI = "vmini"

# Venus platform codes (same table Nespresso Smart uses). Only an
# identified Expert is known to brew with the brew frame, so brew
# button/settings are offered only there. Models known to acknowledge
# the frame and stay idle, and unknown Venus platforms, never get
# brew controls; unknown-model brew support is out of scope.
VERTUO_PLATFORM_NAMES = {
    "CV1": "Vertuo Next",
    "DV1": "Vertuo Next",
    "CV3": "Vertuo Next",
    "DV3": "Vertuo Next",
    "CV2": "Vertuo Pop",
    "DV2": "Vertuo Pop",
    "CV6": "Vertuo Pop+",
    "DV6": "Vertuo Pop+",
    "DV5": "Vertuo Lattissima",
    "CV5": "Vertuo Creatista",
}
NO_BREW_PLATFORM_CODES = ("CV1", "DV1", "CV3", "DV3", "CV2", "DV2", "CV5")

# Every machine_state either family can report (event types / enum options).
ALL_STATE_NAMES = sorted({
    "factory_reset", "heating", "ready", "descaling_ready", "brewing",
    "cleaning", "descaling", "emptying", "error", "power_save",
    "cooldown", "service_mode", "standby", "updating", "rinsing",
    "capsule_reading", "descale_decoding", "tank_empty",
    "descaling_paused", "initializing", "rinsing_ready",
    "maintenance_menu", "cleaning_paused", "emptying_ready",
    "cleaning_ready", "ready_old_capsule", "rinsing_paused",
    "local_settings", "overheated", "setup", "paused", "unknown",
})
MILK_UNIT_STATE_NAMES = {
    0: "offline", 1: "ready", 2: "frothing", 3: "milk_cleaning_due",
    4: "cleaning", 10: "cleaning_menu",
}
TRIGGER_TYPES = (
    "brewing_started", "brewing_finished", "error_occurred", "ready",
    "standby", "descaling_needed", "water_tank_empty",
)
