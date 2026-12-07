from __future__ import annotations

from homeassistant.const import Platform

# ==================================================
# Integration meta
# ==================================================
DOMAIN = "battery_smartflow_ai"

INTEGRATION_NAME = "Battery SmartFlow AI"
INTEGRATION_MANUFACTURER = "PalmManiac"
INTEGRATION_MODEL = "Home Assistant Integration"
INTEGRATION_VERSION = "4.4.0-custom"

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
]

# ==================================================
# Config Flow – required/optional entities
# ==================================================
CONF_SOC_ENTITY = "soc_entity"
CONF_PV_ENTITY = "pv_entity"

CONF_SOC_LIMIT_ENTITY = "soc_limit_entity"

# Preis ist optional (Sommer/PV-only Nutzer)
CONF_PRICE_EXPORT_ENTITY = "price_export_entity"  # Tibber Export (attributes.data)
CONF_PRICE_NOW_ENTITY = "price_now_entity"        # direkter Preis-Sensor (€/kWh)

CONF_ADDITIONAL_BATTERY_CHARGE_ENTITY = "additional_battery_charge_entity"
CONF_ADDITIONAL_BATTERY_DISCHARGE_ENTITY = "additional_battery_discharge_entity"
CONF_WALLBOX_POWER_ENTITY = "wallbox_power_entity"

# PV-Forecast-basierte Nachtladung (v3.2)
CONF_PV_FORECAST_ENTITY              = "pv_forecast_entity"
CONF_PV_DAILY_YIELD_ENTITY           = "pv_daily_yield_entity"  # PV Tagesertrag (kWh) für Fallback
CONF_ADDITIONAL_BATTERY_SOC_ENTITY   = "additional_battery_soc_entity"
CONF_ADDITIONAL_BATTERY_CAPACITY_KWH = "additional_battery_capacity_kwh"
CONF_ADDITIONAL_BATTERY_MODE_ENTITY  = "additional_battery_mode_entity"    # input_select (optional)
CONF_ADDITIONAL_BATTERY_POWER_ENTITY = "additional_battery_power_entity"   # input_number (optional)
CONF_ADDITIONAL_BATTERY_CHARGE_MODE  = "additional_battery_charge_mode"    # z.B. "Laden"
CONF_ADDITIONAL_BATTERY_STOP_MODE    = "additional_battery_stop_mode"      # z.B. "Automatik"
CONF_ADDITIONAL_BATTERY_PAUSE_MODE   = "additional_battery_pause_mode"     # z.B. "Pause" (kein Laden, kein Entladen)

# Zendure Steuer-Entitäten
CONF_AC_MODE_ENTITY = "ac_mode_entity"            # select input/output
CONF_INPUT_LIMIT_ENTITY = "input_limit_entity"    # number W
CONF_OUTPUT_LIMIT_ENTITY = "output_limit_entity"  # number W

# Grid Setup (empfohlen, weil wir daraus den Hausverbrauch intern berechnen)
CONF_GRID_MODE = "grid_mode"
CONF_GRID_POWER_ENTITY = "grid_power_entity"      # +import / -export
CONF_GRID_IMPORT_ENTITY = "grid_import_entity"    # import W
CONF_GRID_EXPORT_ENTITY = "grid_export_entity"    # export W
CONF_GRID_FAST_ENTITY = "grid_fast_entity"        # optional: schneller Netzsensor, +import / -export
CONF_ZENSDK_HOST = "zensdk_host"                  # optional: IP des Zendure-Geräts (zenSDK), Wächter smartMode

# Gerät 2 (Phase 6, optional): aktiv nur, wenn SoC, AC-Modus, Input-, Output-Limit
# und Batterieleistung gesetzt sind
CONF_SOC_ENTITY_2 = "soc_entity_2"
CONF_AC_MODE_ENTITY_2 = "ac_mode_entity_2"
CONF_INPUT_LIMIT_ENTITY_2 = "input_limit_entity_2"
CONF_OUTPUT_LIMIT_ENTITY_2 = "output_limit_entity_2"
CONF_BATTERY_AC_POWER_ENTITY_2 = "battery_ac_power_entity_2"
CONF_SOC_LIMIT_ENTITY_2 = "soc_limit_entity_2"
CONF_ZENSDK_HOST_2 = "zensdk_host_2"
DEVICE_2_REQUIRED = (
    CONF_SOC_ENTITY_2, CONF_AC_MODE_ENTITY_2, CONF_INPUT_LIMIT_ENTITY_2,
    CONF_OUTPUT_LIMIT_ENTITY_2, CONF_BATTERY_AC_POWER_ENTITY_2,
)
DEVICE_2_KEYS = DEVICE_2_REQUIRED + (CONF_SOC_LIMIT_ENTITY_2, CONF_ZENSDK_HOST_2)

# --- Config entry keys ---
CONF_PACK_CAPACITY_KWH = "pack_capacity_kwh"
CONF_BATTERY_AC_POWER_ENTITY = "battery_ac_power_entity"

# --- New for V3.2.0 ---
CONF_INSTALLED_PV_WP = "installed_pv_wp"
CONF_PROFILE_OVERRIDES = "profile_overrides"

# --- Helper constants for dynamic GUI profile override entities ---
PROFILE_OVERRIDE_PREFIX = "profile_override_"

# --- Runtime settings ---
SETTING_BATTERY_PACKS = "battery_packs"

SETTING_VALLEY_FACTOR = "valley_factor"
SETTING_VERY_CHEAP_PRICE = "very_cheap_price"

# PV-Forecast Runtime-Einstellungen (v3.2)
SETTING_PV_FORECAST_ENABLED      = "pv_forecast_enabled"       # 0.0 = aus, 1.0 = an
SETTING_DAYTIME_CONSUMPTION_W    = "daytime_consumption_w"     # Hausverbrauch tagsüber (08–18 Uhr) in W
SETTING_NIGHTTIME_CONSUMPTION_W  = "nighttime_consumption_w"   # Hausverbrauch nachts + Morgenbrücke in W

# Wallbox-Schutz (custom)
SETTING_WALLBOX_BLOCK_ENABLED    = "wallbox_block_enabled"     # 1.0 = Entladung bei Schnellladen verhindern
SETTING_EVENING_CONSUMPTION_W   = "evening_consumption_w"      # Abendverbrauch 18–24 Uhr in W (Punkt 4)

# Default
DEFAULT_PACK_CAPACITY_KWH = 2.88
DEFAULT_BATTERY_PACKS = 1

DEFAULT_VALLEY_FACTOR = 0.85
DEFAULT_VERY_CHEAP_PRICE = None

# --- New default for V3.2.0 ---
DEFAULT_INSTALLED_PV_WP = 0.0

# PV-Forecast Defaults (v3.2)
DEFAULT_ADDITIONAL_BATTERY_CAPACITY_KWH = 0.0
DEFAULT_PV_FORECAST_ENABLED      = 0.0
DEFAULT_DAYTIME_CONSUMPTION_W    = 500   # Watt (08–18 Uhr, 10h → 5 kWh Direktverbrauch)
DEFAULT_NIGHTTIME_CONSUMPTION_W  = 500   # Watt (Nacht + Brücke 05–08 Uhr)
SETTING_PV_OPTIMISM_FACTOR       = "pv_optimism_factor"   # PV-Skalierung für Nachtlade-Mengenkalkulation
DEFAULT_PV_OPTIMISM_FACTOR       = 1.5    # P10 × 1.5 → konservativere Nachtladung (Spielraum für PV)
DEFAULT_WALLBOX_BLOCK_ENABLED    = 1.0     # Standard: Entladung bei Schnellladen verhindern
# BYD-Mindest-SoC nach der Nachtladung: Reserve, damit die BYD morgens Lastspitzen
# über der Zendure-Maximalleistung (2400 W) mit abfangen kann.
BYD_NIGHT_MIN_SOC = 10.0
# Max. BYD-Netzladeleistung im Nachtfenster (4.4.25): SBS hängt mit der WP auf L1,
# SLS 50 A je Phase → 3000 W statt 3600 W lassen Reserve für Warmwasser (~3,8 kW).
BYD_NIGHT_MAX_CHARGE_W = 3000
DEFAULT_PV_DAILY_YIELD_FALLBACK_KWH = 25.0  # Fallback wenn kein Solcast + keine History
DEFAULT_EVENING_CONSUMPTION_W    = 500   # Watt (18–24 Uhr, 6h → 3 kWh; entspricht bisherigem bridge_kwh×2)

# --------------------------------------------------
# Device profiles (V1.5.x / V3.2.0 overrides)
# --------------------------------------------------

CONF_DEVICE_PROFILE = "device_profile"

DEVICE_PROFILE_SF2400AC = "SF2400AC"
DEVICE_PROFILE_SF800PRO = "SF800Pro"
DEVICE_PROFILE_SF1600AC = "SF1600AC"
DEVICE_PROFILE_HYPER2000 = "Hyper 2000"

DEFAULT_DEVICE_PROFILE = DEVICE_PROFILE_SF2400AC

GRID_MODE_NONE = "none"
GRID_MODE_SINGLE = "single"
GRID_MODE_SPLIT = "split"

# ==================================================
# Runtime select modes (internal values remain EN)
# ==================================================
AI_MODE_AUTOMATIC = "automatic"
AI_MODE_SUMMER = "summer"
AI_MODE_WINTER = "winter"
AI_MODE_MANUAL = "manual"

AI_MODES = [AI_MODE_AUTOMATIC, AI_MODE_SUMMER, AI_MODE_WINTER, AI_MODE_MANUAL]

# Season override (v4.3)
SEASON_OVERRIDE_AUTO   = "auto"
SEASON_OVERRIDE_SUMMER = "summer"
SEASON_OVERRIDE_WINTER = "winter"
SEASON_OVERRIDES = [SEASON_OVERRIDE_AUTO, SEASON_OVERRIDE_SUMMER, SEASON_OVERRIDE_WINTER]

MANUAL_STANDBY = "standby"
MANUAL_CHARGE = "charge"
MANUAL_DISCHARGE = "discharge"
MANUAL_CONST_DISCHARGE = "constant_discharge"

MANUAL_ACTIONS = [MANUAL_STANDBY, MANUAL_CHARGE, MANUAL_DISCHARGE, MANUAL_CONST_DISCHARGE]

# ==================================================
# Settings (Number entities) – entity keys
# ==================================================
SETTING_SOC_MIN = "soc_min"
SETTING_SOC_MAX = "soc_max"
SETTING_MAX_CHARGE = "max_charge"
SETTING_MAX_DISCHARGE = "max_discharge"

SETTING_PRICE_THRESHOLD = "price_threshold"
SETTING_VERY_EXPENSIVE_THRESHOLD = "very_expensive_threshold"

SETTING_EMERGENCY_SOC = "emergency_soc"           # Notladung wenn SoC <= x
SETTING_EMERGENCY_CHARGE = "emergency_charge"     # Notladeleistung (W)

SETTING_PROFIT_MARGIN_PCT = "profit_margin_pct"   # Arbitrage/Planung

SETTING_PEAK_FACTOR = "peak_factor"

# Netzbezugsschutz (EnWG 14a Modul 3): teures Peak-Fenster, in dem Netzbezug
# strikt vermieden wird (Akku deckt volle Hauslast bis Gerätemaximum).
SETTING_PEAK_PROTECT_START = "peak_protect_start_hour"   # Stunde inkl. (Default 15)
SETTING_PEAK_PROTECT_END   = "peak_protect_end_hour"     # Stunde exkl. (Default 20)

# ==================================================
# Defaults
# ==================================================
UPDATE_INTERVAL = 10  # seconds

DEFAULT_SOC_MIN = 12
DEFAULT_SOC_MAX = 100  # Herstellerempfehlung ✔

DEFAULT_MAX_CHARGE = 2400.0
DEFAULT_MAX_DISCHARGE = 700.0

DEFAULT_PRICE_THRESHOLD = 0.35
DEFAULT_VERY_EXPENSIVE_THRESHOLD = 0.49

DEFAULT_EMERGENCY_SOC = 8.0
DEFAULT_EMERGENCY_CHARGE = 1200

DEFAULT_PROFIT_MARGIN_PCT = 27.0

DEFAULT_PEAK_FACTOR = 1.35

DEFAULT_PEAK_PROTECT_START = 15   # 15:00
DEFAULT_PEAK_PROTECT_END   = 20   # 20:00 (start == end → Schutz deaktiviert)

# ==================================================
# Status / Enum values (internal)
# ==================================================
STATUS_INIT = "init"
STATUS_OK = "ok"
STATUS_SENSOR_INVALID = "sensor_invalid"
STATUS_PRICE_INVALID = "price_invalid"

AI_STATUS_STANDBY = "standby"
AI_STATUS_CHARGE_SURPLUS = "charge_surplus"
AI_STATUS_COVER_DEFICIT = "cover_deficit"
AI_STATUS_EXPENSIVE_DISCHARGE = "expensive_discharge"
AI_STATUS_VERY_EXPENSIVE_FORCE = "very_expensive_force"
AI_STATUS_EMERGENCY_CHARGE = "emergency_charge"
AI_STATUS_MANUAL = "manual"

RECO_STANDBY = "standby"
RECO_CHARGE = "charge"
RECO_DISCHARGE = "discharge"
RECO_EMERGENCY = "emergency_charge"

STATUS_ENUMS = [
    STATUS_INIT,
    STATUS_OK,
    STATUS_SENSOR_INVALID,
    STATUS_PRICE_INVALID,
]

AI_STATUS_ENUMS = [
    AI_STATUS_STANDBY,
    AI_STATUS_CHARGE_SURPLUS,
    AI_STATUS_COVER_DEFICIT,
    AI_STATUS_EXPENSIVE_DISCHARGE,
    AI_STATUS_VERY_EXPENSIVE_FORCE,
    AI_STATUS_EMERGENCY_CHARGE,
    AI_STATUS_MANUAL,
]

RECO_ENUMS = [
    RECO_STANDBY,
    RECO_CHARGE,
    RECO_DISCHARGE,
    RECO_EMERGENCY,
]

# ==================================================
# Planning enums (V1.4.0)
# ==================================================
NEXT_ACTION_STATE_ENUMS = [
    "none",
    "planned_charge",
    "planned_discharge",
    "charging_active",
    "discharging_active",
    "manual_charge",
    "manual_discharge",
    "emergency_charge",
]

NEXT_PLANNED_ACTION_ENUMS = [
    "none",
    "charge",
    "discharge",
    "wait",
    "emergency",
]

# ==================================================
# Zendure AC Mode options
# ==================================================
ZENDURE_MODE_INPUT = "input"
ZENDURE_MODE_OUTPUT = "output"


def build_device_info(entry_id: str) -> dict:
    return {
        "identifiers": {(DOMAIN, entry_id)},
        "name": INTEGRATION_NAME,
        "manufacturer": INTEGRATION_MANUFACTURER,
        "model": INTEGRATION_MODEL,
        "sw_version": INTEGRATION_VERSION,
    }
