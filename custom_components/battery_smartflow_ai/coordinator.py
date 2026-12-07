from __future__ import annotations

import asyncio
import dataclasses
import logging
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, time as dtime
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    UPDATE_INTERVAL,
    # config keys
    CONF_SOC_ENTITY,
    CONF_PV_ENTITY,
    CONF_PRICE_EXPORT_ENTITY,
    CONF_PRICE_NOW_ENTITY,
    CONF_AC_MODE_ENTITY,
    CONF_INPUT_LIMIT_ENTITY,
    CONF_OUTPUT_LIMIT_ENTITY,
    CONF_GRID_MODE,
    CONF_GRID_POWER_ENTITY,
    CONF_GRID_IMPORT_ENTITY,
    CONF_GRID_EXPORT_ENTITY,
    CONF_GRID_FAST_ENTITY,
    CONF_ZENSDK_HOST,
    CONF_SOC_ENTITY_2,
    CONF_AC_MODE_ENTITY_2,
    CONF_INPUT_LIMIT_ENTITY_2,
    CONF_OUTPUT_LIMIT_ENTITY_2,
    CONF_BATTERY_AC_POWER_ENTITY_2,
    CONF_SOC_LIMIT_ENTITY_2,
    CONF_ZENSDK_HOST_2,
    DEVICE_2_REQUIRED,
    CONF_SOC_LIMIT_ENTITY,
    CONF_PACK_CAPACITY_KWH,
    CONF_BATTERY_AC_POWER_ENTITY,
    CONF_ADDITIONAL_BATTERY_CHARGE_ENTITY,
    CONF_ADDITIONAL_BATTERY_DISCHARGE_ENTITY,
    CONF_WALLBOX_POWER_ENTITY,
    # PV-Forecast (v3.2)
    CONF_PV_FORECAST_ENTITY,
    CONF_PV_DAILY_YIELD_ENTITY,
    CONF_ADDITIONAL_BATTERY_SOC_ENTITY,
    CONF_ADDITIONAL_BATTERY_CAPACITY_KWH,
    CONF_ADDITIONAL_BATTERY_MODE_ENTITY,
    CONF_ADDITIONAL_BATTERY_POWER_ENTITY,
    CONF_ADDITIONAL_BATTERY_CHARGE_MODE,
    CONF_ADDITIONAL_BATTERY_STOP_MODE,
    CONF_ADDITIONAL_BATTERY_PAUSE_MODE,
    SETTING_PV_FORECAST_ENABLED,
    SETTING_DAYTIME_CONSUMPTION_W,
    SETTING_NIGHTTIME_CONSUMPTION_W,
    SETTING_PV_OPTIMISM_FACTOR,
    SETTING_WALLBOX_BLOCK_ENABLED,
    SETTING_EVENING_CONSUMPTION_W,
    DEFAULT_EVENING_CONSUMPTION_W,
    DEFAULT_ADDITIONAL_BATTERY_CAPACITY_KWH,
    DEFAULT_PV_FORECAST_ENABLED,
    DEFAULT_DAYTIME_CONSUMPTION_W,
    DEFAULT_NIGHTTIME_CONSUMPTION_W,
    DEFAULT_PV_OPTIMISM_FACTOR,
    DEFAULT_WALLBOX_BLOCK_ENABLED,
    GRID_MODE_NONE,
    GRID_MODE_SINGLE,
    GRID_MODE_SPLIT,
    # settings keys (entry.options)
    SETTING_SOC_MIN,
    SETTING_SOC_MAX,
    SETTING_MAX_CHARGE,
    SETTING_MAX_DISCHARGE,
    SETTING_PRICE_THRESHOLD,
    SETTING_VERY_EXPENSIVE_THRESHOLD,
    SETTING_EMERGENCY_SOC,
    SETTING_EMERGENCY_CHARGE,
    SETTING_PROFIT_MARGIN_PCT,
    SETTING_BATTERY_PACKS,
    SETTING_PEAK_FACTOR,
    SETTING_PEAK_PROTECT_START,
    SETTING_PEAK_PROTECT_END,
    SETTING_VALLEY_FACTOR,
    SETTING_VERY_CHEAP_PRICE,
    # defaults
    DEFAULT_SOC_MIN,
    DEFAULT_SOC_MAX,
    DEFAULT_MAX_CHARGE,
    DEFAULT_MAX_DISCHARGE,
    DEFAULT_PRICE_THRESHOLD,
    DEFAULT_VERY_EXPENSIVE_THRESHOLD,
    DEFAULT_EMERGENCY_SOC,
    DEFAULT_EMERGENCY_CHARGE,
    DEFAULT_PROFIT_MARGIN_PCT,
    DEFAULT_BATTERY_PACKS,
    DEFAULT_PEAK_FACTOR,
    DEFAULT_PEAK_PROTECT_START,
    DEFAULT_PEAK_PROTECT_END,
    DEFAULT_VALLEY_FACTOR,
    # modes
    AI_MODE_AUTOMATIC,
    AI_MODE_SUMMER,
    AI_MODE_WINTER,
    AI_MODE_MANUAL,
    MANUAL_STANDBY,
    MANUAL_CHARGE,
    MANUAL_DISCHARGE,
    # statuses
    STATUS_OK,
    STATUS_SENSOR_INVALID,
    AI_STATUS_STANDBY,
    AI_STATUS_CHARGE_SURPLUS,
    AI_STATUS_COVER_DEFICIT,
    AI_STATUS_EXPENSIVE_DISCHARGE,
    AI_STATUS_VERY_EXPENSIVE_FORCE,
    AI_STATUS_EMERGENCY_CHARGE,
    AI_STATUS_MANUAL,
    RECO_STANDBY,
    RECO_CHARGE,
    RECO_DISCHARGE,
    RECO_EMERGENCY,
    ZENDURE_MODE_INPUT,
    ZENDURE_MODE_OUTPUT,
    CONF_DEVICE_PROFILE,
    DEFAULT_DEVICE_PROFILE,
    CONF_INSTALLED_PV_WP,
    CONF_PROFILE_OVERRIDES,
    DEFAULT_INSTALLED_PV_WP,
)

from .device_profiles import DEVICE_PROFILES, merge_profile_with_overrides
from .decision_engine import (
    DecisionEngine, DecisionContext, DecisionResult, PricePoint, NightWindowController,
    EMERGENCY_RELEASE_MARGIN, BYD_SOFT_MAX_W, BYD_SOFT_MIN_W, byd_charge_block,
    regulated_discharge_running,
)
from .device_split import DeviceView, can_charge, can_discharge, split_power
from .byd_manager import BydNightChargeManager
from .utils import _to_float

_LOGGER = logging.getLogger(__name__)
STORE_VERSION = 1

# NightWindowController-Reasons, die eine Zendure-Entladepause im GO-Fenster
# bedeuten (siehe decision_engine.py). Für die Nachtladung-Ampel: "gelb", wenn
# keine Ladung stattfand, aber mindestens einer dieser Gründe griff.
_NIGHT_PAUSE_REASONS = frozenset({
    "night_charge_byd_discharging",
    "night_charge_no_capacity",
    "night_bridge_discharge_protection",
    "night_charge_pause",
    "night_guard_byd_charging",
    "night_guard_wallbox",
})


def _iso_or_none(val) -> str | None:
    """Konvertiert einen datetime-Wert oder ISO-String in UTC-ISO-String, sonst None."""
    try:
        if not val:
            return None
        dt = dt_util.parse_datetime(str(val))
        return dt_util.as_utc(dt).isoformat() if dt else None
    except Exception:
        return None




class _HysteresisState:
    """Hysteresis-Tracker: verzögert ON- und OFF-Übergänge.

    delay_on_s  – Signal muss >= threshold für diese Dauer anliegen, bevor active=True.
    delay_off_s – Signal muss < threshold für diese Dauer anliegen, bevor active=False.
    threshold   – Aktivierungsschwelle in W.
    """

    def __init__(self, delay_on_s: float, delay_off_s: float, threshold: float = 80.0) -> None:
        self.delay_on_s = delay_on_s
        self.delay_off_s = delay_off_s
        self.threshold = threshold
        self.active = False
        self._pending_since: datetime | None = None

    def update(self, value: float, now: datetime) -> bool:
        """Wert einspeisen, hysterese-gefilterten Zustand zurückgeben."""
        above = value >= self.threshold
        if self.active:
            if not above:
                if self._pending_since is None:
                    self._pending_since = now
                elif (now - self._pending_since).total_seconds() >= self.delay_off_s:
                    self.active = False
                    self._pending_since = None
            else:
                self._pending_since = None
        else:
            if above:
                if self._pending_since is None:
                    self._pending_since = now
                elif (now - self._pending_since).total_seconds() >= self.delay_on_s:
                    self.active = True
                    self._pending_since = None
            else:
                self._pending_since = None
        return self.active


@dataclass
class SelectedEntities:
    soc: str
    pv: str
    price_export: str | None
    price_now: str | None
    ac_mode: str
    input_limit: str
    output_limit: str
    battery_ac_power: str
    additional_battery_charge: str | None
    additional_battery_discharge: str | None
    wallbox_power: str | None

    soc_limit: str | None

    grid_mode: str
    grid_power: str | None
    grid_import: str | None
    grid_export: str | None
    grid_fast: str | None                  # schneller Netzsensor (+Bezug / −Einspeisung), optional

    # PV-Forecast-basierte Nachtladung (v3.2)
    pv_forecast: str | None
    pv_daily_yield: str | None             # PV Tagesertrag (kWh) für Forecast-Fallback
    additional_battery_soc: str | None
    additional_battery_mode: str | None    # input_select für BYD-Steuerung (optional)
    additional_battery_power: str | None   # input_number für BYD-Leistung (optional)


@dataclass
class _ZendureDevice:
    """Ein Zendure-Gerät (Phase 6). Gerät 1 nutzt die alten Persist-Schlüssel."""
    key: str
    prefix: str
    soc: str
    ac_mode: str
    input_limit: str
    output_limit: str
    battery_ac_power: str
    soc_limit: str | None
    zensdk_host: str | None
    # Entities am selben Gerät (Geräteregister von zendure_ha), einmal gesucht
    lookup_done: bool = False
    connection_entity_id: str | None = None
    calibration_entity_id: str | None = None
    pack_num_entity_id: str | None = None
    health: str = "unknown"            # ok|offline|unknown
    # Wächter smartMode
    sn: str | None = None
    sm_task: asyncio.Task | None = None
    sm_last_check: datetime | None = None
    sm_value: int | None = None
    sm_last_ok: datetime | None = None
    sm_fix_count: int = 0
    sm_fail_count: int = 0
    sm_confirm_pending: bool = False
    sm_gave_up: bool = False
    last_output_value: int | None = None
    # Werte des laufenden Zyklus
    soc_val: float | None = None
    soc_limit_val: int | None = None
    capacity_kwh: float = 0.0
    discharge_blocked: bool = False
    set_in_w: int = 0
    set_out_w: int = 0

    def pkey(self, name: str) -> str:
        return f"{self.prefix}{name}"

    def flag(self, name: str) -> str:
        return name if self.key == "1" else f"{name}_{self.key}"


@dataclass
class _CycleState:
    """Interner Zustand eines Update-Zyklus — wird durch Teilmethoden gereicht."""
    now: datetime
    soc: float
    pv_w: float
    battery_capacity_kwh: float
    delta_kwh: float
    profile: dict
    soc_min: float
    soc_max: float
    resume_margin: float
    max_charge: float
    max_discharge: float
    profile_max_in: float
    profile_max_out: float
    emergency_soc: float
    emergency_charge_w: float
    profit_margin_pct: float
    expensive_threshold: float
    very_expensive_threshold: float
    price_now: float | None
    price_points: list
    ai_mode: str
    manual_action: str
    grid_import: float
    grid_export: float
    additional_battery_charge_w: float
    additional_battery_discharge_w: float
    wallbox_active_w: float
    byd_charge_active: bool
    byd_discharge_active: bool
    wallbox_pv_active: bool
    wallbox_grid_active: bool
    pv_forecast_enabled: bool
    pv_forecast_kwh: float
    additional_battery_soc: float
    additional_battery_capacity_kwh: float
    pv_self_consumption_kwh: float
    bridge_kwh: float
    daily_consumption_kwh: float
    nighttime_kwh: float
    daily_avg_price: float | None
    current_peak_threshold: float | None
    current_valley_threshold: float | None
    peak_factor: float
    valley_factor: float
    very_cheap_price: float | None
    engine_health: str
    house_load: float
    season: str
    soc_limit: int | None
    evening_consumption_w: float = 500.0
    discharge_blocked_by_soc_min: bool = False
    grid_protect_active: bool = False
    cover_cap_w: float = 0.0
    cover_breakeven: float | None = None
    calibration_due: bool = False
    calibration_soc: float | None = None
    calibration_capacity_kwh: float | None = None
    calibration_device: str | None = None
    min_device_soc: float | None = None


# Kalibrierung so viele Tage vor Fälligkeit nachts vorziehen (mehrere Nächte Puffer,
# falls der Akku in einer Nacht nicht bis 100 % kommt)
CALIBRATION_LEAD_DAYS = 5

# Totzone der Netzwerte (W): Bezug darunter gilt als 0, Einspeisung darunter gilt als 0
GRID_EPSILON_IMPORT_W = 120.0
GRID_EPSILON_EXPORT_W = 40.0

# Netzzähler gilt als ausgefallen, wenn keiner der Zähler-Sensoren in dieser Zeit
# gemeldet hat. Die SMA-Sensoren melden im Ruhezustand nur alle 60 s → 2,5 Takte.
GRID_MAX_AGE_S = 150.0
# Schneller Netzsensor (optional): strengere Altersgrenze, Rückkehr erst nach N frischen Takten
GRID_FAST_MAX_AGE_S = 20.0
GRID_FAST_RECOVER_TICKS = 3
# Wächter smartMode (zenSDK, Phase 4 schlank): Abfrage-Abstand, HTTP-Timeout,
# Warnung erst nach N Fehlschlägen in Folge
ZENSDK_GUARD_INTERVAL_S = 60.0
ZENSDK_TIMEOUT_S = 5.0
ZENSDK_FAIL_WARN = 3
_ZENSDK_ERRORS = (
    aiohttp.ClientError, TimeoutError, AttributeError, KeyError, TypeError, ValueError,
)
# BYD_SOFT_*: siehe decision_engine.byd_charge_block
# Langsamer Zähler: Output höchstens so lange halten, bis ein neuer Messwert kommt
RAMP_HOLD_MAX_S = 60.0
# Absenkschutz Nachtladeziel: Ziel gilt als erreicht, wenn weniger als dieser Rest offen
# ist (entspricht der BYD-Stoppschwelle); ein neuer Plan wird ab diesem Bedarf gemerkt
NIGHT_FLOOR_TOLERANCE_KWH = 0.5


class ZendureSmartFlowCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry

        # --- Device profile selection ---
        self.device_profile_key = (
            entry.options.get(CONF_DEVICE_PROFILE)
            or entry.data.get(CONF_DEVICE_PROFILE)
            or DEFAULT_DEVICE_PROFILE
        )

        self._device_profile_cfg = DEVICE_PROFILES.get(
            self.device_profile_key,
            DEVICE_PROFILES[DEFAULT_DEVICE_PROFILE],
        )

        # runtime settings mirror of entry.options (used by number entities)
        self.runtime_settings: dict[str, Any] = dict(entry.options)

        self.entities = SelectedEntities(
            soc=str(entry.data[CONF_SOC_ENTITY]),
            pv=str(entry.data[CONF_PV_ENTITY]),
            battery_ac_power=str(
                entry.options.get(CONF_BATTERY_AC_POWER_ENTITY)
                or entry.data.get(CONF_BATTERY_AC_POWER_ENTITY, "")
            ),
            additional_battery_charge=entry.data.get(CONF_ADDITIONAL_BATTERY_CHARGE_ENTITY),
            additional_battery_discharge=entry.data.get(CONF_ADDITIONAL_BATTERY_DISCHARGE_ENTITY),
            wallbox_power=entry.data.get(CONF_WALLBOX_POWER_ENTITY),
            price_export=entry.data.get(CONF_PRICE_EXPORT_ENTITY),
            price_now=entry.data.get(CONF_PRICE_NOW_ENTITY),
            ac_mode=str(entry.data[CONF_AC_MODE_ENTITY]),
            input_limit=str(entry.data[CONF_INPUT_LIMIT_ENTITY]),
            output_limit=str(entry.data[CONF_OUTPUT_LIMIT_ENTITY]),
            soc_limit=entry.data.get(CONF_SOC_LIMIT_ENTITY),
            grid_mode=str(entry.data.get(CONF_GRID_MODE, GRID_MODE_NONE)),
            grid_power=entry.data.get(CONF_GRID_POWER_ENTITY),
            grid_import=entry.data.get(CONF_GRID_IMPORT_ENTITY),
            grid_export=entry.data.get(CONF_GRID_EXPORT_ENTITY),
            grid_fast=entry.data.get(CONF_GRID_FAST_ENTITY) or None,
            # PV-Forecast (v3.2)
            pv_forecast=entry.data.get(CONF_PV_FORECAST_ENTITY),
            pv_daily_yield=entry.data.get(CONF_PV_DAILY_YIELD_ENTITY),
            additional_battery_soc=entry.data.get(CONF_ADDITIONAL_BATTERY_SOC_ENTITY),
            additional_battery_mode=entry.data.get(CONF_ADDITIONAL_BATTERY_MODE_ENTITY),
            additional_battery_power=entry.data.get(CONF_ADDITIONAL_BATTERY_POWER_ENTITY),
        )

        # BYD-Steuerungs-Modus-Strings (konfigurierbar, Defaults: SMA-Modbus-Werte)
        _byd_charge_mode: str = entry.data.get(CONF_ADDITIONAL_BATTERY_CHARGE_MODE, "Laden")
        _byd_stop_mode: str = entry.data.get(CONF_ADDITIONAL_BATTERY_STOP_MODE, "Automatik")
        _byd_pause_mode: str = entry.data.get(CONF_ADDITIONAL_BATTERY_PAUSE_MODE, "Pause")
        self._byd_stop_mode = _byd_stop_mode

        self.runtime_mode: dict[str, Any] = {
            "ai_mode": AI_MODE_AUTOMATIC,
            "manual_action": MANUAL_STANDBY,
        }

        round_trip_efficiency = float(self._device_profile_cfg.get("ROUND_TRIP_EFFICIENCY", 0.90))
        self._night_controller = NightWindowController(round_trip_efficiency)
        self._engine = DecisionEngine(self._night_controller)
        # Hysterese-Tracker für BYD und Wallbox Koordination
        self._hys_byd_charge    = _HysteresisState(delay_on_s=15, delay_off_s=300, threshold=80.0)
        self._hys_byd_discharge = _HysteresisState(delay_on_s=15, delay_off_s=300, threshold=80.0)
        self._hys_wallbox_pv    = _HysteresisState(delay_on_s=25, delay_off_s=300, threshold=500.0)
        self._hys_wallbox_grid  = _HysteresisState(delay_on_s=5,  delay_off_s=300, threshold=7000.0)

        # Fehler-Flags für Log-Deduplizierung: pro Schlüssel nur einmal loggen,
        # bis der betroffene Pfad wieder fehlerfrei läuft (verhindert Log-Flut
        # bei persistenten Fehlern im 10-s-Zyklus)
        self._err_flags: set[str] = set()

        # Härtung: Zähler-Gültigkeit, Geräte-Gesundheit (ok|offline|unknown|partial), Stop-Merker
        self._grid_valid = True
        self._device_health = "unknown"
        self._stopping = False

        # Geräte (Phase 6): Gerät 1 aus den bisherigen Feldern, Gerät 2 optional.
        # Wächter smartMode (zenSDK) je Gerät nur aktiv, wenn ein Host eingetragen ist.
        def _host(key: str) -> str | None:
            return (entry.data.get(key) or "").strip() or None

        self._devices: list[_ZendureDevice] = [
            _ZendureDevice(
                key="1", prefix="",
                soc=self.entities.soc, ac_mode=self.entities.ac_mode,
                input_limit=self.entities.input_limit, output_limit=self.entities.output_limit,
                battery_ac_power=self.entities.battery_ac_power,
                soc_limit=self.entities.soc_limit, zensdk_host=_host(CONF_ZENSDK_HOST),
            )
        ]
        if all(entry.data.get(k) for k in DEVICE_2_REQUIRED):
            self._devices.append(
                _ZendureDevice(
                    key="2", prefix="dev2_",
                    soc=str(entry.data[CONF_SOC_ENTITY_2]),
                    ac_mode=str(entry.data[CONF_AC_MODE_ENTITY_2]),
                    input_limit=str(entry.data[CONF_INPUT_LIMIT_ENTITY_2]),
                    output_limit=str(entry.data[CONF_OUTPUT_LIMIT_ENTITY_2]),
                    battery_ac_power=str(entry.data[CONF_BATTERY_AC_POWER_ENTITY_2]),
                    soc_limit=entry.data.get(CONF_SOC_LIMIT_ENTITY_2) or None,
                    zensdk_host=_host(CONF_ZENSDK_HOST_2),
                )
            )
        # Einzelgerät des Aufteilers bei kleiner Leistung (Hysterese, nur im Speicher)
        self._split_single: str | None = None

        # Regelung 4.4.14: Zählerquelle (fast|base|none, None = noch nicht bestimmt),
        # BYD-Ladung (Sperre/Regelanteil), Zeitpunkt des letzten Output-Befehls
        self._grid_source: str | None = None
        self._fast_ok_ticks = 0
        self._hys_byd_charge_hard = _HysteresisState(delay_on_s=0, delay_off_s=300, threshold=BYD_SOFT_MAX_W)
        self._byd_charge_ticks = 0
        self._byd_discharge_block = False
        self._byd_charge_soft_w = 0.0
        self._last_output_change: datetime | None = None

        self._store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._persist: dict[str, Any] = {
            "runtime_mode": dict(self.runtime_mode),

            # last applied setpoints
            "last_set_mode": None,
            "last_set_input_w": None,
            "last_set_output_w": None,
            "prev_discharge_w": 0.0,
            "prev_charge_w": 0.0,

            # basic state
            "power_state": "idle",  # idle|charging|discharging
            "emergency_active": False,

            # analytics
            "trade_avg_charge_price": None,
            "trade_charged_kwh": 0.0,
            "prev_soc": None,

            "avg_charge_price": None,
            "charged_kwh": 0.0,
            "discharged_kwh": 0.0,
            "profit_eur": 0.0,
            "profit_today_eur": 0.0,
            "profit_today_date": None,
            "last_ts": None,

            # season detection (Option A)
            "season_mode": "winter",  # winter|summer
            "season_counter": 0,

            # BYD-Nachtlade-Zustand (BUG-010)
            "byd_night_active": False,
            "byd_discharge_paused": False,
            # Ampel-Zusammenfassung letzte Nacht (kombiniert Zendure+BYD)
            "night_summary": {"charged": False, "paused": False},
            "last_set_byd_power_w": None,
            "last_set_byd_power_ts": None,
            # PV-Tagesertrag Fallback History (v3.4)
            "pv_yield_history": [],
            "pv_yield_last_sun_state": None,

            # SOC_MIN-Hysterese
            "discharge_blocked_by_soc_min": False,
            "discharge_resume_soc": None,

            # debug
            "debug": "init",
        }

        # BYD-Manager (nach _persist, da er _persist als Referenz erhält)
        self._byd = BydNightChargeManager(
            hass=hass,
            entities=self.entities,
            persist=self._persist,
            runtime_settings=self.runtime_settings,
            charge_mode=_byd_charge_mode,
            stop_mode=_byd_stop_mode,
            pause_mode=_byd_pause_mode,
        )

        super().__init__(
            hass,
            _LOGGER,
            name="Battery SmartFlow AI",
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )

    async def _load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._persist.update(data)
            if "runtime_mode" in data and isinstance(data["runtime_mode"], dict):
                self.runtime_mode.update(data["runtime_mode"])
            # BUG-010: BYD-Zustand nach Neustart wiederherstellen
            self._byd.night_active = bool(data.get("byd_night_active", False))
            self._byd.discharge_paused = bool(data.get("byd_discharge_paused", False))
        # Nach Neustart immer alle Setpoints neu senden – Zendure hat sich zurückgesetzt
        for dev in self._devices:
            self._clear_setpoint_markers(dev)
        # SOC-Delta der Downtime nicht als Transaktion werten
        self._persist["prev_soc"] = None

    def _sync_persist(self) -> None:
        self._persist["runtime_mode"] = dict(self.runtime_mode)
        self._persist["byd_night_active"] = self._byd.night_active
        self._persist["byd_discharge_paused"] = self._byd.discharge_paused

    async def _save(self) -> None:
        """Sofortiges Speichern — nur für Moduswechsel und Shutdown."""
        self._sync_persist()
        await self._store.async_save(self._persist)

    def _schedule_save(self) -> None:
        """Verzögertes Speichern (60 s) — bündelt die 10-s-Zyklen statt einem
        Flash-Write pro Zyklus (~8 600/Tag). Store flusht offene Saves bei HA-Stop."""
        self._sync_persist()
        self._store.async_delay_save(self._data_to_save, 60)

    def _data_to_save(self) -> dict[str, Any]:
        return self._persist

    async def async_save_mode(self) -> None:
        """Persistiert Moduswechsel sofort — Neustart kurz nach Umschalten
        darf ai_mode/manual_action/season_override nicht verlieren."""
        await self._save()

    async def async_reset_byd_night_charge(self) -> None:
        """Erzwingt BYD-Sicherheitsstopp (z.B. bei Deaktivierung der PV-Nachtladung).

        Ohne diesen Reset bleibt der BYD-Modus bis 05:00 oder erneutem
        Einschalten auf "Laden", da _byd.update() nur bei aktivem
        Feature (pv_forecast_enabled) im Zyklus aufgerufen wird.
        """
        await self._byd.async_reset()
        # Sicherheitsstopp gilt auch für das gemerkte Nachtziel
        self._persist.pop("night_target_floor", None)
        await self._save()

    async def async_safe_stop(self, _event: Any = None) -> None:
        """Geordneter Stop (HA-Stop, Entladen/Reload des Eintrags): Entladung auf 0.

        Ohne laufende Regelung würde das Gerät den letzten Sollwert weiterfahren.
        Hilft nicht bei Pi- oder WLAN-Ausfall.
        """
        self._stopping = True
        for dev in self._devices:
            if dev.sm_task is not None and not dev.sm_task.done():
                dev.sm_task.cancel()
            # Merker löschen: die 0 muss auch dann rausgehen, wenn ein noch laufender
            # Schreibbefehl des Zyklus den Merker erst danach aktualisiert.
            self._persist[dev.pkey("last_set_output_w")] = None
            self._persist[dev.pkey("last_set_input_w")] = None
        # Je Gerät eigene Frist: ein hängendes Gerät darf das andere nicht blockieren
        for dev in self._devices:
            try:
                async with asyncio.timeout(5):
                    await self._set_output_limit(dev, 0)
                    await self._set_input_limit(dev, 0)
            except TimeoutError:
                _LOGGER.warning("Stop: Limits 0 für Gerät %s nicht innerhalb von 5 s bestätigt", dev.key)

    async def async_shutdown(self) -> None:
        await self.async_safe_stop()
        await super().async_shutdown()
        await self._save()

    def _state(self, entity_id: str | None) -> Any:
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        return st.state if st else None

    def _attr(self, entity_id: str | None, attr: str) -> Any:
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        if not st:
            return None
        return st.attributes.get(attr)

    def _get_active_profile(self) -> dict:
        overrides = self.entry.options.get(CONF_PROFILE_OVERRIDES, {})
        if not isinstance(overrides, dict):
            overrides = {}
        return merge_profile_with_overrides(self.device_profile_key, overrides)

    def _get_installed_pv_wp(self) -> float:
        try:
            # installed_pv_wp wird über den Reconfigure-Dialog in entry.data
            # gepflegt. Ein veralteter/0.0-Wert in entry.options darf das nicht
            # verdecken → options nur nutzen, wenn er aussagekräftig (> 0) ist.
            value = self.entry.options.get(CONF_INSTALLED_PV_WP)
            if not value:
                value = self.entry.data.get(CONF_INSTALLED_PV_WP, DEFAULT_INSTALLED_PV_WP)
            return float(value)
        except Exception:
            return float(DEFAULT_INSTALLED_PV_WP)

    def set_ai_mode(self, mode: str) -> None:
        self.runtime_mode["ai_mode"] = mode

    def set_manual_action(self, action: str) -> None:
        self.runtime_mode["manual_action"] = action

    # Setter-Prinzip: last_set_* erst NACH erfolgreichem Service-Call setzen.
    # Schlägt der Call fehl (Entität unavailable, Zendure offline), bleibt der
    # Cache auf dem alten Wert → automatischer Retry im nächsten Zyklus.

    def _warn_once(self, key: str, msg: str, *args) -> None:
        if key not in self._err_flags:
            self._err_flags.add(key)
            _LOGGER.warning(msg, *args)

    def _exception_once(self, key: str, msg: str) -> None:
        if key not in self._err_flags:
            self._err_flags.add(key)
            _LOGGER.exception(msg)

    async def _set_ac_mode(self, dev: _ZendureDevice, mode: str) -> None:
        current = self._state(dev.ac_mode)
        # Gelöschter Merker (Neustart, Gerät war offline) erzwingt das Neusenden,
        # auch wenn die Entity den Modus schon anzeigt.
        if current == mode and self._persist.get(dev.pkey("last_set_mode")) is not None:
            self._persist[dev.pkey("last_set_mode")] = mode
            return

        try:
            await self.hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": dev.ac_mode, "option": mode},
                blocking=True,
            )
            self._persist[dev.pkey("last_set_mode")] = mode
            self._err_flags.discard(dev.flag("set_ac_mode"))
        except Exception as err:  # noqa: BLE001
            self._warn_once(
                dev.flag("set_ac_mode"), "Gerät %s: AC-Modus %s konnte nicht gesetzt werden: %s",
                dev.key, mode, err,
            )

    def _limit_reported_matches(self, entity_id: str | None, val: int) -> bool:
        """True, wenn das Gerät den Wert meldet oder kein Zahlenwert vorliegt.

        Das Gerät kann eine Grenze selbst zurücksetzen (z. B. auf 0). Der Merker
        allein würde den Sollwert dann nie neu senden.
        """
        reported = _to_float(self._state(entity_id))
        return reported is None or int(round(reported, 0)) == val

    async def _set_input_limit(self, dev: _ZendureDevice, watts: float) -> None:
        val = 0 if self._stopping else int(round(float(watts), 0))
        if self._persist.get(dev.pkey("last_set_input_w")) == val and self._limit_reported_matches(
            dev.input_limit, val
        ):
            return
        try:
            await self.hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": dev.input_limit, "value": val},
                blocking=True,
            )
            self._persist[dev.pkey("last_set_input_w")] = val
            self._err_flags.discard(dev.flag("set_input"))
        except Exception as err:  # noqa: BLE001
            self._warn_once(
                dev.flag("set_input"), "Gerät %s: Input-Limit %d W konnte nicht gesetzt werden: %s",
                dev.key, val, err,
            )

    async def _set_output_limit(self, dev: _ZendureDevice, watts: float) -> None:
        # Nach dem Stop-Signal darf ein noch laufender Zyklus die 0 nicht überschreiben
        val = 0 if self._stopping else int(round(float(watts), 0))
        if self._persist.get(dev.pkey("last_set_output_w")) == val and self._limit_reported_matches(
            dev.output_limit, val
        ):
            return
        # Zeitpunkt des Sendens, nicht der Bestätigung: der Zähler kann die Reaktion
        # des Geräts schon melden, bevor der blockierende Call zurückkehrt. Ein
        # Neusenden desselben Werts (nach Offline) ändert nichts am Zähler und zählt nicht.
        # Gilt für jedes Gerät: der Zähler sieht die Summe.
        if val != dev.last_output_value:
            self._last_output_change = dt_util.utcnow()
            dev.last_output_value = val
        try:
            await self.hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": dev.output_limit, "value": val},
                blocking=True,
            )
            self._persist[dev.pkey("last_set_output_w")] = val
            self._err_flags.discard(dev.flag("set_output"))
        except Exception as err:  # noqa: BLE001
            self._warn_once(
                dev.flag("set_output"), "Gerät %s: Output-Limit %d W konnte nicht gesetzt werden: %s",
                dev.key, val, err,
            )

    def _get_setting(self, key: str, default: float) -> float:
        try:
            val = self.entry.options.get(key, default)
            return float(val)
        except Exception:
            return float(default)

    def _get_grid(self) -> tuple[float | None, float | None]:
        """
        Returns (import_w, export_w).
        import_w > 0 means importing from grid
        export_w > 0 means exporting to grid

        Ist ein schneller Netzsensor konfiguriert, hat er Vorrang, solange er
        frisch ist; sonst gelten die Basis-Sensoren (Rückfall). Einmal pro Takt aufrufen.
        """
        fast = self.entities.grid_fast
        if not fast or self.entities.grid_mode == GRID_MODE_NONE:
            return self._get_grid_base()

        gp = _to_float(self._state(fast), None)
        fast_ok = gp is not None and self._is_fresh(fast, max_age_s=GRID_FAST_MAX_AGE_S)
        self._fast_ok_ticks = self._fast_ok_ticks + 1 if fast_ok else 0
        # Nach einem Rückfall erst zurück, wenn der Sensor mehrere Takte stabil war
        if fast_ok and (
            self._grid_source in (None, "fast") or self._fast_ok_ticks >= GRID_FAST_RECOVER_TICKS
        ):
            self._set_grid_source("fast")
            gp = float(gp)
            return (gp, 0.0) if gp >= 0 else (0.0, abs(gp))

        result = self._get_grid_base()
        self._set_grid_source("base" if result[0] is not None else "none")
        return result

    def _set_grid_source(self, source: str) -> None:
        if source != self._grid_source:
            if self._grid_source is not None:
                _LOGGER.warning("Netzzähler-Quelle wechselt: %s → %s", self._grid_source, source)
            self._grid_source = source

    def _get_grid_base(self) -> tuple[float | None, float | None]:
        """Basis-Zähler (Single oder Split) mit Altersgrenze GRID_MAX_AGE_S."""
        mode = self.entities.grid_mode

        if mode == GRID_MODE_NONE:
            return None, None

        if mode == GRID_MODE_SINGLE and self.entities.grid_power:
            gp = _to_float(self._state(self.entities.grid_power), None)
            if gp is None or not self._is_fresh(self.entities.grid_power):
                return None, None
            gp = float(gp)
            if gp >= 0:
                return gp, 0.0
            return 0.0, abs(gp)

        if mode == GRID_MODE_SPLIT and self.entities.grid_import and self.entities.grid_export:
            gi = _to_float(self._state(self.entities.grid_import), None)
            ge = _to_float(self._state(self.entities.grid_export), None)
            if gi is None or ge is None:
                return None, None
            # Beide Sensoren hängen am selben Zähler; steht einer lange auf
            # demselben Wert (z. B. Export 0), reicht die Meldung des anderen.
            if not self._is_fresh(self.entities.grid_import, self.entities.grid_export):
                return None, None
            return float(gi), float(ge)

        return None, None

    def _is_fresh(self, *entity_ids: str, max_age_s: float = GRID_MAX_AGE_S) -> bool:
        """True, wenn mindestens eine der Entities innerhalb von max_age_s gemeldet hat."""
        now = dt_util.utcnow()
        for entity_id in entity_ids:
            st = self.hass.states.get(entity_id)
            if st is None:
                continue
            ts = getattr(st, "last_reported", None) or st.last_updated
            if (now - ts).total_seconds() <= max_age_s:
                return True
        return False

    def _night_target_floor(self, now: datetime) -> float | None:
        """Höchstes Nachtladeziel dieser Nacht, solange noch nicht erreicht (sonst None)."""
        f = self._persist.get("night_target_floor")
        if (
            not isinstance(f, dict)
            or not (0 <= now.hour < 5)
            or f.get("date") != now.date().isoformat()
            or f.get("reached")
            or float(f.get("kwh", 0.0) or 0.0) <= 0.0
        ):
            return None
        return float(f["kwh"])

    def _update_night_target_floor(self, now: datetime) -> None:
        """Absenkschutz für das Nachtladeziel: merkt sich das höchste geplante Ziel
        (gespeicherte Energie) und gibt es frei, sobald es erreicht ist. Persistiert,
        damit ein Neustart in der Nacht das Ziel nicht verliert."""
        if not (0 <= now.hour < 5):
            self._persist.pop("night_target_floor", None)
            return
        a = self._night_controller.last_assessment
        if a is None:  # manuelles Laden/Entladen im Fenster: Ziel unverändert lassen
            return
        day = now.date().isoformat()
        f = self._persist.get("night_target_floor")
        if not isinstance(f, dict) or f.get("date") != day:
            f = {"date": day, "kwh": 0.0, "reached": True}
        usable = a.target_total_kwh - a.charge_needed_kwh
        if f.get("reached"):
            # Kein aktives Ziel: nur einen echten Ladeplan merken (auch einen neuen nach
            # dem Erreichen). Ohne Bedarf bleibt nächtliches Entladen möglich.
            if a.charge_needed_kwh >= NIGHT_FLOOR_TOLERANCE_KWH:
                f = {"date": day, "kwh": round(a.target_total_kwh, 3), "reached": False}
        elif float(f["kwh"]) - usable < NIGHT_FLOOR_TOLERANCE_KWH:
            # Toleranz wie beim BYD-Stopp (byd_charge < 0.5 kWh), sonst bliebe ein Rest
            # offen und das Ziel gälte bis 05:00 als nicht erreicht
            f["reached"] = True
        else:
            f["kwh"] = round(max(float(f["kwh"]), a.target_total_kwh), 3)
        self._persist["night_target_floor"] = f

    def _update_byd_charge_block(self, byd_charge_raw: float, now: datetime) -> None:
        """Sperre/Regelanteil der BYD-Ladung, siehe decision_engine.byd_charge_block.
        Entladung läuft = vorige Entscheidung war Eigenverbrauchs-Entladung mit Output > 0.
        BYD auf Automatik = Modus-Entity steht auf dem Stopp-/Automatik-Modus (ohne
        Modus-Entity gilt die alte Regel)."""
        recently_large = self._hys_byd_charge_hard.update(byd_charge_raw, now)
        small = byd_charge_raw > BYD_SOFT_MIN_W
        self._byd_charge_ticks = self._byd_charge_ticks + 1 if small else 0
        discharging = regulated_discharge_running(
            self._persist.get("prev_reason"), float(self._persist.get("prev_discharge_w", 0.0) or 0.0)
        )
        mode_entity = self.entities.additional_battery_mode
        byd_auto = bool(mode_entity) and self._state(mode_entity) == self._byd_stop_mode
        self._byd_discharge_block, self._byd_charge_soft_w = byd_charge_block(
            byd_charge_raw, self._byd_charge_ticks, recently_large, discharging, byd_auto,
        )

    def _hold_ramp_on_slow_meter(self, decision: DecisionResult) -> DecisionResult:
        """Auf dem langsamen Zähler den Output nur erhöhen, wenn seit dem letzten
        Stellbefehl ein neuer Messwert gemeldet wurde. Sonst legt der Regler jeden
        Takt auf demselben alten Wert nach und schwingt über. Senken bleibt frei."""
        if (
            self._grid_source == "fast"
            or self._last_output_change is None
            or self.entities.grid_mode == GRID_MODE_NONE
            or decision.ac_mode != "output"
        ):
            return decision
        prev = float(self._persist.get("prev_discharge_w", 0.0) or 0.0)
        if prev <= 0.0 or float(decision.discharge_w or 0.0) <= prev:
            return decision
        if (dt_util.utcnow() - self._last_output_change).total_seconds() >= RAMP_HOLD_MAX_S:
            return decision
        # Maßgeblich ist der Sensor, der den Bezug liefert. Der Export-Sensor meldet
        # unabhängig davon turnusmäßig und sagt nichts über den Bezug aus.
        meter = (
            self.entities.grid_import
            if self.entities.grid_mode == GRID_MODE_SPLIT
            else self.entities.grid_power
        )
        st = self.hass.states.get(meter) if meter else None
        if st is None:
            return decision
        ts = getattr(st, "last_reported", None) or st.last_updated
        if ts > self._last_output_change:
            return decision
        return dataclasses.replace(decision, discharge_w=prev)

    def _lookup_device_entities(self, dev: _ZendureDevice) -> None:
        """Sucht connection_status, next_calibration und pack_num am Gerät des SoC-Sensors."""
        if dev.lookup_done:
            return
        reg = er.async_get(self.hass)
        soc_entry = reg.async_get(dev.soc)
        if soc_entry is None or soc_entry.device_id is None:
            return
        for e in er.async_entries_for_device(reg, soc_entry.device_id):
            if e.entity_id.endswith("_connection_status"):
                dev.connection_entity_id = e.entity_id
            elif e.entity_id.endswith("_next_calibration"):
                dev.calibration_entity_id = e.entity_id
            elif e.entity_id.endswith("_pack_num"):
                dev.pack_num_entity_id = e.entity_id
        # Erst fertig, wenn alle drei gefunden sind; zendure_ha legt Entities ggf. später an
        dev.lookup_done = None not in (
            dev.connection_entity_id, dev.calibration_entity_id, dev.pack_num_entity_id
        )

    def _update_device_health(self) -> None:
        """Wertet sensor.*_connection_status (zendure_ha) je Gerät aus.

        zendure_ha setzt Entities nie auf "unavailable"; der Status 0 ist das
        einzige Offline-Signal. Kommt ein Gerät zurück, werden seine Sollwerte
        neu gesendet, weil unklar ist, was während des Ausfalls ankam.
        """
        for dev in self._devices:
            self._lookup_device_entities(dev)
            raw = _to_float(self._state(dev.connection_entity_id), None)
            health = "unknown" if raw is None else "offline" if raw == 0 else "ok"
            if health == "offline":
                self._warn_once(dev.flag("device_offline"), "Zendure-Gerät %s offline (connection_status 0)", dev.key)
            elif dev.health == "offline":
                _LOGGER.warning("Zendure-Gerät %s wieder erreichbar — Sollwerte werden neu gesendet", dev.key)
                self._err_flags.discard(dev.flag("device_offline"))
                self._clear_setpoint_markers(dev)
            dev.health = health
        healths = {d.health for d in self._devices}
        self._device_health = healths.pop() if len(healths) == 1 else (
            "partial" if "offline" in healths else "ok" if healths == {"ok", "unknown"} else "unknown"
        )

    def _clear_setpoint_markers(self, dev: _ZendureDevice) -> None:
        self._persist[dev.pkey("last_set_mode")] = None
        self._persist[dev.pkey("last_set_input_w")] = None
        self._persist[dev.pkey("last_set_output_w")] = None

    # -------------------------------------------------
    # Wächter smartMode (zenSDK, Phase 4 schlank)
    # -------------------------------------------------
    # Die Sollwerte laufen weiter über die zendure_ha-Entities. Der Wächter hält nur
    # smartMode auf 1 (Gerät schreibt dann nicht ins Flash). Nach einem Neustart des
    # Geräts gilt wieder der Flash-Wert (0); dann wird 1 gesetzt und alle Sollwerte
    # werden neu gesendet. Fehler des Wächters greifen nie in die Regelung ein.

    def _schedule_smartmode_guard(self, now: datetime) -> None:
        if self._stopping:
            return
        for dev in self._devices:
            if not dev.zensdk_host:
                continue
            if dev.sm_task is not None and not dev.sm_task.done():
                continue
            if (
                dev.sm_last_check is not None
                and (now - dev.sm_last_check).total_seconds() < ZENSDK_GUARD_INTERVAL_S
            ):
                continue
            dev.sm_last_check = now
            dev.sm_task = self.hass.async_create_background_task(
                self._smartmode_guard(dev), f"{DOMAIN}_smartmode_guard_{dev.key}"
            )

    def _zensdk_serial(self, dev: _ZendureDevice) -> str | None:
        """Seriennummer des Geräts am SOC-Sensor (Geräteregister von zendure_ha)."""
        if dev.sn is None:
            soc_entry = er.async_get(self.hass).async_get(dev.soc)
            if soc_entry is not None and soc_entry.device_id is not None:
                device = dr.async_get(self.hass).async_get(soc_entry.device_id)
                if device is not None and device.serial_number:
                    dev.sn = device.serial_number
        return dev.sn

    def _smartmode_failed(self, dev: _ZendureDevice, what: str, err: Exception) -> None:
        dev.sm_fail_count += 1
        if dev.sm_fail_count >= ZENSDK_FAIL_WARN:
            self._warn_once(
                dev.flag("zensdk_unreachable"),
                "Wächter smartMode Gerät %s: %s fehlgeschlagen (%d-mal in Folge): %r",
                dev.key, what, dev.sm_fail_count, err,
            )

    async def _smartmode_guard(self, dev: _ZendureDevice) -> None:
        session = async_get_clientsession(self.hass)
        base = f"http://{dev.zensdk_host}/properties"
        try:
            async with asyncio.timeout(ZENSDK_TIMEOUT_S):
                async with session.get(f"{base}/report") as resp:
                    resp.raise_for_status()
                    payload = await resp.json(content_type=None)
            smart_mode = int(payload["properties"]["smartMode"])
            report_sn = payload.get("sn")
        except _ZENSDK_ERRORS as err:
            self._smartmode_failed(dev, "Lesen", err)
            return

        dev.sm_value = smart_mode
        dev.sm_last_ok = dt_util.now()
        dev.sm_fail_count = 0
        if dev.flag("zensdk_unreachable") in self._err_flags:
            self._err_flags.discard(dev.flag("zensdk_unreachable"))
            _LOGGER.warning("Wächter smartMode Gerät %s: wieder erreichbar", dev.key)

        if smart_mode != 0:
            dev.sm_confirm_pending = False
            dev.sm_gave_up = False
            self._err_flags.discard(dev.flag("zensdk_not_applied"))
            return
        if self._stopping or dev.sm_gave_up:
            return
        if dev.sm_confirm_pending:
            # Korrektur kam an (success), Gerät meldet trotzdem weiter 0
            dev.sm_confirm_pending = False
            dev.sm_gave_up = True
            self._warn_once(
                dev.flag("zensdk_not_applied"),
                "Wächter smartMode Gerät %s: nach der Korrektur weiter 0 – keine weiteren "
                "Versuche, bis das Gerät 1 meldet", dev.key,
            )
            return

        sn = self._zensdk_serial(dev)
        if not sn:
            self._warn_once(
                dev.flag("zensdk_no_sn"),
                "Wächter smartMode Gerät %s: keine Seriennummer im Geräteregister", dev.key,
            )
            return
        if report_sn and report_sn != sn:
            self._warn_once(
                dev.flag("zensdk_sn_mismatch"),
                "Wächter smartMode Gerät %s: Host %s meldet SN %s, erwartet %s – kein Schreiben",
                dev.key, dev.zensdk_host, report_sn, sn,
            )
            return

        try:
            async with asyncio.timeout(ZENSDK_TIMEOUT_S):
                async with session.post(
                    f"{base}/write", json={"sn": sn, "properties": {"smartMode": 1}}
                ) as resp:
                    resp.raise_for_status()
                    result = await resp.json(content_type=None)
            if not isinstance(result, dict) or not result.get("success"):
                raise ValueError(f"Antwort {result!r}")
        except _ZENSDK_ERRORS as err:
            self._smartmode_failed(dev, "Schreiben", err)
            return

        dev.sm_fix_count += 1
        _LOGGER.warning(
            "Wächter smartMode Gerät %s: war 0 (Gerät vermutlich neu gestartet), auf 1 gesetzt; "
            "Sollwerte werden neu gesendet", dev.key,
        )
        self._clear_setpoint_markers(dev)
        # Im nächsten Zyklus erneut lesen, um die Korrektur zu bestätigen
        dev.sm_confirm_pending = True
        dev.sm_last_check = None

    def _get_price_now(self) -> float | None:
        if self.entities.price_now:
            p = _to_float(self._state(self.entities.price_now), None)
            if p is not None:
                return float(p)
        return None

    def _price_now_from_points(self, price_points: list, now: datetime) -> float | None:
        """Aktueller Preis aus dem laufenden Slot der Preisreihe (P1.1).

        Eine Quelle, konsistente Einheit (€/kWh, bereits normalisiert). Gibt None
        zurück, wenn kein Slot now enthält → Aufrufer nutzt den price_now-Sensor.
        """
        for p in price_points:
            if p.start <= now < p.end:
                return float(p.price)
        return None

    def _calibration_info(self, now: datetime) -> tuple[_ZendureDevice | None, datetime | None]:
        """Fälliges Gerät (Termin binnen CALIBRATION_LEAD_DAYS) mit dem frühesten Termin.

        Höchstens ein Gerät pro Nacht; das zweite folgt in einer späteren Nacht
        (5 Tage Vorlauf). Ohne Termin (Sensor leer) ist ein Gerät nicht fällig.
        """
        best: tuple[_ZendureDevice | None, datetime | None] = (None, None)
        for dev in self._devices:
            self._lookup_device_entities(dev)
            # Offline kann das Gerät nicht laden; die Kalibrier-Regel würde sonst die
            # ganze Nachtladung blockieren (Ladung nur an dieses Gerät)
            if dev.health == "offline":
                continue
            next_cal = dt_util.parse_datetime(str(self._state(dev.calibration_entity_id) or ""))
            if next_cal is None or next_cal - now > timedelta(days=CALIBRATION_LEAD_DAYS):
                continue
            if best[1] is None or next_cal < best[1]:
                best = (dev, next_cal)
        return best

    def _get_soc_limit(self, entity_id: str | None) -> int | None:
        if not entity_id:
            return None
        raw = self._state(entity_id)
        val = _to_float(raw, None)
        if val is None:
            return None
        try:
            return int(val)
        except Exception:
            return None

    def _update_discharge_resume_hysteresis(
        self,
        soc: float,
        soc_min: float,
        resume_margin: float,
        prefix: str = "",
    ) -> bool:
        """Hysterese für Entlade-Freigabe um soc_min: verhindert Flattern an der SOC_MIN-Grenze.

        Je Gerät (Phase 6); Gerät 1 nutzt die alten Schlüssel (prefix "")."""
        blocked = bool(self._persist.get(f"{prefix}discharge_blocked_by_soc_min", False))
        effective_resume_soc = float(soc_min) + max(0.0, float(resume_margin))

        if float(soc) <= float(soc_min):
            blocked = True
        elif float(soc) >= effective_resume_soc:
            blocked = False

        self._persist[f"{prefix}discharge_blocked_by_soc_min"] = blocked
        self._persist[f"{prefix}discharge_resume_soc"] = effective_resume_soc

        return blocked

    def _stable_iso_minute(self, value: datetime | None) -> str | None:
        # PalmManiac 4.2.0-Beta2: Zeitstempel auf volle Minute runden, damit
        # Sekunden-/Microsecond-Jitter keine zusätzlichen Recorder-Einträge erzeugt.
        if value is None:
            return None
        try:
            dt = dt_util.as_local(value).replace(second=0, microsecond=0)
            return dt.isoformat()
        except Exception:
            return None

    def _get_battery_capacity(self) -> float:
        pack_capacity = _to_float(self.entry.data.get(CONF_PACK_CAPACITY_KWH), 0.0)

        packs = self._get_setting(
            SETTING_BATTERY_PACKS,
            DEFAULT_BATTERY_PACKS,
        )

        try:
            packs = int(packs)
        except Exception:
            packs = DEFAULT_BATTERY_PACKS

        if pack_capacity <= 0 or packs <= 0:
            return 0.0

        return pack_capacity * packs

    def _parse_price_points(self, now) -> list[PricePoint]:
        """
        Universal price parser (production hardened).

        Supports:
        - Tibber (attributes.data[])
        - Octopus (attributes.rates[])
        - Octopus Germany (unit_rate_forecast[])
        - EPEX style exports
        - Generic 15min APIs

        Handles:
        - Mixed timezones (UTC / CET)
        - Broken Octopus slots (end <= start)
        - DST edge cases
        """

        if not self.entities.price_export:
            return []

        st = self.hass.states.get(self.entities.price_export)
        if not st:
            return []

        attrs = st.attributes or {}

        raw = (
            attrs.get("rates")
            or attrs.get("data")
            or attrs.get("unit_rate_forecast")
        )

        if not raw:
            # Fallback: Octopus Go / SmartControl static timeslots
            # Format: [{name, rate (cents/kWh as str), activation_rules: [{from_time, to_time}]}]
            timeslots_raw = attrs.get("timeslots")
            if not isinstance(timeslots_raw, list) or not timeslots_raw:
                return []

            def _parse_t(s: str) -> dtime | None:
                try:
                    p = s.split(":")
                    return dtime(int(p[0]), int(p[1]), int(p[2]))
                except Exception:
                    return None

            slots: list[tuple[dtime, dtime, float]] = []
            for slot in timeslots_raw:
                try:
                    price = float(slot.get("rate", "0")) / 100.0  # cents → €
                except (ValueError, TypeError):
                    continue
                for rule in slot.get("activation_rules", []):
                    ft = _parse_t(rule.get("from_time", "00:00:00"))
                    tt = _parse_t(rule.get("to_time", "00:00:00"))
                    if ft is not None and tt is not None:
                        slots.append((ft, tt, price))

            if not slots:
                return []

            tz = dt_util.get_default_time_zone()
            midnight = dtime(0, 0, 0)
            start_hour = now.astimezone(tz).replace(minute=0, second=0, microsecond=0)
            out: list[PricePoint] = []

            for h in range(24):
                t_start = start_hour + timedelta(hours=h)
                t_end = t_start + timedelta(hours=1)
                slot_time = t_start.time()

                for (ft, tt, price) in slots:
                    if tt == midnight:
                        match = slot_time >= ft
                    elif ft < tt:
                        match = ft <= slot_time < tt
                    else:  # crosses midnight
                        match = slot_time >= ft or slot_time < tt
                    if match:
                        out.append(PricePoint(start=t_start, end=t_end, price=price))
                        break

            out.sort(key=lambda x: x.start)
            return out

        if isinstance(raw, dict):
            raw = raw.get("rates") or raw.get("data") or raw.get("timeslots")

        if not isinstance(raw, list):
            return []

        tz = dt_util.get_default_time_zone()

        def normalize(dt):
            if not dt:
                return None
            if dt.tzinfo is None:
                return dt.replace(tzinfo=tz)
            return dt.astimezone(tz)

        now = normalize(now)

        out: list[PricePoint] = []

        for item in raw:
            if not isinstance(item, dict):
                continue

            # Octopus Germany unit_rate_forecast format
            if "validFrom" in item and "validTo" in item:
                start = item.get("validFrom")
                end = item.get("validTo")

                cents = None
                uinfo = item.get("unitRateInformation") or {}
                rates_list = uinfo.get("rates") or []
                if rates_list and isinstance(rates_list[0], dict):
                    cents = _to_float(
                        rates_list[0].get("latestGrossUnitRateCentsPerKwh"),
                        None,
                    )

                if not start or not end or cents is None:
                    continue

                t_start = normalize(dt_util.parse_datetime(str(start)))
                t_end = normalize(dt_util.parse_datetime(str(end)))

                if not t_start or not t_end:
                    continue

                if t_end <= t_start:
                    continue

                # Vergangene Slots bewusst NICHT verwerfen: die volle Tagesreihe
                # ist die stabile Basis für die Schwellen-Ableitung (P1.2). Die
                # zukunftsbasierte Slot-Auswahl filtert der Aufrufer/Engine selbst.

                price = float(cents) / 100.0  # cents -> €
                out.append(PricePoint(start=t_start, end=t_end, price=price))
                continue

            # Generic / Tibber / Octopus "rates" format
            start = (
                item.get("start_time")
                or item.get("starts_at")
                or item.get("start")
                or item.get("time")
            )

            end = (
                item.get("end_time")
                or item.get("ends_at")
                or item.get("end")
            )

            p = _to_float(
                item.get("price_per_kwh")
                or item.get("value_inc_vat")
                or item.get("value")
                or item.get("unit_rate")
                or item.get("price"),
                None,
            )

            if not start or p is None:
                continue

            t_start = normalize(dt_util.parse_datetime(str(start)))
            if not t_start:
                continue

            if end:
                t_end = normalize(dt_util.parse_datetime(str(end)))
                if not t_end:
                    continue
            else:
                t_end = t_start + timedelta(minutes=15)

            if t_end <= t_start:
                continue

            # Vergangene Slots bewusst behalten (volle Tagesreihe, P1.2).

            out.append(PricePoint(start=t_start, end=t_end, price=float(p)))

        out.sort(key=lambda x: x.start)

        # Einheiten-Normalisierung: Manche Quellen (z. B. Octopus SmartFlow
        # price_series) liefern ct/kWh in einem generischen data[]-Array, Tibber
        # dagegen €/kWh. Per Median-Magnitude erkennen und auf €/kWh
        # vereinheitlichen — >3 €/kWh ist physikalisch unmöglich → Werte sind ct.
        # (unit_rate_forecast/timeslots wurden oben bereits durch /100 normalisiert.)
        if out:
            median_price = statistics.median(p.price for p in out)
            if median_price > 3.0:
                out = [
                    PricePoint(start=p.start, end=p.end, price=p.price / 100.0)
                    for p in out
                ]

        return out

    def _derive_price_thresholds(self, price_points: list) -> dict | None:
        """Leitet Preis-Schwellen aus der Tagespreis-Reihe ab (EnWG 14a Modul 3).

        Statt fixer Defaults werden very_cheap / expensive / very_expensive als
        Perzentile der Stundenpreise (sensor.octopus_smartflow_price_series)
        bestimmt. Die Preisstufen sind für 2026 fix, daher ist die Reihe stabil.

        Returns None wenn zu wenige Preisdaten vorliegen (< 2 Slots).
        """
        prices = sorted(p.price for p in price_points)
        if len(prices) < 2:
            return None

        def _pct(q: float) -> float:
            idx = q * (len(prices) - 1)
            lo = int(idx)
            hi = min(lo + 1, len(prices) - 1)
            return prices[lo] + (prices[hi] - prices[lo]) * (idx - lo)

        return {
            "very_cheap": round(_pct(0.25), 4),       # günstigste Tarifstufe → laden
            "expensive": round(_pct(0.75), 4),        # oberes Quartil → entladen erwägen
            "very_expensive": round(_pct(0.95), 4),   # Peak-Stufe → Force-Discharge
        }

    def _season_detection(self, pv_w: float, export_w: float, now: datetime) -> str:
        """
        Season detection based on installed PV power.
        Slow anti-flip counter with relative thresholds.
        season_override = summer|winter überspringt die Auto-Detection (v4.3).
        """
        override = self.runtime_mode.get("season_override", "auto")
        if override in ("summer", "winter"):
            return override

        season = self._persist.get("season_mode", "winter")
        counter = int(self._persist.get("season_counter", 0))

        # Nachts wäre PV=0 dauerhaft winter_signal → Counter einfrieren
        if not (6 <= now.hour < 20):
            return season

        installed_pv_wp = self._get_installed_pv_wp()

        # Fallback for users without configured PV size yet
        if installed_pv_wp <= 0:
            summer_pv_threshold = 1100.0
            summer_export_threshold = 350.0
            winter_pv_threshold = 500.0
            winter_export_threshold = 140.0
        else:
            summer_pv_threshold = max(900.0, installed_pv_wp * 0.46)
            summer_export_threshold = max(300.0, installed_pv_wp * 0.15)

            winter_pv_threshold = max(450.0, installed_pv_wp * 0.22)
            winter_export_threshold = max(120.0, installed_pv_wp * 0.06)

        summer_signal = (
            pv_w > summer_pv_threshold
            and export_w > summer_export_threshold
        )

        winter_signal = (
            pv_w < winter_pv_threshold
            and export_w < winter_export_threshold
        )

        if summer_signal:
            counter += 1
        elif winter_signal:
            counter -= 1
        else:
            if counter > 0:
                counter -= 1
            elif counter < 0:
                counter += 1

        counter = max(-100, min(100, counter))

        thresh = 30
        if counter > thresh:
            season = "summer"
        elif counter < -thresh:
            season = "winter"

        self._persist["season_mode"] = season
        self._persist["season_counter"] = counter

        self._persist["season_thresholds"] = {
            "installed_pv_wp": installed_pv_wp,
            "summer_pv_threshold": summer_pv_threshold,
            "summer_export_threshold": summer_export_threshold,
            "winter_pv_threshold": winter_pv_threshold,
            "winter_export_threshold": winter_export_threshold,
            "counter": counter,
        }

        return season

    def _map_ai_status(self, ai_mode: str, action: str, reason: str) -> str:
        if ai_mode == AI_MODE_MANUAL:
            return AI_STATUS_MANUAL
        if action == "emergency":
            return AI_STATUS_EMERGENCY_CHARGE
        if action == "charge":
            return AI_STATUS_CHARGE_SURPLUS
        if action == "discharge":
            # 4.4.21: nur der Sehr-teuer-Zweig heißt "very_expensive_force"; Peak-Fenster
            # und adaptive Peaks sind teures Entladen (vorher alle drei gleich angezeigt)
            if "very_expensive" in reason:
                return AI_STATUS_VERY_EXPENSIVE_FORCE
            if "adaptive_peak" in reason or "grid_protect" in reason or "price" in reason:
                return AI_STATUS_EXPENSIVE_DISCHARGE
            return AI_STATUS_COVER_DEFICIT
        return AI_STATUS_STANDBY

    def _map_reco(self, action: str) -> str:
        if action == "charge":
            return RECO_CHARGE
        if action == "discharge":
            return RECO_DISCHARGE
        if action == "emergency":
            return RECO_EMERGENCY
        return RECO_STANDBY

    # --------------------------------------------------
    # Update-Zyklus — Teilmethoden
    # --------------------------------------------------

    def _sensor_invalid_payload(self) -> dict[str, Any]:
        """Minimales Payload bei nicht lesbaren Pflichtsensoren."""
        return {
            "status": STATUS_SENSOR_INVALID,
            "ai_status": AI_STATUS_STANDBY,
            "recommendation": RECO_STANDBY,
            "debug": "SENSOR_INVALID",
            "details": {
                "soc_raw": self._state(self.entities.soc),
                "pv_raw": self._state(self.entities.pv),
            },
            "decision_reason": "sensor_invalid",
            "next_action_time": None,
            "next_action_state": "none",
            "device_profile": self.device_profile_key,
            "season_mode": self._persist.get("season_mode", "winter"),
            "fault_level_status": "normal",
        }

    def _read_sensors(self, now: datetime) -> _CycleState | None:
        """Liest alle Sensoren und baut _CycleState.  Gibt None zurück wenn Pflichtsensoren fehlen."""
        pv = _to_float(self._state(self.entities.pv), None)
        if pv is None:
            return None
        pv_w = float(pv)

        agg = self._read_devices(self._get_battery_capacity())
        if agg is None:
            return None
        soc, battery_capacity_kwh = agg

        prev_soc  = self._persist.get("prev_soc")
        delta_kwh = 0.0
        if prev_soc is not None and battery_capacity_kwh > 0:
            delta_kwh = battery_capacity_kwh * ((soc - prev_soc) / 100.0)
        self._persist["prev_soc"] = soc

        profile       = self._get_active_profile()
        soc_min       = self._get_setting(SETTING_SOC_MIN,  profile.get("SOC_MIN",  DEFAULT_SOC_MIN))
        soc_max       = self._get_setting(SETTING_SOC_MAX,  profile.get("SOC_MAX",  DEFAULT_SOC_MAX))
        resume_margin = float(profile.get("SOC_DISCHARGE_RESUME_MARGIN", 3.0))

        max_charge    = self._get_setting(SETTING_MAX_CHARGE,    profile.get("MAX_CHARGE_W",    DEFAULT_MAX_CHARGE))
        max_discharge = self._get_setting(SETTING_MAX_DISCHARGE, profile.get("MAX_DISCHARGE_W", DEFAULT_MAX_DISCHARGE))
        profile_max_in  = float(profile.get("MAX_INPUT_W",  max_charge))
        profile_max_out = float(profile.get("MAX_OUTPUT_W", max_discharge))
        max_charge    = min(float(max_charge),    profile_max_in)
        max_discharge = min(float(max_discharge), profile_max_out)

        # Phase 6: Entlade-Hysterese je Gerät; mitlaufende Obergrenze = Einstellung
        # (je Gerät) × Zahl der Geräte, die gerade Leistung annehmen. Mit einem
        # Gerät Faktor 1, Verhalten wie 4.4.22.
        for dev in self._devices:
            if dev.soc_val is not None:
                dev.discharge_blocked = self._update_discharge_resume_hysteresis(
                    dev.soc_val, float(soc_min), resume_margin, prefix=dev.prefix,
                )
        if len(self._devices) > 1:
            views = self._device_views()
            f_in  = max(1, sum(1 for v in views if can_charge(v, float(soc_max))))
            f_out = max(1, sum(1 for v in views if can_discharge(v)))
            max_charge      *= f_in
            profile_max_in  *= f_in
            max_discharge   *= f_out
            profile_max_out *= f_out

        # Teures Fenster wird preis-getrieben aus der Reihe bestimmt (Budget
        # weiter unten). Zeitfenster nur als Fallback ohne Preisdaten.
        protect_start = int(self.runtime_settings.get(SETTING_PEAK_PROTECT_START, DEFAULT_PEAK_PROTECT_START))
        protect_end   = int(self.runtime_settings.get(SETTING_PEAK_PROTECT_END,   DEFAULT_PEAK_PROTECT_END))

        expensive         = self._get_setting(SETTING_PRICE_THRESHOLD,          DEFAULT_PRICE_THRESHOLD)
        very_expensive    = self._get_setting(SETTING_VERY_EXPENSIVE_THRESHOLD, DEFAULT_VERY_EXPENSIVE_THRESHOLD)
        emergency_soc     = self._get_setting(SETTING_EMERGENCY_SOC,            DEFAULT_EMERGENCY_SOC)
        emergency_w       = self._get_setting(SETTING_EMERGENCY_CHARGE,         DEFAULT_EMERGENCY_CHARGE)
        profit_margin_pct = self._get_setting(SETTING_PROFIT_MARGIN_PCT,        DEFAULT_PROFIT_MARGIN_PCT)

        ai_mode       = str(self.runtime_mode.get("ai_mode",       AI_MODE_AUTOMATIC))
        manual_action = str(self.runtime_mode.get("manual_action", MANUAL_STANDBY))

        grid_import, grid_export = self._get_grid()
        self._grid_valid = self.entities.grid_mode == GRID_MODE_NONE or (
            grid_import is not None and grid_export is not None
        )
        if grid_import is None or grid_export is None:
            grid_import = grid_export = 0.0
        grid_import = float(grid_import)
        grid_export = float(grid_export)
        # Totzone: Bezug unter GRID_EPSILON_IMPORT_W gilt als 0 (ruhige Regelung),
        # Einspeisung schon ab GRID_EPSILON_EXPORT_W (4.4.24: vorher 120 W, 30.11.
        # blieben so bis 98 W Einspeisung stehen; der Export-Guard 80 W griff nie)
        if grid_import > GRID_EPSILON_IMPORT_W and grid_export > GRID_EPSILON_EXPORT_W:
            if grid_import >= grid_export:
                grid_export = 0.0
            else:
                grid_import = 0.0
        if grid_import < GRID_EPSILON_IMPORT_W:
            grid_import = 0.0
        if grid_export < GRID_EPSILON_EXPORT_W:
            grid_export = 0.0

        try:
            price_points_full = self._parse_price_points(now)
            self._err_flags.discard("price_parse")
        except Exception:  # noqa: BLE001
            self._exception_once("price_parse", "Preis-Parsing fehlgeschlagen — Zyklus läuft ohne Preisdaten weiter")
            price_points_full = []

        # Engine bekommt weiterhin nur den aktuellen + zukünftige Slots
        # (unverändertes Verhalten der Slot-Auswahl).
        price_points = [p for p in price_points_full if p.end > now]

        # P1.1: price_now bevorzugt aus dem laufenden Slot der Preisreihe
        # (eine Quelle, konsistente Einheit €/kWh), Fallback auf den Sensor.
        price_now = self._price_now_from_points(price_points_full, now)
        if price_now is None:
            price_now = self._get_price_now()

        byd_charge_raw    = float(_to_float(self._state(self.entities.additional_battery_charge),    0.0) or 0.0)
        byd_discharge_raw = float(_to_float(self._state(self.entities.additional_battery_discharge), 0.0) or 0.0)
        wallbox_raw       = float(_to_float(self._state(self.entities.wallbox_power),                0.0) or 0.0)

        byd_charge_active    = self._hys_byd_charge.update(byd_charge_raw, now)
        byd_discharge_active = self._hys_byd_discharge.update(byd_discharge_raw, now)
        wallbox_pv_active    = self._hys_wallbox_pv.update(
            wallbox_raw if wallbox_raw < 7000.0 else 0.0, now
        )
        wallbox_grid_active  = self._hys_wallbox_grid.update(wallbox_raw, now)

        self._update_byd_charge_block(byd_charge_raw, now)

        additional_battery_charge_w   = byd_charge_raw    if byd_charge_active    else 0.0
        additional_battery_discharge_w = byd_discharge_raw if byd_discharge_active else 0.0
        wallbox_active_w               = wallbox_raw if (wallbox_pv_active or wallbox_grid_active) else 0.0

        pv_forecast_enabled = bool(
            self.runtime_settings.get(SETTING_PV_FORECAST_ENABLED, DEFAULT_PV_FORECAST_ENABLED)
        )
        self._byd.update_pv_yield_history()
        pv_forecast_kwh = self._byd.get_pv_forecast_kwh()

        additional_battery_soc_val = -1.0
        if self.entities.additional_battery_soc:
            raw_byd_soc = self._state(self.entities.additional_battery_soc)
            val_byd_soc = _to_float(raw_byd_soc, None)
            if val_byd_soc is not None:
                additional_battery_soc_val = float(val_byd_soc)

        additional_battery_capacity = float(
            self.entry.data.get(CONF_ADDITIONAL_BATTERY_CAPACITY_KWH, DEFAULT_ADDITIONAL_BATTERY_CAPACITY_KWH)
        )
        daytime_consumption_w   = float(self.runtime_settings.get(SETTING_DAYTIME_CONSUMPTION_W,   DEFAULT_DAYTIME_CONSUMPTION_W))
        nighttime_consumption_w = float(self.runtime_settings.get(SETTING_NIGHTTIME_CONSUMPTION_W, DEFAULT_NIGHTTIME_CONSUMPTION_W))
        evening_consumption_w   = float(self.runtime_settings.get(SETTING_EVENING_CONSUMPTION_W,   DEFAULT_EVENING_CONSUMPTION_W))
        # Zeiteinteilung: 00–05 Nacht (5h) | 05–08 Brücke (3h) | 08–18 Tag (10h) | 18–24 Abend (6h)
        pv_self_consumption_kwh = daytime_consumption_w   / 1000.0 * 10.0
        bridge_kwh              = nighttime_consumption_w / 1000.0 * 3.0
        daily_consumption_kwh   = (nighttime_consumption_w / 1000.0 * 11.0
                                   + daytime_consumption_w / 1000.0 * 10.0)

        # P1.2: Ø Tagespreis und Schwellen aus der VOLLEN Tagesreihe (inkl.
        # Vergangenheit) — stabile Basis; abends kein Verzerren durch Rest-Slots.
        daily_avg_price = None
        if price_points_full:
            prices = [p.price for p in price_points_full]
            if prices:
                daily_avg_price = sum(prices) / len(prices)

        # EnWG 14a Modul 3: Schwellen aus der Preisreihe ableiten statt hardcoded.
        # Bei vorhandenen Preisdaten ersetzen die abgeleiteten Werte die
        # Config-/Default-Fallbacks (expensive/very_expensive aus Zeile oben).
        derived_thresholds = self._derive_price_thresholds(price_points_full)
        if derived_thresholds is not None:
            expensive = derived_thresholds["expensive"]
            very_expensive = derived_thresholds["very_expensive"]

        peak_factor   = float(self.runtime_settings.get(SETTING_PEAK_FACTOR,   DEFAULT_PEAK_FACTOR))
        valley_factor = float(
            self.runtime_settings.get(SETTING_VALLEY_FACTOR, DEFAULT_VALLEY_FACTOR) or DEFAULT_VALLEY_FACTOR
        )

        # very_cheap_price: bevorzugt aus der Preisreihe abgeleitet (Modul 3),
        # sonst manueller Wert aus der Number-Entity (0.0 = kein Filter → None).
        if derived_thresholds is not None:
            very_cheap_price = derived_thresholds["very_cheap"]
        else:
            very_cheap_price = self.runtime_settings.get(SETTING_VERY_CHEAP_PRICE, None)
            if very_cheap_price is not None:
                try:
                    very_cheap_price = float(very_cheap_price)
                except Exception:
                    very_cheap_price = None
            if very_cheap_price == 0.0:
                very_cheap_price = None

        # ------------------------------------------------------------------
        # Eigenverbrauchs-Budget (Modul 3), PREIS-PRIORISIERT aus der Reihe:
        # Der Akku deckt die Hauslast, reserviert aber Energie für alle künftigen
        # Stunden, die TEURER sind als jetzt. Reicht die Energie nicht, fließt sie
        # in die teuersten Stunden zuerst (billigere Stunden jetzt aus dem Netz).
        # In der laufenden Top-Stufe: volle Geräteleistung (keine Rationierung).
        # Zeitfenster nur Fallback.
        # ------------------------------------------------------------------
        now_h = now.hour + now.minute / 60.0

        def _expected_load_w(h: int) -> float:
            if h < 8:
                return nighttime_consumption_w   # 00–05 Nacht + 05–08 Brücke
            if h < 18:
                return daytime_consumption_w      # 08–18 Tag
            return evening_consumption_w          # 18–24 Abend

        e_avail = max(0.0, (soc - float(soc_min)) / 100.0 * battery_capacity_kwh)
        rte = float(profile.get("ROUND_TRIP_EFFICIENCY", 0.90)) or 0.90
        cover_breakeven = None
        cover_cap_w = 0.0
        grid_protect_active = False

        if price_points_full and price_now is not None:
            cover_breakeven = min(p.price for p in price_points_full) / rte
            in_top_now = very_expensive is not None and price_now >= very_expensive

            # Ein Durchlauf über künftige Slots, begrenzt auf den Horizont bis zum
            # nächsten günstigen Ladefenster (price ≤ Break-Even). Dahinter lädt der
            # Akku wieder voll → morgige teure Stunden NICHT mit reservieren.
            reserve_kwh = 0.0   # Last künftiger Slots, die teurer sind als jetzt
            top_hours = 0.0     # Restdauer der laufenden Top-Stufe
            for p in sorted(price_points_full, key=lambda x: x.start):
                if p.end <= now:
                    continue
                if cover_breakeven is not None and p.price <= cover_breakeven:
                    break  # nächste günstige Lade-Gelegenheit → Horizont endet
                slot_h = max(0.0, (p.end - max(p.start, now)).total_seconds() / 3600.0)
                if p.start > now and p.price > price_now:
                    reserve_kwh += _expected_load_w(p.start.hour) / 1000.0 * slot_h
                if in_top_now and p.price >= very_expensive:
                    top_hours += slot_h

            # Konfiguriertes Zeitfenster (Default 15-20) gilt als Mindest-Garantie
            # zusätzlich zur preisgetriebenen Erkennung: schützt auch dann, wenn
            # very_expensive innerhalb des Fensters kurz unterschritten wird und
            # die Preis-Schleife einzelne Stunden dadurch nicht mitzählt.
            if protect_start != protect_end and protect_start <= now.hour < protect_end:
                top_hours = max(top_hours, float(protect_end) - now_h)

            grid_protect_active = top_hours > 0.0

            if e_avail > reserve_kwh:
                # Im Top-Fenster volle Geräteleistung, kein Strecken bis Fensterende:
                # gleicher Preis im ganzen Fenster → gleiche Netzmenge, Strecken
                # ließe bei geringerer Last nur Rest-Energie nach dem Fenster übrig.
                cover_cap_w = profile_max_out if grid_protect_active else max_discharge
            else:
                cover_cap_w = 0.0   # für die teureren Stunden aufsparen
        else:
            # Fallback ohne Preisdaten: festes Zeitfenster (Default 15–20).
            grid_protect_active = protect_start != protect_end and protect_start <= now.hour < protect_end
            if protect_start != protect_end and now_h < protect_end:
                rem = float(protect_end - protect_start) if now_h < protect_start else float(protect_end) - now_h
            else:
                rem = 0.0
            reserve_kwh = evening_consumption_w / 1000.0 * rem
            if grid_protect_active:
                cover_cap_w = profile_max_out   # volle Leistung, kein Strecken (s. o.)
            else:
                cover_cap_w = max_discharge if e_avail > reserve_kwh else 0.0

        current_peak_threshold   = daily_avg_price * peak_factor   if daily_avg_price is not None else None
        current_valley_threshold = daily_avg_price * valley_factor if daily_avg_price is not None else None

        engine_health = "ok"
        if not price_points:
            engine_health = "no_price_data"
        elif price_now is None:
            engine_health = "no_current_price"

        battery_power       = sum(
            float(_to_float(self._state(d.battery_ac_power), 0.0) or 0.0) for d in self._devices
        )
        battery_discharge_w = max(0.0, battery_power)
        # PalmManiac 4.0.6: AC-Ladeleistung darf nicht als Hauslast gezählt werden
        battery_charge_w    = max(0.0, -battery_power)
        house_load = max(
            0.0,
            grid_import + pv_w + battery_discharge_w - grid_export - battery_charge_w,
        )

        season    = self._season_detection(pv_w=pv_w, export_w=grid_export, now=now)
        soc_limit = self._aggregate_soc_limit()
        cal_dev, _cal_ts = self._calibration_info(now)

        _nighttime_h   = max(0.0, 5.0 - now.hour - now.minute / 60.0)
        _nighttime_kwh = nighttime_consumption_w / 1000.0 * _nighttime_h

        return _CycleState(
            now=now,
            soc=soc,
            pv_w=pv_w,
            battery_capacity_kwh=battery_capacity_kwh,
            delta_kwh=delta_kwh,
            profile=profile,
            soc_min=float(soc_min),
            soc_max=float(soc_max),
            resume_margin=resume_margin,
            max_charge=max_charge,
            max_discharge=max_discharge,
            profile_max_in=profile_max_in,
            profile_max_out=profile_max_out,
            emergency_soc=float(emergency_soc),
            emergency_charge_w=float(emergency_w),
            profit_margin_pct=float(profit_margin_pct),
            expensive_threshold=float(expensive),
            very_expensive_threshold=float(very_expensive),
            price_now=price_now,
            price_points=price_points,
            ai_mode=ai_mode,
            manual_action=manual_action,
            grid_import=grid_import,
            grid_export=grid_export,
            additional_battery_charge_w=additional_battery_charge_w,
            additional_battery_discharge_w=additional_battery_discharge_w,
            wallbox_active_w=wallbox_active_w,
            byd_charge_active=byd_charge_active,
            byd_discharge_active=byd_discharge_active,
            wallbox_pv_active=wallbox_pv_active,
            wallbox_grid_active=wallbox_grid_active,
            pv_forecast_enabled=pv_forecast_enabled,
            pv_forecast_kwh=pv_forecast_kwh,
            additional_battery_soc=additional_battery_soc_val,
            additional_battery_capacity_kwh=additional_battery_capacity,
            pv_self_consumption_kwh=pv_self_consumption_kwh,
            bridge_kwh=bridge_kwh,
            daily_consumption_kwh=daily_consumption_kwh,
            nighttime_kwh=_nighttime_kwh,
            daily_avg_price=daily_avg_price,
            current_peak_threshold=current_peak_threshold,
            current_valley_threshold=current_valley_threshold,
            peak_factor=peak_factor,
            valley_factor=valley_factor,
            very_cheap_price=very_cheap_price,
            engine_health=engine_health,
            house_load=house_load,
            season=season,
            soc_limit=soc_limit,
            evening_consumption_w=evening_consumption_w,
            grid_protect_active=grid_protect_active,
            cover_cap_w=cover_cap_w,
            cover_breakeven=cover_breakeven,
            calibration_due=(
                cal_dev is not None and cal_dev.soc_val is not None and cal_dev.soc_val < 100.0
            ),
            calibration_soc=cal_dev.soc_val if cal_dev is not None else None,
            calibration_capacity_kwh=cal_dev.capacity_kwh if cal_dev is not None else None,
            calibration_device=cal_dev.key if cal_dev is not None else None,
            # Offline-Geräte nicht mitzählen: zendure_ha hält deren letzten SoC stehen,
            # eine Notladung könnte dort nie ankommen und würde alle Regeln sperren.
            min_device_soc=(
                min(
                    (d.soc_val for d in self._devices
                     if d.soc_val is not None and d.health != "offline"),
                    default=None,
                )
                if len(self._devices) > 1 else None
            ),
        )

    def _read_devices(self, configured_kwh: float) -> tuple[float, float] | None:
        """Liest SoC, soc_limit und Kapazität je Gerät; gibt (SoC, Kapazität) der
        virtuellen Batterie zurück (SoC kapazitätsgewichtet), None ohne SoC.

        Ein Gerät: Kapazität aus der Konfiguration (pack_capacity × battery_packs).
        Zwei Geräte: je Gerät pack_capacity × pack_num (zendure_ha), ohne Wert der
        gleiche Anteil der konfigurierten Kapazität. Geräte ohne SoC zählen nicht mit.
        """
        pack_kwh = float(_to_float(self.entry.data.get(CONF_PACK_CAPACITY_KWH), 0.0) or 0.0)
        n = len(self._devices)
        for dev in self._devices:
            self._lookup_device_entities(dev)
            dev.soc_val = _to_float(self._state(dev.soc), None)
            dev.soc_limit_val = self._get_soc_limit(dev.soc_limit)
            if n == 1:
                dev.capacity_kwh = configured_kwh
                continue
            packs = _to_float(self._state(dev.pack_num_entity_id), None)
            dev.capacity_kwh = (
                pack_kwh * float(packs) if packs and packs > 0 and pack_kwh > 0 else configured_kwh / n
            )
        valid = [d for d in self._devices if d.soc_val is not None]
        if not valid:
            return None
        if n == 1:
            return float(valid[0].soc_val), configured_kwh
        cap = sum(d.capacity_kwh for d in valid)
        if cap <= 0:
            return sum(float(d.soc_val) for d in valid) / len(valid), 0.0
        return sum(float(d.soc_val) * d.capacity_kwh for d in valid) / cap, cap

    def _aggregate_soc_limit(self) -> int | None:
        """1/2 nur, wenn alle Geräte es melden; je Gerät steht der Wert in details.devices."""
        vals = [d.soc_limit_val for d in self._devices]
        if len(vals) == 1 or all(v is None for v in vals):
            return vals[0]
        for limit in (1, 2):
            if all(v == limit for v in vals):
                return limit
        return 0

    def _device_views(self, mode: str = "output", full_power: bool = False) -> list[DeviceView]:
        """Sicht des Aufteilers je Gerät. Grenze je Gerät: Profil-Maximum, außerdem die
        Einstellung max. Laden/Entladen (gilt je Gerät), außer im Schutzfenster
        (full_power, dort volle Geräteleistung wie cover_cap_w)."""
        profile = self._get_active_profile()
        if mode == "input":
            max_w = float(profile.get("MAX_INPUT_W", 2400.0))
            max_w = min(max_w, self._get_setting(SETTING_MAX_CHARGE, profile.get("MAX_CHARGE_W", DEFAULT_MAX_CHARGE)))
        else:
            max_w = float(profile.get("MAX_OUTPUT_W", 2400.0))
            if not full_power:
                max_w = min(
                    max_w,
                    self._get_setting(SETTING_MAX_DISCHARGE, profile.get("MAX_DISCHARGE_W", DEFAULT_MAX_DISCHARGE)),
                )
        views = []
        for d in self._devices:
            measured: float | None
            if d.health == "offline":
                measured = 0.0
            else:
                raw = _to_float(self._state(d.battery_ac_power), None)
                measured = None if raw is None else max(0.0, float(raw))
            views.append(DeviceView(
                key=d.key, soc=d.soc_val, capacity_kwh=d.capacity_kwh,
                healthy=d.health != "offline", soc_limit=d.soc_limit_val,
                discharge_blocked=d.discharge_blocked, measured_out_w=measured,
                max_w=max_w,
            ))
        return views

    def _build_decision_context(self, state: _CycleState) -> DecisionContext:
        """Baut DecisionContext aus _CycleState."""
        return DecisionContext(
            now=state.now,
            soc=state.soc,
            soc_min=state.soc_min,
            soc_max=state.soc_max,
            emergency_soc=state.emergency_soc,
            emergency_charge_w=state.emergency_charge_w,
            max_charge_w=state.max_charge,
            max_discharge_w=state.max_discharge,
            grid_import_w=state.grid_import,
            grid_export_w=state.grid_export,
            pv_w=state.pv_w,
            house_load_w=state.house_load,
            price_now=state.price_now,
            avg_charge_price=self._persist.get("trade_avg_charge_price"),
            expensive_threshold=state.expensive_threshold,
            very_expensive_threshold=state.very_expensive_threshold,
            profit_margin_pct=state.profit_margin_pct,
            price_points=state.price_points,
            ai_mode=state.ai_mode,
            manual_action=state.manual_action,
            season=state.season,
            profile=state.profile,
            prev_discharge_w=float(self._persist.get("prev_discharge_w", 0.0)),
            prev_charge_w=float(self._persist.get("prev_charge_w", 0.0)),
            battery_capacity_kwh=state.battery_capacity_kwh,
            peak_factor=state.peak_factor,
            valley_factor=state.valley_factor,
            very_cheap_price=state.very_cheap_price,
            additional_battery_charge_w=state.additional_battery_charge_w,
            byd_discharge_block=self._byd_discharge_block,
            byd_charge_soft_w=self._byd_charge_soft_w,
            additional_battery_discharge_w=state.additional_battery_discharge_w,
            wallbox_active_w=state.wallbox_active_w,
            pv_forecast_kwh=state.pv_forecast_kwh,
            additional_battery_soc=state.additional_battery_soc,
            additional_battery_capacity_kwh=state.additional_battery_capacity_kwh,
            daily_consumption_kwh=state.daily_consumption_kwh,
            bridge_kwh=state.bridge_kwh,
            nighttime_kwh=state.nighttime_kwh,
            pv_self_consumption_kwh=state.pv_self_consumption_kwh,
            pv_optimism_factor=float(
                self.runtime_settings.get(SETTING_PV_OPTIMISM_FACTOR, DEFAULT_PV_OPTIMISM_FACTOR)
            ),
            evening_consumption_w=state.evening_consumption_w,
            night_charge_required=(
                self._night_controller.last_assessment is not None
                and self._night_controller.last_assessment.charge_needed_kwh >= 0.2
            ),
            night_charge_active=self._byd.night_active,
            wallbox_block_enabled=bool(
                self.runtime_settings.get(SETTING_WALLBOX_BLOCK_ENABLED, DEFAULT_WALLBOX_BLOCK_ENABLED)
            ),
            grid_protect_active=state.grid_protect_active,
            cover_cap_w=state.cover_cap_w,
            cover_breakeven=state.cover_breakeven,
            calibration_due=state.calibration_due,
            calibration_soc=state.calibration_soc,
            calibration_capacity_kwh=state.calibration_capacity_kwh,
            min_device_soc=state.min_device_soc,
            night_target_floor_kwh=self._night_target_floor(state.now),
            zendure_discharge_measured_w=self._measured_discharge_w(),
            emergency_latched=bool(self._persist.get("emergency_active", False)),
            prev_reason=self._persist.get("prev_reason"),
        )

    def _measured_discharge_w(self) -> float:
        """Gemessene Entladeleistung des Zendure (W, ≥ 0) für das Anti-Windup.

        -1, wenn der Sensor fehlt oder keinen Zahlenwert liefert: dann keine Grenze,
        Verhalten wie vor 4.4.18. Offline (connection_status 0) gilt 0: zendure_ha
        hält dann den letzten Wert stehen, das Gerät gibt aber nichts Bekanntes ab.
        """
        total = 0.0
        for d in self._devices:
            if d.health == "offline":
                continue
            val = _to_float(self._state(d.battery_ac_power), None)
            if val is None:
                return -1.0
            total += max(0.0, float(val))
        return total

    def _apply_soc_guards(self, decision: DecisionResult, state: _CycleState) -> DecisionResult:
        """Wendet BMS-SoC-Limits und Entlade-Hysterese an.  Aktualisiert state.discharge_blocked_by_soc_min."""
        soc_limit = state.soc_limit
        if soc_limit == 1 and decision.ac_mode == "input" and float(decision.charge_w or 0.0) > 0:
            decision = dataclasses.replace(decision, charge_w=0.0, action="idle", reason="soc_limit_upper")
        elif soc_limit == 2 and decision.ac_mode == "output" and float(decision.discharge_w or 0.0) > 0:
            decision = dataclasses.replace(decision, discharge_w=0.0, action="idle", reason="soc_limit_lower")

        # Hysterese je Gerät (in _read_sensors aktualisiert); gesperrt erst, wenn kein
        # Gerät mehr entladen darf. Mit einem Gerät wie bisher.
        with_soc = [d for d in self._devices if d.soc_val is not None]
        blocked = bool(with_soc) and all(d.discharge_blocked for d in with_soc)
        state.discharge_blocked_by_soc_min = blocked
        if decision.ac_mode == "output" and blocked:
            decision = dataclasses.replace(decision, discharge_w=0.0, action="idle", reason="soc_min_resume_block")

        # Ohne gültigen Netzwert nicht entladen: der Wert würde sonst als 0 W
        # angenommen und der letzte Sollwert ungeregelt weitergefahren.
        if self._grid_valid:
            self._err_flags.discard("grid_stale")
        elif decision.ac_mode == "output" and float(decision.discharge_w or 0.0) > 0:
            self._warn_once("grid_stale", "Netzzähler fehlt oder ist älter als %d s — Entladung auf 0", GRID_MAX_AGE_S)
            decision = dataclasses.replace(decision, discharge_w=0.0, action="idle", reason="grid_meter_stale")

        return decision

    def _track_profit(self, decision: DecisionResult, state: _CycleState) -> None:
        """Aktualisiert Profit-Tracking (Laden + Entladen) in _persist."""
        price_now = state.price_now
        delta_kwh = state.delta_kwh

        # Tages-Reset: profit_today_eur bei Datumswechsel auf 0 zurücksetzen
        today_str = state.now.strftime("%Y-%m-%d")
        if self._persist.get("profit_today_date") != today_str:
            self._persist["profit_today_eur"]  = 0.0
            self._persist["profit_today_date"] = today_str

        if delta_kwh > 0 and price_now is not None:
            charged_kwh = self._persist.get("trade_charged_kwh", 0.0)
            avg_price   = self._persist.get("trade_avg_charge_price")
            new_total   = charged_kwh + delta_kwh
            if avg_price is None:
                new_avg = price_now
            else:
                new_avg = (avg_price * charged_kwh + price_now * delta_kwh) / new_total
            self._persist["trade_charged_kwh"]      = new_total
            self._persist["trade_avg_charge_price"] = new_avg

        if (
            delta_kwh < 0
            and price_now is not None
            and decision.ac_mode == "output"
            and float(decision.discharge_w or 0.0) > 0.0
        ):
            sold_kwh  = abs(float(delta_kwh))
            avg_price = self._persist.get("trade_avg_charge_price")
            if avg_price is not None and sold_kwh > 0:
                profit = (float(price_now) - float(avg_price)) * sold_kwh
                self._persist["profit_eur"] = (
                    float(self._persist.get("profit_eur", 0.0)) + float(profit)
                )
                self._persist["profit_today_eur"] = (
                    float(self._persist.get("profit_today_eur", 0.0)) + float(profit)
                )
                remaining = max(
                    0.0,
                    float(self._persist.get("trade_charged_kwh", 0.0)) - sold_kwh,
                )
                self._persist["trade_charged_kwh"] = remaining
                if remaining <= 0:
                    self._persist["trade_avg_charge_price"] = None

    async def _apply_setpoints(
        self, decision: DecisionResult, now: datetime, state: _CycleState
    ) -> tuple[str, float, float]:
        """Teilt den Sollwert auf die Geräte auf, setzt ihn und gibt (ac_mode, in_w, out_w)
        als Summe zurück. Beide Geräte immer im selben AC-Modus."""
        ac_mode = ZENDURE_MODE_INPUT if decision.ac_mode == "input" else ZENDURE_MODE_OUTPUT
        total_in  = float(decision.charge_w)    if ac_mode == ZENDURE_MODE_INPUT  else 0.0
        total_out = float(decision.discharge_w) if ac_mode == ZENDURE_MODE_OUTPUT else 0.0

        # Idle: AC-Modus halten statt umschalten. Die Engine kodiert Idle als
        # "input" mit 0 W; das Umschalten kostete rund 400 Moduswechsel pro Tag.
        # Maßgeblich ist Gerät 1.
        if total_in <= 0.0 and total_out <= 0.0:
            current = self._state(self._devices[0].ac_mode)
            if current in (ZENDURE_MODE_INPUT, ZENDURE_MODE_OUTPUT):
                ac_mode = current

        # Aufteilen. Kalibrierung: nur das fällige Gerät, bis 100 %. Notladung: nur
        # Geräte unter der Freigabeschwelle. Ein Gerät allein lädt bis 100 % (die
        # Engine entscheidet), mit zwei Geräten jedes nur bis soc_max.
        only: set[str] | None = None
        charge_limit = float(state.soc_max)
        if decision.reason == "night_charge_calibration" and state.calibration_device:
            only = {state.calibration_device}
            charge_limit = 100.0
        elif decision.action == "emergency":
            low = {
                d.key for d in self._devices
                if d.soc_val is not None and d.health != "offline"
                and d.soc_val < state.emergency_soc + EMERGENCY_RELEASE_MARGIN
            }
            only = low or None
        if len(self._devices) == 1 or state.ai_mode == AI_MODE_MANUAL:
            charge_limit = 100.0
        mode = "input" if ac_mode == ZENDURE_MODE_INPUT else "output"
        shares, self._split_single = split_power(
            total_in if mode == "input" else total_out,
            mode,
            self._device_views(mode, full_power=bool(state.grid_protect_active)),
            soc_min=float(state.soc_min),
            soc_max=charge_limit,
            prev_single=self._split_single,
            only=only,
            # Anti-Windup je Gerät nur mit zwei Geräten (ein Gerät: Engine wie 4.4.22)
            step_up_w=(
                float(state.profile.get("MAX_STEP_UP", 550.0)) if len(self._devices) > 1 else None
            ),
        )

        # Zuerst die Geräte, deren Sollwert sinkt, dann die, deren Sollwert steigt:
        # bei einer Übergabe zwischen den Geräten entsteht so keine Spitze.
        def _change(dev: _ZendureDevice) -> float:
            key = "last_set_input_w" if mode == "input" else "last_set_output_w"
            last = self._persist.get(dev.pkey(key))
            return shares[dev.key] - float(last or 0)

        for dev in sorted(self._devices, key=_change):
            dev_in  = shares[dev.key] if mode == "input"  else 0
            dev_out = shares[dev.key] if mode == "output" else 0
            # Zendure requires output_limit=0 before AC input
            if ac_mode == ZENDURE_MODE_INPUT and self._persist.get(dev.pkey("last_set_output_w"), 0) != 0:
                await self._set_output_limit(dev, 0)
            await self._set_ac_mode(dev, ac_mode)
            await self._set_input_limit(dev, dev_in)
            await self._set_output_limit(dev, dev_out)
            dev.set_in_w, dev.set_out_w = dev_in, dev_out

        in_w  = float(sum(d.set_in_w for d in self._devices))
        out_w = float(sum(d.set_out_w for d in self._devices))

        if ac_mode == ZENDURE_MODE_INPUT and in_w > 0.0:
            self._persist["power_state"] = "charging"
        elif ac_mode == ZENDURE_MODE_OUTPUT and out_w > 0.0:
            self._persist["power_state"] = "discharging"
        else:
            self._persist["power_state"] = "idle"

        # PalmManiac 4.2.0-Beta2: next_action_time nur beim Aktionsstart setzen
        # (nicht jedes 10-s-Update), auf volle Minute gerundet → kein Recorder-Jitter.
        if self._persist["power_state"] != "idle":
            if not self._persist.get("next_action_time"):
                self._persist["next_action_time"] = self._stable_iso_minute(now)
        else:
            self._persist["next_action_time"] = None

        return ac_mode, in_w, out_w

    def _build_response_payload(
        self,
        ctx: DecisionContext,
        decision: DecisionResult,
        state: _CycleState,
        ac_mode: str,
        in_w: float,
        out_w: float,
    ) -> dict[str, Any]:
        """Baut das vollständige Payload-Dict für den Coordinator-Cache."""
        adaptive_peak_active = decision.reason == "adaptive_peak_discharge"
        ai_status      = self._map_ai_status(ai_mode=state.ai_mode, action=decision.action, reason=decision.reason)
        recommendation = self._map_reco(decision.action)

        details = {
            "soc": state.soc,
            "pv_w": state.pv_w,
            "deficit": float(state.grid_import),
            "surplus": float(state.grid_export),
            "house_load": int(round(state.house_load, 0)),
            "price_now": state.price_now,
            "avg_charge_price": self._persist.get("trade_avg_charge_price"),
            "profit_eur": float(self._persist.get("profit_eur") or 0.0),
            "profit_today_eur": float(self._persist.get("profit_today_eur", 0.0)),
            "max_charge": state.max_charge,
            "max_discharge": state.max_discharge,
            "set_mode": ac_mode,
            "set_input_w": int(round(in_w, 0)),
            "set_output_w": int(round(out_w, 0)),
            "ai_mode": state.ai_mode,
            "manual_action": state.manual_action,
            "decision_reason": decision.reason,
            "adaptive_peak_active": adaptive_peak_active,
            "device_profile": self.device_profile_key,
            "profile_max_input_w": state.profile_max_in,
            "profile_max_output_w": state.profile_max_out,
            "soc_limit": state.soc_limit,
            "device_health": self._device_health,
            "zensdk_smart_mode": self._devices[0].sm_value,
            "devices": [
                {
                    "key": d.key,
                    "soc": d.soc_val,
                    "capacity_kwh": round(d.capacity_kwh, 2),
                    "soc_limit": d.soc_limit_val,
                    "health": d.health,
                    "discharge_blocked": d.discharge_blocked,
                    "set_input_w": d.set_in_w,
                    "set_output_w": d.set_out_w,
                    "smart_mode": d.sm_value,
                    "next_calibration": self._state(d.calibration_entity_id),
                }
                for d in self._devices
            ],
            "split_single_device": self._split_single,
            "calibration_device": state.calibration_device,
            "grid_meter_valid": self._grid_valid,
            "grid_source": self._grid_source or "base",
            "byd_discharge_block": self._byd_discharge_block,
            "byd_charge_soft_w": int(round(self._byd_charge_soft_w, 0)),
            "additional_battery_charge_w": int(round(state.additional_battery_charge_w, 0)),
            "additional_battery_discharge_w": int(round(state.additional_battery_discharge_w, 0)),
            "wallbox_active_w": int(round(state.wallbox_active_w, 0)),
            "byd_charge_active": state.byd_charge_active,
            "byd_discharge_active": state.byd_discharge_active,
            "wallbox_pv_active": state.wallbox_pv_active,
            "wallbox_grid_active": state.wallbox_grid_active,
            "soc_limit_status": (
                "not_configured"     if state.soc_limit is None else
                "no_limit"           if state.soc_limit == 0    else
                "upper_limit_active" if state.soc_limit == 1    else
                "lower_limit_active"
            ),
            "installed_pv_wp": self._get_installed_pv_wp(),
            "effective_target_import_w": state.profile.get("TARGET_IMPORT_W"),
            "effective_deadband_w": state.profile.get("DEADBAND_W"),
            "effective_export_guard_w": state.profile.get("EXPORT_GUARD_W"),
            "effective_kp_up": state.profile.get("KP_UP"),
            "effective_kp_down": state.profile.get("KP_DOWN"),
            "effective_max_step_up": state.profile.get("MAX_STEP_UP"),
            "effective_max_step_down": state.profile.get("MAX_STEP_DOWN"),
            "effective_keepalive_min_deficit_w": state.profile.get("KEEPALIVE_MIN_DEFICIT_W"),
            "effective_keepalive_min_output_w": state.profile.get("KEEPALIVE_MIN_OUTPUT_W"),
            "effective_soc_discharge_resume_margin": state.profile.get("SOC_DISCHARGE_RESUME_MARGIN"),
            "discharge_blocked_by_soc_min": state.discharge_blocked_by_soc_min,
            "discharge_resume_soc": float(
                self._persist.get("discharge_resume_soc", float(state.soc_min))
            ),
        }

        next_action_time_state = _iso_or_none(self._persist.get("next_action_time"))
        next_action_state = (
            "charging_active"    if self._persist.get("power_state") == "charging"    else
            "discharging_active" if self._persist.get("power_state") == "discharging" else
            "none"
        )

        _np = self._persist.get("night_plan", {})
        _ns = self._persist.get("night_summary", {"charged": False, "paused": False})
        _night_traffic_light = "green" if _ns.get("charged") else "yellow" if _ns.get("paused") else "red"
        _z_usable_rt  = max(0.0, (ctx.soc - ctx.soc_min) / 100.0 * ctx.battery_capacity_kwh)
        _byd_usable_rt = (
            max(0.0, ctx.additional_battery_soc / 100.0 * ctx.additional_battery_capacity_kwh)
            if ctx.additional_battery_soc >= 0 and ctx.additional_battery_capacity_kwh > 0
            else 0.0
        )
        total_available_kwh = round(_z_usable_rt + _byd_usable_rt, 3)

        return {
            "status": STATUS_OK,
            "ai_status": ai_status,
            "recommendation": recommendation,
            "debug": "OK",
            "details": details,
            "decision_reason": decision.reason,
            "next_action_time": next_action_time_state,
            "next_action_state": next_action_state,
            "device_profile": self.device_profile_key,
            "season_mode": (
                "manual" if state.ai_mode == AI_MODE_MANUAL else
                "summer" if state.ai_mode == AI_MODE_SUMMER else
                "winter" if state.ai_mode == AI_MODE_WINTER else
                self._persist.get("season_mode", "winter")
            ),
            "fault_level_status": "normal",
            "price_daily_average": state.daily_avg_price,
            "current_peak_threshold": state.current_peak_threshold,
            "current_valley_threshold": state.current_valley_threshold,
            "engine_health": state.engine_health,
            # Nachtladung Transparenz-Sensoren (v3.2)
            # 4.4.21: außerhalb des GO-Fensters "inactive" statt des letzten Nachtstatus
            "night_charge_status": _np.get("status", "inactive") if 0 <= ctx.now.hour < 5 else "inactive",
            "night_charge_pv_kwh": _np.get("pv_kwh"),
            "night_charge_byd_target_soc": _np.get("byd_ziel_soc"),
            "night_charge_byd_kwh": _np.get("byd_laden_kwh"),
            "night_charge_zendure_target_soc": _np.get("zendure_ziel_soc"),
            "night_charge_zendure_kwh": _np.get("zendure_laden_kwh"),
            "night_traffic_light": _night_traffic_light,
            "total_available_kwh": total_available_kwh,
            "night_plan": _np,
            "night_last": self._persist.get("night_last"),
            "night_log": list(self._persist.get("night_log", [])),
            # Punkt 1: Night-Assessment Transparenz-Sensoren (v4.3)
            "night_assessment_projected_at_5": (
                round(self._night_controller.last_assessment.projected_at_5, 3)
                if self._night_controller.last_assessment is not None else None
            ),
            "night_assessment_battery_at_18": (
                round(self._night_controller.last_assessment.battery_at_18, 3)
                if self._night_controller.last_assessment is not None else None
            ),
            "night_target_floor": self._persist.get("night_target_floor"),
            "night_assessment_charge_needed_kwh": (
                round(self._night_controller.last_assessment.charge_needed_kwh, 3)
                if self._night_controller.last_assessment is not None else None
            ),
            "night_break_even_price": (
                round(
                    ctx.avg_charge_price / self._night_controller._round_trip_efficiency,
                    4,
                )
                if (
                    self._night_controller.last_assessment is not None
                    and ctx.avg_charge_price is not None
                )
                else None
            ),
            # Punkt 2: Tages-Profit (v4.3)
            "profit_today_eur": float(self._persist.get("profit_today_eur", 0.0)),
        }

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if self._stopping:
                return self.data or self._sensor_invalid_payload()

            now   = dt_util.now()
            self._update_device_health()
            self._schedule_smartmode_guard(now)
            state = self._read_sensors(now)
            if state is None:
                return self._sensor_invalid_payload()

            ctx             = self._build_decision_context(state)
            engine_decision = self._engine.evaluate(ctx)

            # night_charge_required wurde mit last_assessment des Vorzyklus gebaut → aktualisieren
            if self._night_controller.last_assessment is not None:
                ctx.night_charge_required = self._night_controller.last_assessment.charge_needed_kwh >= 0.2
            else:
                ctx.night_charge_required = False
            self._update_night_target_floor(now)

            # BMS SoC-Limits + Entlade-Hysterese — muss vor _byd.update() liegen
            decision = self._apply_soc_guards(engine_decision, state)
            decision = self._hold_ramp_on_slow_meter(decision)

            # BYD Nachtladung — Fehler hier dürfen den Zendure-Zyklus nicht stoppen
            if state.pv_forecast_enabled:
                try:
                    await self._byd.update(ctx, now, self._night_controller.last_assessment)
                    self._err_flags.discard("byd_update")
                except Exception:  # noqa: BLE001
                    self._exception_once("byd_update", "BYD-Nachtlade-Update fehlgeschlagen — Zyklus läuft weiter")
                # BUG-010: BYD-Restart-Flags sofort persistieren (nicht erst nach
                # bis zu 60 s delayed save) — sonst vergisst ein Stromausfall kurz
                # nach Lade-Start den aktiven BYD-Modus
                if (
                    self._persist.get("byd_night_active") != self._byd.night_active
                    or self._persist.get("byd_discharge_paused") != self._byd.discharge_paused
                ):
                    await self._save()

            # Nacht-Protokoll für die Rückschau (Dashboard bis 12 Uhr)
            if 0 <= now.hour < 5:
                self._byd.log_night_event(now, decision.reason)

            # Ampel-Zusammenfassung: Zendure-Entladepause während der Nacht (GO-Fenster)
            # erkennen. "night_summary" existiert nur während einer aktiven Nacht
            # (siehe byd_manager._calc_targets); außerhalb ist decision.reason irrelevant.
            if "night_summary" in self._persist and decision.reason in _NIGHT_PAUSE_REASONS:
                self._persist["night_summary"]["paused"] = True

            # Profit-Tracking — reine Analytik, nicht zyklus-kritisch
            try:
                self._track_profit(decision, state)
                self._err_flags.discard("profit")
            except Exception:  # noqa: BLE001
                self._exception_once("profit", "Profit-Tracking fehlgeschlagen — Zyklus läuft weiter")

            # Persist prev_discharge / prev_charge für Delta-Controller.
            # prev_charge_w: Engine-Wert beibehalten wenn soc_guard kurz vetoed
            # (verhindert P-Regler-Neustart von 0W bei kurzen BMS-Unterbrechungen).
            _engine_charge_w = (
                float(engine_decision.charge_w or 0.0)
                if engine_decision.ac_mode == "input" else 0.0
            )
            _final_charge_w = (
                float(decision.charge_w or 0.0)
                if decision.ac_mode == "input" else 0.0
            )
            self._persist["prev_charge_w"]    = _engine_charge_w if _engine_charge_w > 0 else _final_charge_w
            self._persist["prev_discharge_w"] = float(decision.discharge_w or 0.0)
            # 4.4.21: Notlade-Hysterese und Herkunft der Ladeleistung (PvRule)
            self._persist["emergency_active"] = engine_decision.action == "emergency"
            self._persist["prev_reason"] = engine_decision.reason

            # Sollwerte setzen
            ac_mode, in_w, out_w = await self._apply_setpoints(decision, now, state)
            # Phase 6: Basis des Entladereglers ist die tatsächlich verteilte Summe
            # (Grenzen je Gerät können sie unter den Engine-Wert drücken → kein Windup).
            # Mit einem Gerät gleich dem Engine-Wert (höchstens 2400 W).
            if len(self._devices) > 1 and ac_mode == ZENDURE_MODE_OUTPUT:
                self._persist["prev_discharge_w"] = out_w
            # Ebenso beim Laden (Kalibrierung/Notladung nur an ein Gerät); ein kurzes
            # Veto (0 W) behält den Engine-Wert wie bisher
            elif len(self._devices) > 1 and ac_mode == ZENDURE_MODE_INPUT and in_w > 0:
                self._persist["prev_charge_w"] = in_w

            # Persist + save (verzögert, max. 1 Write/min)
            self._persist["debug"]   = "OK"
            self._persist["last_ts"] = now.isoformat()
            self._schedule_save()

            return self._build_response_payload(ctx, decision, state, ac_mode, in_w, out_w)

        except Exception as err:
            # Traceback nur beim ersten Fehler nach erfolgreichem Zyklus —
            # Folgefehler loggt der DataUpdateCoordinator selbst (dedupliziert)
            if self.last_update_success:
                _LOGGER.exception("Update-Zyklus fehlgeschlagen")
            raise UpdateFailed(str(err)) from err


