from __future__ import annotations

import dataclasses
import logging
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Literal, Optional

from .power_controller import PowerController, PowerContext
from .const import MANUAL_CONST_DISCHARGE

_LOGGER = logging.getLogger(__name__)


# --------------------------------------------------
# TYPES
# --------------------------------------------------

AiMode = Literal["automatic", "summer", "winter", "manual"]
ZendureMode = Literal["input", "output"]
ActionType = Literal["idle", "charge", "discharge", "emergency"]


@dataclass
class PricePoint:
    start: datetime
    end: datetime
    price: float


# Anteil am höchsten künftigen Preis, ab dem ein Slot für die adaptive Planung
# als Peak gilt (oberes Preisniveau).
PLANNING_PEAK_TIER_RATIO = 0.95


def _peak_block_starts(slots: List[PricePoint]) -> List[datetime]:
    """Startzeiten zusammenhängender Peak-Blöcke (Slot.start == vorheriges Slot.end)."""
    starts: List[datetime] = []
    prev_end: Optional[datetime] = None
    for slot in sorted(slots, key=lambda p: p.start):
        if prev_end is None or slot.start > prev_end:
            starts.append(slot.start)
        prev_end = slot.end if prev_end is None else max(prev_end, slot.end)
    return starts


@dataclass
class DecisionContext:
    now: datetime

    soc: float
    soc_min: float
    soc_max: float

    emergency_soc: float
    emergency_charge_w: float

    max_charge_w: float
    max_discharge_w: float

    grid_import_w: float
    grid_export_w: float
    pv_w: float
    house_load_w: float

    price_now: Optional[float]
    avg_charge_price: Optional[float]
    expensive_threshold: float
    very_expensive_threshold: float
    profit_margin_pct: float
    price_points: List[PricePoint]

    ai_mode: AiMode
    manual_action: Optional[str]
    season: Literal["winter", "summer"]

    profile: dict
    prev_discharge_w: float
    prev_charge_w: float

    battery_capacity_kwh: float

    # Zusatzakku + Wallbox Koordination
    additional_battery_charge_w: float = 0.0
    byd_discharge_block: Optional[bool] = None   # None = alte Regel (charge_w > 30 W)
    byd_charge_soft_w: float = 0.0               # kleine BYD-Ladung, zählt im Entladeregler wie Einspeisung
    additional_battery_discharge_w: float = 0.0
    wallbox_active_w: float = 0.0
    wallbox_block_enabled: bool = True   # Entladung bei Schnellladen verhindern (Schalter)

    # --- Planning tuning ---
    peak_factor: float = 1.35
    valley_factor: float = 0.85
    very_cheap_price: Optional[float] = None

    # --- PV-Forecast-basierte Nachtladung (v3.2) ---
    pv_forecast_kwh: float = -1.0             # -1 = Feature deaktiviert / Sensor unavailable
    additional_battery_soc: float = -1.0      # -1 = kein Zusatzakku konfiguriert
    additional_battery_capacity_kwh: float = 0.0
    daily_consumption_kwh: float = 12.0
    bridge_kwh: float = 1.5
    nighttime_kwh: float = 0.0                # Hausverbrauch bis 05:00 (0 tagsüber)
    pv_self_consumption_kwh: float = 5.0      # PV direkt Hausverbrauch tagsüber (nicht in Batterie)
    pv_optimism_factor: float = 1.5           # Skalierung P10→optimistisch für Nachtlade-Mengenkalkulation
    evening_consumption_w: float = 500.0      # Abendverbrauch 18–24 Uhr in W (v4.3, ersetzt bridge_kwh×2)
    night_charge_required: bool = False   # Ladebedarf ≥ 0.2 kWh (aus letztem BYD-Zyklus)
    night_charge_active: bool = False     # BYD lädt gerade aktiv (aus letztem BYD-Zyklus)
    grid_protect_active: bool = False     # teures Peak-Fenster 15–20 (Modul 3)
    cover_cap_w: float = 0.0              # Entlade-Cap für Eigenverbrauch (0 = nicht decken / Reserve sparen)
    cover_breakeven: Optional[float] = None  # Decken lohnt erst über diesem Preis (€/kWh)
    calibration_due: bool = False         # Zendure-SoC-Kalibrierung bald fällig → im GO-Fenster auf 100 % laden
    # Phase 6: SoC und Kapazität des fälligen Geräts (None = ein Gerät, dann ctx.soc)
    calibration_soc: float | None = None
    calibration_capacity_kwh: float | None = None
    # Phase 6: niedrigster Geräte-SoC für die Notladung (None = ein Gerät, dann ctx.soc)
    min_device_soc: float | None = None
    # Höchstes Nachtladeziel dieser Nacht (gespeicherte Energie Zendure + BYD, kWh), solange
    # noch nicht erreicht. None = kein Schutz aktiv. Verhindert, dass ein späteres Prognose-
    # Update das Ziel mitten in der Nacht absenkt.
    night_target_floor_kwh: Optional[float] = None
    # Gemessene Entladeleistung des Zendure (W, ≥ 0); -1 = unbekannt (Anti-Windup aus)
    zendure_discharge_measured_w: float = -1.0
    # Notladung läuft (Hysterese, 4.4.21): bleibt aktiv bis emergency_soc + Freigabe-Abstand
    emergency_latched: bool = False
    # Grund der letzten Engine-Entscheidung; PvRule übernimmt prev_charge_w nur aus eigener Ladung
    prev_reason: Optional[str] = None


# Entscheidungen, deren Output delta_discharge regelt: Läuft eine davon, wird Einspeisung
# bzw. BYD-Ladung durch Absenken ausgeregelt statt durch Abbruch auf 0 W.
REGULATED_DISCHARGE_REASONS = (
    "grid_protect_discharge",
    "self_consumption_discharge",
    "adaptive_peak_discharge",
    "very_expensive_force_discharge",
)


def regulated_discharge_running(prev_reason: Optional[str], prev_discharge_w: float) -> bool:
    return prev_reason in REGULATED_DISCHARGE_REASONS and float(prev_discharge_w or 0.0) > 0.0


# BYD-Ladung zwischen MIN und MAX zählt im Entladeregler wie Einspeisung (kein Sperren),
# gesperrt wird über MAX oder nach MAX_TICKS Takten in Folge über MIN
BYD_SOFT_MIN_W = 30.0
BYD_SOFT_MAX_W = 300.0
BYD_SOFT_MAX_TICKS = 6


def byd_charge_block(
    byd_charge_w: float,
    ticks: int,
    recently_large: bool,
    discharging: bool,
    byd_auto: bool,
) -> tuple[bool, float]:
    """Sperre der Zendure-Entladung wegen BYD-Ladung → (gesperrt, weicher Anteil in W).

    Läuft die Entladung schon und steht der BYD auf Automatik, lädt er nur, weil der
    Zendure überschwingt (Null-Einspeiseregelung des SMA). Dann zählt die BYD-Ladung in
    voller Höhe wie Einspeisung, und delta_discharge senkt den Output um diesen Betrag.
    Gesperrt wird nur, wenn der BYD trotzdem über BYD_SOFT_MAX_TICKS Takte weiterlädt.
    Vorher sperrte schon eine Ladung über 300 W (oder kleine Ladung bis 300 s danach)
    und setzte beide Geräte auf 0 W (07.12., 18:15/18:17: je ~2,5 kW Bezugsspitze).

    Sonst gilt die alte Regel: gesperrt bei echter Ladung (groß, anhaltend, oder klein
    innerhalb von 300 s nach großer Ladung)."""
    small = byd_charge_w > BYD_SOFT_MIN_W
    if discharging and byd_auto:
        block = ticks > BYD_SOFT_MAX_TICKS
    else:
        block = (
            byd_charge_w > BYD_SOFT_MAX_W
            or (recently_large and small)
            or ticks > BYD_SOFT_MAX_TICKS
        )
    return block, (0.0 if block else byd_charge_w)


# Freigabe-Abstand der Notladung über emergency_soc (Prozentpunkte)
EMERGENCY_RELEASE_MARGIN = 2.0


def emergency_needed(ctx: "DecisionContext") -> bool:
    """Notladung mit Hysterese: Start bei soc ≤ emergency_soc, Ende erst bei
    soc ≥ emergency_soc + EMERGENCY_RELEASE_MARGIN. Ohne Hysterese endete sie beim
    ersten Prozent darüber, und PvRule fuhr die Ladeleistung danach aus dem Netz
    herunter (29.11., 18:12–18:21 zum Spitzenpreis)."""
    soc = ctx.min_device_soc if ctx.min_device_soc is not None else ctx.soc
    if soc <= ctx.emergency_soc:
        return True
    return ctx.emergency_latched and soc < ctx.emergency_soc + EMERGENCY_RELEASE_MARGIN


@dataclass(frozen=True)
class DecisionResult:
    action: ActionType
    ac_mode: ZendureMode
    charge_w: float
    discharge_w: float
    reason: str
    target_soc: Optional[float] = None
    layer: Optional[str] = None   # Welche NWC-Schicht hat entschieden (constraints/guards/policy)


@dataclass
class NightEnergyAssessment:
    """Energiebilanz für das GO-Fenster (00–05 Uhr).

    Einzige Quelle der Wahrheit für Nacht-Energieberechnungen.
    Wird vom NightWindowController berechnet und an BydNightChargeManager
    weitergegeben — keine doppelte Implementierung mehr.
    """
    bridge_covered: bool       # projected_at_5 >= bridge_kwh
    evening_covered: bool      # battery_at_18 >= evening_need
    charge_needed_kwh: float   # Gesamtladebedarf (Zendure + BYD)
    z_charge_kwh: float        # Zendures Anteil am Ladebedarf
    # Diagnose
    projected_at_5: float = 0.0
    battery_at_18: float = 0.0
    evening_need: float = 0.0
    day_target_covered: bool = True   # PV-bewusstes Tagesziel inkl. Peak-Fenster ab 15 Uhr erreicht
    target_total_kwh: float = 0.0     # Ziel als gespeicherte Energie = battery_usable + charge_needed


def _pv_aware_day_target_kwh(
    ctx: "DecisionContext", total_max_kwh: float, include_night: bool = True
) -> Optional[float]:
    """PV-bewusstes Energieziel für den gesamten Tag (Bridge + Peak-Fenster ab 15 Uhr).

    Gemeinsame Formel für NightWindowController.assess() (lädt im GO-Fenster
    dorthin, damit PlanningRule tagsüber nicht teurer nachladen muss) und
    DecisionEngine._calc_pv_aware_zendure_target_soc (PlanningRule-Zielwert) —
    eine Quelle der Wahrheit statt zwei Implementierungen.

        evening_need  = evening_consumption_w / 1000 × 6h
        pv_effective  = pv_forecast_kwh × pv_optimism_factor
        target_total  = min(total_max_kwh; bridge_kwh + nighttime_kwh
                             + max(0; (pv_self_consumption_kwh + evening_need) - pv_effective))

    bridge_kwh/nighttime_kwh decken Nacht+Brücke (00–08 Uhr) bereits ab — hier wird
    nur der Tag+Abend-Bedarf (08–24 Uhr) gegen die volle PV-Prognose (mit
    Optimismus-Faktor) verrechnet. Vorher wurde dafür `daily_consumption_kwh`
    verwendet, das Nacht+Brücke intern nochmal enthielt → Doppelzählung, die auch
    bei komfortabler PV-Prognose unnötige Netzladung erzwang (Analyse 2026-07-30).

    Reicht die PV-Prognose für Tag + Abend, ist target_total = bridge_kwh +
    nighttime_kwh (kein zusätzlicher Effekt). Nur bei echtem PV-Defizit verlangt
    es mehr Nachtladung.

    include_night=False lässt nighttime_kwh weg: Ladeziel im GO-Fenster, da der
    Nachtverbrauch während Laden/Pause übers Netz läuft (nicht aus dem Akku).

    Gibt None zurück wenn PV-Feature deaktiviert ist (pv_forecast_kwh < 0).
    """
    if ctx.pv_forecast_kwh < 0:
        return None
    evening_need = ctx.evening_consumption_w / 1000.0 * 6.0
    pv_effective = ctx.pv_forecast_kwh * ctx.pv_optimism_factor
    day_evening_need = ctx.pv_self_consumption_kwh + evening_need
    night_kwh = ctx.nighttime_kwh if include_night else 0.0
    return min(
        total_max_kwh,
        ctx.bridge_kwh + night_kwh + max(0.0, day_evening_need - pv_effective),
    )


# ==================================================
# RULE BASE
# ==================================================

class BaseRule:
    def evaluate(
        self,
        engine: "DecisionEngine",
        ctx: DecisionContext,
    ) -> Optional[DecisionResult]:
        raise NotImplementedError


# ==================================================
# RULES
# ==================================================

class EmergencyRule(BaseRule):
    def evaluate(self, engine, ctx):
        if emergency_needed(ctx):
            return DecisionResult(
                action="emergency",
                ac_mode="input",
                charge_w=min(ctx.max_charge_w, ctx.emergency_charge_w),
                discharge_w=0.0,
                reason="emergency_latched_charge",
            )
        return None


class SelfConsumptionRule(BaseRule):
    """Eigenverbrauch / Netzbezugsschutz (EnWG 14a Modul 3).

    Grundsatz: der Akku deckt die Hauslast statt Netzbezug, wann immer es
    wirtschaftlich ist (price_now über Break-Even). Die Energie-Budgetierung
    passiert im Coordinator und steckt in ``cover_cap_w``:

    - Vor dem teuren Fenster (15–20): nur Energie über der Peak-Reserve nutzen
      (sonst ``cover_cap_w = 0`` → aufsparen), Cap = max_discharge.
    - Im Fenster: Cap = volle Geräteleistung, keine Rationierung bis 20 Uhr
      (gleicher Preis im ganzen Fenster → Strecken bringt nichts).
    - Nach dem Fenster: frei decken bis soc_min.

    Höchste Priorität nach EmergencyRule (Akkuschutz bleibt vorrangig).
    """

    def evaluate(self, engine, ctx):
        if ctx.cover_cap_w <= 0.0:
            return None
        if ctx.ai_mode == "manual":
            return None
        # Schnellladen der Wallbox / BYD-Ladung kann der Akku nicht decken bzw.
        # würde einen Energiekreis erzeugen → nicht eingreifen.
        if engine._wallbox_blocks_discharge(ctx) or engine._byd_blocks_discharge(ctx):
            return None
        # Nacht-Brückenreserve (00–05) hat Vorrang.
        if engine._bridge_reserve_blocks_discharge(ctx):
            return None
        # Bereits Überschuss/Export → kein Netzbezug, nichts zu decken.
        # Ausnahme: Die Entladung läuft schon. Dann regelt delta_discharge die
        # Einspeisung über EXPORT_GUARD aus (Output senken). Sonst fiel die Engine
        # auf idle, beide Geräte gingen auf 0 W, und der Regler fing wieder bei 0 an
        # (07.12., 17:30–18:00: taktende Last, jede Minute ~1,5 kW Bezugsspitze).
        discharging = regulated_discharge_running(ctx.prev_reason, ctx.prev_discharge_w)
        if not discharging and engine._is_real_export(ctx):
            return None
        # PV-Ladung läuft und der Bezug ist kleiner als die Ladeleistung: Weniger laden
        # reicht, das regelt PvRule. Ein Wechsel auf Entladen stoppte die Ladung ganz.
        # Dann ging der volle Überschuss ins Netz, und PvRule fing wieder bei 0 W an
        # (05.12., 12:00–13:30: alle 2–3 Min, bis 2,8 kW Einspeisung).
        if (
            ctx.prev_reason == "pv_surplus_charge"
            and ctx.prev_charge_w > 0.0
            and ctx.grid_import_w <= ctx.prev_charge_w
        ):
            return None
        if ctx.soc <= ctx.soc_min:
            return None
        # Wirtschaftlichkeit: nur decken, wenn Preis über Break-Even liegt.
        if (
            ctx.cover_breakeven is not None
            and ctx.price_now is not None
            and ctx.price_now <= ctx.cover_breakeven
        ):
            return None
        discharge_w = engine._delta_discharge_capped(ctx, ctx.cover_cap_w)
        if discharge_w > 0:
            return DecisionResult(
                action="discharge",
                ac_mode="output",
                charge_w=0.0,
                discharge_w=discharge_w,
                reason="grid_protect_discharge" if ctx.grid_protect_active else "self_consumption_discharge",
            )
        return None


class PeakRule(BaseRule):
    def evaluate(self, engine, ctx):
        # Peak-Reserve hat Vorrang: Mit Preisdaten heißt cover_cap_w = 0, dass der
        # Coordinator die Energie für teurere Folge-Slots aufspart. Ein erzwungenes
        # Entladen hier würde die Reserve vorzeitig leeren (29.11.: Tagespreis
        # 0,326 € > Schwelle 0,29 €, SF1 bis 15 Uhr von 90 auf 22 % entladen).
        if ctx.cover_breakeven is not None and ctx.cover_cap_w <= 0.0:
            return None
        if engine._byd_blocks_discharge(ctx) or engine._wallbox_blocks_discharge(ctx):
            return None
        if engine._bridge_reserve_blocks_discharge(ctx):
            return None
        if ctx.soc < ctx.soc_max and engine._delta_charge(ctx) > 0:
            return None
        if engine._is_real_export(ctx):
            return None
        if (
            ctx.soc > ctx.soc_min + 5
            and ctx.ai_mode in ("automatic", "winter", "summer")
        ):
            if engine._detect_adaptive_peak(ctx):
                discharge_w = engine._delta_discharge(ctx)
                return DecisionResult(
                    action="discharge",
                    ac_mode="output",
                    charge_w=0.0,
                    discharge_w=discharge_w,
                    reason="adaptive_peak_discharge",
                )

            if (
                ctx.price_now is not None
                and ctx.price_now >= ctx.very_expensive_threshold
            ):
                discharge_w = engine._delta_discharge(ctx)
                return DecisionResult(
                    action="discharge",
                    ac_mode="output",
                    charge_w=0.0,
                    discharge_w=discharge_w,
                    reason="very_expensive_force_discharge",
                )
        return None


class PlanningRule(BaseRule):
    def evaluate(self, engine, ctx):
        if engine._byd_blocks_charge(ctx):
            return None
        return engine._planning_result





class PvRule(BaseRule):
    def evaluate(self, engine, ctx):
        if ctx.ai_mode == "manual":
            return None
        if engine._byd_blocks_charge(ctx):
            return None
        # Nicht auf Laden wechseln wenn Zendure gerade entladen hat.
        # Kurzer Export durch eigene Entladung ist kein PV-Überschuss-Signal.
        if ctx.prev_discharge_w > 0:
            return None
        # Wenn wir gerade aktiv planen zu laden,
        # soll PV diese Entscheidung nicht überschreiben
        if engine._planning_result is not None:
            return None

        if ctx.soc < ctx.soc_max:
            # Nur eigene PV-Ladung weiterregeln. Kam die Ladeleistung aus einer anderen
            # Regel (Notladung, Nacht, Planung), startet PvRule bei 0 W, statt sie aus
            # dem Netz langsam herunterzufahren (29.11.: 2,4 kW ohne PV, 4.4.21).
            pv_ctx = ctx
            if ctx.prev_reason != "pv_surplus_charge" and ctx.prev_charge_w > 0:
                pv_ctx = dataclasses.replace(ctx, prev_charge_w=0.0)
            charge_w = engine._delta_charge(pv_ctx)

            if charge_w > 0:
                return DecisionResult(
                    action="charge",
                    ac_mode="input",
                    charge_w=charge_w,
                    discharge_w=0.0,
                    reason="pv_surplus_charge",
                )

        return None


class SummerRule(BaseRule):
    def evaluate(self, engine, ctx):
        # Peak-Reserve hat Vorrang (wie PeakRule, 4.4.21): sonst entlädt der Sommer-
        # Modus vor einem teureren Fenster bis soc_min.
        if ctx.cover_breakeven is not None and ctx.cover_cap_w <= 0.0:
            return None
        if (
            engine._byd_blocks_discharge(ctx)
            or engine._wallbox_blocks_discharge(ctx)
            or engine._bridge_reserve_blocks_discharge(ctx)
        ):
            return None
        if (
            ctx.ai_mode == "summer"
            or (ctx.ai_mode == "automatic" and ctx.season == "summer")
        ):
            if ctx.soc > ctx.soc_min:
                # _delta_discharge() übernimmt den Exportschutz via EXPORT_GUARD:
                # Net-Export > 100W → aggressive Kürzung auf 0W
                # Net-Export 0–100W → Entladung bleibt stabil (kein Reset)
                discharge_w = engine._delta_discharge(ctx)
                if discharge_w > 0:
                    return DecisionResult(
                        action="discharge",
                        ac_mode="output",
                        charge_w=0.0,
                        discharge_w=discharge_w,
                        reason="summer_cover_deficit",
                    )
        return None


class ManualRule(BaseRule):
    def evaluate(self, engine, ctx):
        if ctx.ai_mode != "manual":
            return None

        if ctx.manual_action == "charge":
            return DecisionResult(
                action="charge",
                ac_mode="input",
                charge_w=ctx.max_charge_w,
                discharge_w=0.0,
                reason="manual_charge",
            )

        if ctx.manual_action == MANUAL_CONST_DISCHARGE:
            # Wallbox lädt → discharge_w=0, Zendure bleibt im Output-Modus aber gibt nichts ab.
            # Kein Moduswechsel auf idle. max_discharge_w Einstellung bleibt erhalten.
            # Im GO-Fenster (00–05h) übernimmt NightWindowController — falls er None zurückgibt
            # (constant_discharge pass-through), greift diese Regel.
            if engine._wallbox_blocks_discharge(ctx):
                return DecisionResult(
                    action="discharge",
                    ac_mode="output",
                    charge_w=0.0,
                    discharge_w=0.0,
                    reason="manual_constant_discharge",
                )
            # BYD lädt → kein Entladen (verhindert Energiekreis: BYD lädt, Zendure entlädt)
            # Brückenreserve fast erreicht → Entladung stoppen (Schutz für Morgenstunden)
            if engine._byd_blocks_discharge(ctx, legacy=True) or engine._bridge_reserve_blocks_discharge(ctx):
                return DecisionResult(
                    action="idle",
                    ac_mode="input",
                    charge_w=0.0,
                    discharge_w=0.0,
                    reason="manual_idle",
                )
            return DecisionResult(
                action="discharge",
                ac_mode="output",
                charge_w=0.0,
                discharge_w=float(ctx.max_discharge_w),
                reason="manual_constant_discharge",
            )

        if ctx.manual_action == "discharge":
            if (
                engine._byd_blocks_discharge(ctx)
                or engine._wallbox_blocks_discharge(ctx)
                or engine._bridge_reserve_blocks_discharge(ctx)
            ):
                return DecisionResult(
                    action="idle",
                    ac_mode="input",
                    charge_w=0.0,
                    discharge_w=0.0,
                    reason="manual_idle",
                )
            discharge_w = engine._delta_discharge(ctx)
            return DecisionResult(
                action="discharge",
                ac_mode="output",
                charge_w=0.0,
                discharge_w=discharge_w,
                reason="manual_discharge",
            )

        return DecisionResult(
            action="idle",
            ac_mode="input",
            charge_w=0.0,
            discharge_w=0.0,
            reason="manual_idle",
        )


# ==================================================
# NIGHT WINDOW CONTROLLER
# ==================================================

class NightWindowController:
    """Steuert alle Entscheidungen im GO-Fenster (00–05 Uhr).

    Ersetzt NightChargeRule als eigenständiger Controller.
    DecisionEngine delegiert das 00–05-Fenster vollständig hierher.

    Vorbereitet für EnWG 14a Modul 3:
    - round_trip_efficiency aus Geräteprofil
    - discharge_is_profitable() berechnet Break-Even nach Wandlungsverlusten
    - Laden vs. Entladen vs. Idle an einem Ort entschieden
    """

    def __init__(self, round_trip_efficiency: float = 0.90) -> None:
        self._round_trip_efficiency = round_trip_efficiency
        self.last_assessment: Optional[NightEnergyAssessment] = None
        self._z_charging_active: bool = False  # True solange Zendure im GO-Fenster lädt

    # --------------------------------------------------
    # Energiebilanz — einzige Implementierung dieser Logik
    # --------------------------------------------------

    def assess(self, ctx: DecisionContext) -> NightEnergyAssessment:
        pv_forecast = max(0.0, ctx.pv_forecast_kwh)  # < 0 = deaktiviert → konservativ 0

        z_usable   = max(0.0, (ctx.soc - ctx.soc_min) / 100.0 * ctx.battery_capacity_kwh)
        z_capacity = ctx.battery_capacity_kwh * (ctx.soc_max - ctx.soc_min) / 100.0
        byd_usable = (
            max(0.0, ctx.additional_battery_soc / 100.0 * ctx.additional_battery_capacity_kwh)
            if ctx.additional_battery_soc >= 0 else 0.0
        )
        total_capacity = z_capacity + ctx.additional_battery_capacity_kwh
        battery_usable = z_usable + byd_usable

        projected_at_5 = battery_usable - ctx.nighttime_kwh
        # Punkt 1: PV-Netto über den Tag (08–18). Positiv = PV lädt den Akku,
        # negativ = der Akku deckt den Tag-Selbstverbrauch, den PV nicht trägt
        # (Modul 3: tagsüber Akku statt Netz). Früher wurde nur der Überschuss
        # gezählt (max(0, …)) → Nachtladung zu knapp, sobald tagsüber entladen wird.
        pv_net = pv_forecast * ctx.pv_optimism_factor - ctx.pv_self_consumption_kwh
        evening_need   = ctx.evening_consumption_w / 1000.0 * 6.0  # 18–24 Uhr = 6h
        bridge_covered = projected_at_5 >= ctx.bridge_kwh

        if bridge_covered:
            battery_at_08 = projected_at_5 - ctx.bridge_kwh
            # battery_at_18 darf negativ werden = Akku tagsüber leergelaufen →
            # zwingt entsprechend mehr Nachtladung (charge_needed unten).
            battery_at_18 = min(total_capacity, battery_at_08 + pv_net)
            evening_covered = battery_at_18 >= evening_need
        else:
            battery_at_18   = 0.0
            evening_covered = False

        if not bridge_covered:
            if battery_usable >= ctx.bridge_kwh:
                # Entladeschutz genügt: der aktuelle Stand deckt die Brücke bereits.
                # projected_at_5 unterschreitet bridge_kwh nur, weil die Formel den
                # erwarteten Nachtverbrauch pessimistisch abzieht — der aber gar nicht
                # anfällt, solange Zendure/BYD nicht entladen (ac_mode=input hält den
                # Stand). Laden wäre hier unnötig; reines Pausieren reicht (Regression,
                # vor einigen Wochen versehentlich entfernt).
                charge_needed = 0.0
            else:
                # battery_usable < bridge_kwh: echter Ladebedarf. Ziel ist, den
                # aktuellen Stand auf bridge_kwh anzuheben — nicht projected_at_5,
                # denn der erwartete Nachtverbrauch fällt durch den Entladeschutz
                # (ac_mode=input während des Ladens) ohnehin nicht an.
                charge_needed = max(0.0, ctx.bridge_kwh - battery_usable)
        elif not evening_covered:
            # Ladebedarf OHNE Nachtverbrauch: solange geladen/pausiert wird
            # (ac_mode=input), läuft der Hausverbrauch 00–05 Uhr übers Netz und
            # zehrt nicht am Akku. Mit nighttime_kwh würde um 00:00 der volle
            # Nachtverbrauch als Ladebedarf gezählt → zu viel Ladung, Overflow
            # in die BYD (Analyse 2026-11-01). evening_covered (inkl. Nacht)
            # bleibt Schwelle für "Entladen erlaubt"; dazwischen = Pause.
            battery_at_18_hold = min(total_capacity, battery_usable - ctx.bridge_kwh + pv_net)
            charge_needed = max(0.0, evening_need - battery_at_18_hold)
        else:
            charge_needed = 0.0

        # Punkt 3 (PLAN_MODUL3_IMPROVEMENTS.md): Tagesziel inkl. Peak-Fenster ab 15 Uhr,
        # dieselbe PV-bewusste Formel wie DecisionEngine._calc_pv_aware_zendure_target_soc
        # (PlanningRule). Verhindert, dass PlanningRule nach 5 Uhr zum teureren Tagespreis
        # nachladen muss, wenn die PV-Prognose den Tagesverbrauch nicht deckt. Bei
        # ausreichender PV-Prognose ≈ bridge_kwh (kein Effekt auf bestehendes Verhalten).
        # day_target_covered (inkl. Nachtverbrauch) entscheidet, ob nachts entladen
        # werden darf. Der Ladebedarf zählt den Nachtverbrauch dagegen nicht mit
        # (läuft während Laden/Pause übers Netz, s. evening-Zweig oben).
        day_target_kwh = _pv_aware_day_target_kwh(ctx, total_capacity)
        day_target_covered = day_target_kwh is None or battery_usable >= day_target_kwh
        if day_target_kwh is not None and not day_target_covered:
            day_hold_kwh = _pv_aware_day_target_kwh(ctx, total_capacity, include_night=False)
            charge_needed = max(charge_needed, day_hold_kwh - battery_usable)

        # Absenkschutz: Ein einmal geplantes Nachtziel bleibt bestehen, bis es erreicht
        # ist, auch wenn die PV-Prognose zwischendurch steigt (Solcast-Update 16.11.:
        # 4,1 → 7,2 kWh um 02:24, BYD stoppte bei 35 % statt 71 %). Nicht gedeckt, bis
        # das Ziel erreicht ist → weiter laden, nachts nicht entladen.
        floor = ctx.night_target_floor_kwh
        if floor is not None and floor - battery_usable > charge_needed:
            charge_needed = floor - battery_usable
            day_target_covered = False

        z_charge = min(max(0.0, z_capacity - z_usable), charge_needed)
        if ctx.calibration_due:
            # Kalibrierung: Zendure bis 100 % — BydManager pausiert die BYD-Entladung
            # dadurch automatisch (z_charge >= 0.2), BYD-Overflow bleibt korrekt.
            # Phase 6: nur das fällige Gerät (SoC und Kapazität des Geräts). Die
            # Zielanzeige in byd_manager rechnet mit Mittel-SoC und Gesamtkapazität;
            # das verfälscht nur die angezeigte Zendure-Ziel-SoC, nicht die Steuerung.
            cal_soc = ctx.calibration_soc if ctx.calibration_soc is not None else ctx.soc
            cal_cap = (
                ctx.calibration_capacity_kwh
                if ctx.calibration_capacity_kwh is not None else ctx.battery_capacity_kwh
            )
            z_charge = max(z_charge, max(0.0, (100.0 - cal_soc) / 100.0 * cal_cap))

        return NightEnergyAssessment(
            bridge_covered=bridge_covered,
            evening_covered=evening_covered,
            day_target_covered=day_target_covered,
            charge_needed_kwh=charge_needed,
            z_charge_kwh=z_charge,
            projected_at_5=projected_at_5,
            battery_at_18=max(0.0, battery_at_18),  # Anzeige: kein negativer Energiewert
            evening_need=evening_need,
            target_total_kwh=battery_usable + charge_needed,
        )

    # --------------------------------------------------
    # Fenster-Ownership
    # --------------------------------------------------

    def is_active(self, ctx: DecisionContext) -> bool:
        """True wenn der Controller das GO-Fenster ownt.

        False wenn ManualRule übernehmen soll:
        ai_mode == 'manual' + manual_action in {'charge', 'discharge'}.
        In diesem Fall gibt evaluate() None zurück — ManualRule greift.
        """
        if not (0 <= ctx.now.hour < 5):
            return False
        if ctx.ai_mode == "manual" and ctx.manual_action not in (
            "", "standby", "constant_discharge"
        ):
            return False
        return True

    # --------------------------------------------------
    # Profitabilitätsprüfung (EnWG 14a Modul 3 vorbereitet)
    # --------------------------------------------------

    def discharge_is_profitable(self, ctx: DecisionContext) -> bool:
        """True wenn Entladen nach Wandlungsverlusten profitabel ist.

        Break-Even = avg_charge_price / round_trip_efficiency.
        Entladen lohnt sich nur wenn price_now > Break-Even.

        Fallback ohne avg_charge_price: price_now >= very_expensive_threshold
        (entspricht dem früheren PeakRule-Verhalten für das 00–05-Fenster).

        Relevant für EnWG 14a Modul 3: bekannte Niedertarif-Einkaufspreise
        machen den Break-Even-Vergleich besonders wichtig.
        """
        if ctx.price_now is None:
            return False
        if ctx.avg_charge_price is None:
            return ctx.price_now >= ctx.very_expensive_threshold
        break_even = ctx.avg_charge_price / self._round_trip_efficiency
        return ctx.price_now > break_even

    # --------------------------------------------------
    # Hauptentscheidung
    # --------------------------------------------------

    def evaluate(
        self,
        engine: "DecisionEngine",
        ctx: DecisionContext,
    ) -> Optional[DecisionResult]:
        """Entscheidung für das GO-Fenster (00–05 Uhr).

        Gibt None zurück wenn ManualRule übernehmen soll (manual + charge/discharge).
        In allen anderen Fällen: immer ein vollständiges DecisionResult.

        4-Layer-Ablauf:
            1. assess()               — Energiebilanz (reine Physik, keine Seiteneffekte)
            2. _apply_constraints()   — Energie-Constraints (Emergency, Ladebedarf)
            3. _apply_system_guards() — Geräte-Koordination (BYD, Wallbox)
            4. _apply_policy()        — Strategie (Entladen, Manual, Idle)
        """
        # Manuelles Laden/Entladen: ManualRule übernimmt
        if ctx.ai_mode == "manual" and ctx.manual_action not in (
            "", "standby", "constant_discharge"
        ):
            return None

        self.last_assessment = self.assess(ctx)

        decision = self._apply_constraints(engine, ctx, self.last_assessment)
        if decision is not None:
            return decision

        decision = self._apply_system_guards(engine, ctx)
        if decision is not None:
            return decision

        return self._apply_policy(engine, ctx, self.last_assessment)

    def _apply_constraints(
        self,
        engine: "DecisionEngine",
        ctx: DecisionContext,
        a: NightEnergyAssessment,
    ) -> Optional[DecisionResult]:
        """Energie-Constraints — physikgetrieben, nicht-verhandelbar.

        Gibt ein DecisionResult zurück wenn ein Constraint greift,
        sonst None (weiter zu _apply_system_guards).

        Constraints (in Priorität):
            1. Emergency            — Notladung
            2. Kalibrierung fällig  — Laden auf 100 % (günstig statt zum Peak-Preis)
            3. Ladebedarf vorhanden — Laden oder Pause (getrieben durch bridge/evening)
        """
        # 1. Emergency hat absolute Priorität — auch im Nachtfenster
        if emergency_needed(ctx):
            return DecisionResult(
                action="emergency", ac_mode="input",
                charge_w=min(ctx.max_charge_w, ctx.emergency_charge_w),
                discharge_w=0.0,
                reason="emergency_latched_charge",
                layer="constraints",
            )

        # 2. Kalibrierung bald fällig: jetzt im GO-Fenster auf 100 % laden. Erreicht der
        #    Akku 100 %, setzt die Firmware den 30-Tage-Zähler zurück — sonst erzwingt sie
        #    die Kalibrierung selbst und lädt dann ggf. zum Peak-Preis (z.B. 17–20 Uhr).
        #    calibration_due wird bei 100 % automatisch False (next_calibration +30 Tage).
        cal_soc = ctx.calibration_soc if ctx.calibration_soc is not None else ctx.soc
        if ctx.calibration_due and cal_soc < 100.0:
            if engine._byd_blocks_charge(ctx):
                return DecisionResult(
                    action="idle", ac_mode="input",
                    charge_w=0.0, discharge_w=0.0,
                    reason="night_charge_byd_discharging",
                    layer="constraints",
                )
            if ctx.max_charge_w > 0:
                return DecisionResult(
                    action="charge", ac_mode="input",
                    charge_w=ctx.max_charge_w, discharge_w=0.0,
                    reason="night_charge_calibration",
                    target_soc=100.0,
                    layer="constraints",
                )

        # 3. Energie-Physik: Brücke, Abend oder Tagesziel (Peak ab 15 Uhr) nicht gedeckt
        needs_charge = not a.bridge_covered or not a.evening_covered or not a.day_target_covered
        if needs_charge:
            # Lade-Guard: BYD entlädt gerade → kein Energiekreislauf (Charge-Constraint)
            if engine._byd_blocks_charge(ctx):
                return DecisionResult(
                    action="idle", ac_mode="input",
                    charge_w=0.0, discharge_w=0.0,
                    reason="night_charge_byd_discharging",
                    layer="constraints",
                )
            if ctx.max_charge_w <= 0:
                return DecisionResult(
                    action="idle", ac_mode="input",
                    charge_w=0.0, discharge_w=0.0,
                    reason="night_charge_no_capacity",
                    layer="constraints",
                )
            # Starten: z_charge >= 0.2 kWh.  Fortsetzen: Flag gesetzt + noch Bedarf vorhanden.
            # _z_charging_active ist ein In-Memory-Flag — kein Persist, kein prev_charge_w.
            # Damit robust gegen Coordinator-Reload oder kurze Idle-Zyklen durch _apply_soc_guards.
            if a.z_charge_kwh >= 0.2 or (self._z_charging_active and a.z_charge_kwh > 0):
                self._z_charging_active = True
                return DecisionResult(
                    action="charge", ac_mode="input",
                    charge_w=ctx.max_charge_w, discharge_w=0.0,
                    reason="night_charge_go_window",
                    layer="constraints",
                )
            self._z_charging_active = False
            if not a.bridge_covered and a.charge_needed_kwh == 0.0:
                # battery_usable >= bridge_kwh (s. assess()): kein Ladebedarf, nur
                # Entladeschutz nötig — eigener reason zur Unterscheidung von
                # "z_charge < 0.2 kWh trotz echtem Bedarf" im Rule-Trace-Log.
                return DecisionResult(
                    action="idle", ac_mode="input",
                    charge_w=0.0, discharge_w=0.0,
                    reason="night_bridge_discharge_protection",
                    layer="constraints",
                )
            return DecisionResult(
                action="idle", ac_mode="input",
                charge_w=0.0, discharge_w=0.0,
                reason="night_charge_pause",
                layer="constraints",
            )

        self._z_charging_active = False  # Brücke + Abend + Tagesziel gedeckt → Laden abgeschlossen
        return None  # kein Energie-Constraint aktiv → System-Guards prüfen

    def _apply_system_guards(
        self,
        engine: "DecisionEngine",
        ctx: DecisionContext,
    ) -> Optional[DecisionResult]:
        """Geräte-Koordinations-Guards — verhindert Entladen bei System-Konflikten.

        Wird nur erreicht wenn _apply_constraints None zurückgab (Batterie sicher,
        kein Ladebedarf). Trennt Geräte-Koordinationslogik von Energie-Physik und Strategie.

        Guards (in Priorität):
            1. Wallbox   → Output-Modus halten, 0 W abgeben (kein Netzstrom, schnelle Reaktion)
            2. BYD lädt  → kein Entladen (Energie-Loop verhindern)
            3. BYD-Zyklus aktiv → Zendure halten bis BYD-Ladezyklus abgeschlossen

        Hinweis zu _bridge_reserve_blocks_discharge(): im NWC-Pfad redundant.
        Wenn hier: bridge_covered = True → battery_usable >= bridge_kwh + nighttime_kwh
        → battery_usable > bridge_kwh → bridge_reserve immer False.
        (Gilt strikt solange nighttime_kwh > 0, was im 00–05h-Fenster immer der Fall ist.)
        """
        # Wallbox zuerst: Output-Modus halten, aber 0 W abgeben
        # (Priorität über BYD — spiegelt das ursprüngliche manual-Policy-Verhalten)
        if engine._wallbox_blocks_discharge(ctx):
            return DecisionResult(
                action="discharge", ac_mode="output",
                charge_w=0.0, discharge_w=0.0,
                reason="night_guard_wallbox",
                layer="guards",
            )
        if engine._byd_blocks_discharge(ctx, legacy=True):
            return DecisionResult(
                action="idle", ac_mode="input",
                charge_w=0.0, discharge_w=0.0,
                reason="night_guard_byd_charging",
                layer="guards",
            )
        # BYD-Systemzustand: lädt noch oder Ladebedarf aus letztem Zyklus
        if ctx.night_charge_required or ctx.night_charge_active:
            return DecisionResult(
                action="idle", ac_mode="input",
                charge_w=0.0, discharge_w=0.0,
                reason="night_charge_pause",
                layer="guards",
            )
        return None  # keine Guards aktiv → Policy entscheidet

    def _apply_policy(
        self,
        engine: "DecisionEngine",
        ctx: DecisionContext,
        a: NightEnergyAssessment,
    ) -> DecisionResult:
        """Strategie — wird nur erreicht wenn Constraints und Guards nicht gegriffen haben.

        Keine Guard-Aufrufe hier — Trennung zwischen Strategie und Geräte-Koordination.

        Policies (in Priorität):
            1. Manual constant_discharge — Entladen auf max_discharge_w, kein Profit-Check
            2. Auto profitable discharge — Entladen wenn Break-Even überschritten
            3. Idle                      — kein Eingriff nötig
        """
        # 1. Manual constant_discharge: Guards bereits durch _apply_system_guards abgedeckt
        if ctx.ai_mode == "manual" and ctx.manual_action == MANUAL_CONST_DISCHARGE:
            return DecisionResult(
                action="discharge", ac_mode="output",
                charge_w=0.0, discharge_w=float(ctx.max_discharge_w),
                reason="manual_constant_discharge",
                layer="policy",
            )

        # 2. Auto: Entladen zur Last-Deckung (Brücke/Abend bereits durch _apply_constraints gesichert)
        if ctx.soc > ctx.soc_min + 5:
            discharge_w = engine._delta_discharge(ctx)
            if discharge_w > 0:
                return DecisionResult(
                    action="discharge", ac_mode="output",
                    charge_w=0.0, discharge_w=discharge_w,
                    reason="night_discharge_cover_load",
                    layer="policy",
                )

        # 3. Kein Eingriff nötig
        return DecisionResult(
            action="idle", ac_mode="input",
            charge_w=0.0, discharge_w=0.0,
            reason="night_no_intervention_needed",
            layer="policy",
        )


# ==================================================
# ENGINE
# ==================================================

class DecisionEngine:
    def __init__(self, night_controller: NightWindowController) -> None:
        self._night_controller = night_controller
        self._rules = [
            EmergencyRule(),
            SelfConsumptionRule(),
            PeakRule(),
            PlanningRule(),
            PvRule(),
            SummerRule(),
            ManualRule(),
        ]
        self._planning_result: Optional[DecisionResult] = None  # per-cycle cache

    # -------------------------------------------------
    # Helper methods
    # -------------------------------------------------

    _EXPORT_THRESHOLD_W: float = 100.0

    def _is_real_export(self, ctx: DecisionContext) -> bool:
        """True wenn Netto-Export > 100W (Zähler exportiert signifikant ins Netz)."""
        net = ctx.grid_import_w - ctx.grid_export_w
        return net < -self._EXPORT_THRESHOLD_W

    def _byd_blocks_discharge(self, ctx: DecisionContext, legacy: bool = False) -> bool:
        """BYD lädt → Zendure darf nicht entladen (Energie-Loop verhindern).
        Schwellwert 30 W filtert Restwerte beim Pausieren und Messrauschen heraus.

        legacy=True erzwingt die alte Regel (hysteresegefilterte Ladung > 30 W). Sie
        gilt für Pfade, die nichts ausregeln oder unverändert bleiben sollen:
        Konstant-Entladung mit fester Leistung und der Nacht-Guard (00–05 Uhr).

        Liefert der Coordinator byd_discharge_block, gilt dessen Urteil: gesperrt
        wird nur bei echter BYD-Ladung (groß oder anhaltend). Kleine Ladung, mit
        der der BYD Überschwingen des Zendure aufnimmt, regelt _delta_discharge aus."""
        if not legacy and ctx.byd_discharge_block is not None:
            return bool(ctx.byd_discharge_block)
        return float(ctx.additional_battery_charge_w or 0.0) > 30.0

    def _byd_blocks_charge(self, ctx: DecisionContext) -> bool:
        """BYD entlädt → Zendure darf nicht laden (Energie-Loop verhindern).
        Schwellwert 120 W filtert kurze Lastimpulse und Messrauschen heraus."""
        return float(ctx.additional_battery_discharge_w or 0.0) > 120.0

    def _wallbox_blocks_discharge(self, ctx: DecisionContext) -> bool:
        """Wallbox lädt → Zendure darf nicht entladen (nur wenn Schalter aktiv)."""
        if not ctx.wallbox_block_enabled:
            return False
        return float(ctx.wallbox_active_w or 0.0) > 0.0

    def _bridge_reserve_blocks_discharge(self, ctx: DecisionContext) -> bool:
        """Safety-Guard: Im GO-Fenster (00–05 Uhr lokal) kein Entladen wenn
        kombinierte Kapazität ≤ bridge_kwh — Brückenzeit (05–08 Uhr) wäre nicht mehr
        abdeckbar. NightChargeRule greift bei vorgelagerter Gefährdung bereits ein."""
        if not (0 <= ctx.now.hour < 5):
            return False
        z_usable = max(0.0, (ctx.soc - ctx.soc_min) / 100.0 * ctx.battery_capacity_kwh)
        byd_usable = (
            max(0.0, ctx.additional_battery_soc / 100.0 * ctx.additional_battery_capacity_kwh)
            if ctx.additional_battery_soc >= 0 and ctx.additional_battery_capacity_kwh > 0
            else 0.0
        )
        return (z_usable + byd_usable) <= ctx.bridge_kwh

    def _compute_base_price(self, prices: List[float]) -> float:
        avg_price = sum(prices) / len(prices)
        median_price = statistics.median(prices)
        return min(avg_price, median_price)

    def _compute_peak_threshold(self, prices: List[float], peak_factor: float) -> float:
        base_price = self._compute_base_price(prices)
        return base_price * peak_factor

    def _compute_valley_threshold(self, prices: List[float], valley_factor: float) -> float:
        base_price = self._compute_base_price(prices)
        return base_price * valley_factor

    # -------------------------------------------------
    # Delta delegation
    # -------------------------------------------------

    def _to_power_ctx(self, ctx: DecisionContext) -> PowerContext:
        return PowerContext(
            soc=ctx.soc,
            soc_min=ctx.soc_min,
            soc_max=ctx.soc_max,
            max_charge_w=ctx.max_charge_w,
            max_discharge_w=ctx.max_discharge_w,
            grid_import_w=ctx.grid_import_w,
            grid_export_w=ctx.grid_export_w,
            prev_discharge_w=ctx.prev_discharge_w,
            prev_charge_w=ctx.prev_charge_w,
            profile=ctx.profile,
            measured_discharge_w=(
                ctx.zendure_discharge_measured_w
                if ctx.zendure_discharge_measured_w >= 0.0
                else None
            ),
        )

    def _discharge_power_ctx(self, ctx: DecisionContext) -> PowerContext:
        """PowerContext für die Entladung: kleine BYD-Ladung zählt wie Einspeisung,
        damit der Regler den Output um diesen Betrag zurücknimmt."""
        pc = self._to_power_ctx(ctx)
        pc.grid_export_w = float(pc.grid_export_w) + float(ctx.byd_charge_soft_w or 0.0)
        return pc

    def _delta_discharge(self, ctx: DecisionContext) -> float:
        return PowerController.delta_discharge(self._discharge_power_ctx(ctx))

    def _delta_discharge_capped(self, ctx: DecisionContext, cap_w: float) -> float:
        """Wie _delta_discharge, aber mit eigenem Entlade-Cap (Eigenverbrauchs-Budget)."""
        pc = self._discharge_power_ctx(ctx)
        pc.max_discharge_w = float(cap_w)
        return PowerController.delta_discharge(pc)

    def _delta_charge(self, ctx: DecisionContext) -> float:
        return PowerController.delta_charge(self._to_power_ctx(ctx))

    # -------------------------------------------------
    # Peak detection
    # -------------------------------------------------

    def _detect_adaptive_peak(self, ctx: DecisionContext) -> bool:
        if not ctx.price_points or ctx.price_now is None:
            return False

        prices = [p.price for p in ctx.price_points]
        if not prices:
            return False

        threshold = self._compute_peak_threshold(prices, ctx.peak_factor)

        # Normal peak detection
        if ctx.price_now >= threshold:
            return True

        # ------------------------------------------------
        # Early spike detection
        # ------------------------------------------------
        future_slots = sorted(
            [p for p in ctx.price_points if p.start > ctx.now],
            key=lambda p: p.start,
        )

        for slot in future_slots:
            minutes_ahead = (slot.start - ctx.now).total_seconds() / 60

            if minutes_ahead > 60:
                break

            if slot.price >= threshold * 1.15:
                return True

        return False

    # -------------------------------------------------
    # PV-Forecast-basierte Ziel-SoC-Berechnung (v3.2)
    # -------------------------------------------------

    def _calc_pv_aware_zendure_target_soc(self, ctx: DecisionContext) -> Optional[float]:
        """Berechnet den PV-bewussten Zendure-Ziel-SoC.

        Gibt None zurück wenn:
        - Feature deaktiviert (pv_forecast_kwh < 0)
        - Sensor nicht verfügbar

        Formeln:
            z_usable    = max(0; (soc - soc_min) / 100 × battery_capacity_kwh)
            byd_usable  = max(0; additional_battery_soc / 100 × additional_battery_capacity_kwh)
            z_capacity  = battery_capacity_kwh × (soc_max - soc_min) / 100
            total_max   = z_capacity + additional_battery_capacity_kwh
            evening_need = evening_consumption_w / 1000 × 6h
            pv_effective = pv_forecast_kwh × pv_optimism_factor
            target_total = min(total_max; bridge_kwh + nighttime_kwh + max(0; (pv_self_consumption_kwh + evening_need) - pv_effective))
            charge_needed = max(0; target_total - (z_usable + byd_usable))
            z_charge    = min(z_capacity - z_usable; charge_needed)
            z_target_soc = min(soc_max; soc + z_charge / battery_capacity_kwh × 100)

        Hinweis: target_total kommt aus der gemeinsamen Formel _pv_aware_day_target_kwh
        (Punkt 3, PLAN_MODUL3_IMPROVEMENTS.md) — seit v4.4.2 zieht auch
        NightWindowController.assess() denselben Wert heran (als day_target_covered),
        damit das GO-Fenster (0–5 Uhr) das Peak-Fenster ab 15 Uhr vorlädt, statt dass
        PlanningRule hier tagsüber teurer nachladen muss.
        """
        z_usable = max(0.0, (ctx.soc - ctx.soc_min) / 100.0 * ctx.battery_capacity_kwh)

        byd_usable = 0.0
        if ctx.additional_battery_soc >= 0 and ctx.additional_battery_capacity_kwh > 0:
            byd_usable = max(0.0, ctx.additional_battery_soc / 100.0 * ctx.additional_battery_capacity_kwh)

        total_avail = z_usable + byd_usable

        z_capacity = ctx.battery_capacity_kwh * (ctx.soc_max - ctx.soc_min) / 100.0
        total_max = z_capacity + ctx.additional_battery_capacity_kwh

        target_total = _pv_aware_day_target_kwh(ctx, total_max)
        if target_total is None:
            return None  # Feature deaktiviert oder Sensor unavailable

        charge_needed = max(0.0, target_total - total_avail)
        z_charge = min(max(0.0, z_capacity - z_usable), charge_needed)

        z_target_soc = min(
            ctx.soc_max,
            ctx.soc + z_charge / ctx.battery_capacity_kwh * 100.0,
        )
        return round(z_target_soc, 1)

    # -------------------------------------------------
    # Adaptive planning
    # -------------------------------------------------

    def _evaluate_adaptive_planning(self, ctx: DecisionContext) -> Optional[DecisionResult]:
        if (
            ctx.ai_mode not in ("automatic", "winter", "summer")
            or not ctx.price_points
            or ctx.price_now is None
            or ctx.battery_capacity_kwh <= 0
            or ctx.max_charge_w <= 0
        ):
            return None

        # PV-aware effective_soc_max: ersetzt ctx.soc_max wenn Feature aktiv
        effective_soc_max = ctx.soc_max
        pv_target = self._calc_pv_aware_zendure_target_soc(ctx)
        if pv_target is not None:
            effective_soc_max = pv_target

        # Guard: Bereits am Ziel? (0.1% Toleranz gegen Float-Rundung)
        if ctx.soc >= effective_soc_max - 0.1:
            return None

        prices = [p.price for p in ctx.price_points]
        if not prices:
            return None

        # ------------------------------------------------
        # Optional absolute cheap price filter
        # ------------------------------------------------
        if ctx.very_cheap_price is not None and ctx.price_now > ctx.very_cheap_price:
            return None

        # ------------------------------------------------
        # Valley factor check
        # ------------------------------------------------
        valley_threshold = self._compute_valley_threshold(prices, ctx.valley_factor)

        if ctx.price_now > valley_threshold:
            return None

        # ------------------------------------------------
        # Peak detection
        # ------------------------------------------------
        peak_threshold = self._compute_peak_threshold(prices, ctx.peak_factor)

        peak_slots = [p for p in ctx.price_points if p.price >= peak_threshold]
        future_peaks = [p for p in peak_slots if p.start > ctx.now]

        if not future_peaks:
            return None

        # ------------------------------------------------
        # Expected peak price
        # ------------------------------------------------
        expected_peak_price = max(p.price for p in future_peaks)

        # Planung zielt nur auf das obere Preisniveau (v4.4.12): Bei Stufentarifen
        # (z.B. 10,4 / 22,4 / 32,6 / 39,9 ct) liegt der normale Tagespreis bereits
        # über peak_threshold und würde sonst den "nächsten Peak" auf 07:00 ziehen
        # → latest_start sofort erreicht → Netzladen zum Mischpreis.
        future_peaks = [
            p for p in future_peaks
            if p.price >= expected_peak_price * PLANNING_PEAK_TIER_RATIO
        ]

        # ------------------------------------------------
        # Profitability check
        # ------------------------------------------------
        min_profit_factor = 1 + (ctx.profit_margin_pct / 100)
        required_peak_price = ctx.price_now * min_profit_factor

        if expected_peak_price < required_peak_price:
            return None

        # ------------------------------------------------
        # Detect peak blocks (multi-peak protection)
        # ------------------------------------------------
        # Zusammenhängende Slots (start == Ende des vorigen) bilden EINEN Peak-Block.
        # Vorher zählte jeder Stunden-Slot als eigener Peak → Faktor 1.4 griff immer.
        block_starts = _peak_block_starts(future_peaks)
        next_peak = block_starts[0]
        second_peak = block_starts[1] if len(block_starts) >= 2 else None

        soc_gap_pct = max(0.0, effective_soc_max - ctx.soc)
        required_kwh = ctx.battery_capacity_kwh * (soc_gap_pct / 100.0)

        # ------------------------------------------------
        # Multi-peak protection
        # ------------------------------------------------
        if second_peak is not None:
            hours_between_peaks = (second_peak - next_peak).total_seconds() / 3600.0

            # Wenn Peaks sehr dicht sind -> mehr Energie reservieren
            if hours_between_peaks < 6:
                required_kwh *= 1.4

        charge_power_kw = ctx.max_charge_w / 1000.0
        if charge_power_kw <= 0:
            return None

        hours_needed = required_kwh / charge_power_kw
        hours_needed = max(hours_needed * 1.10, 0.25)

        latest_start = next_peak - timedelta(hours=hours_needed)

        # ------------------------------------------------
        # Smart cheapest charging window
        # ------------------------------------------------
        future_prices = [
            p for p in ctx.price_points
            if ctx.now <= p.start <= next_peak
        ]

        if future_prices:
            # Slot-Dauer pro Punkt aus end-start ableiten (1h bei SmartFlow-Reihe,
            # 15min bei Tibber) statt fixer Annahme. Günstigste Slots aufsummieren
            # bis required_kwh gedeckt ist.
            sorted_slots = sorted(future_prices, key=lambda p: p.price)
            accumulated_kwh = 0.0
            cheapest_slots: List[PricePoint] = []
            for slot in sorted_slots:
                slot_hours = max(0.0, (slot.end - slot.start).total_seconds() / 3600.0)
                cheapest_slots.append(slot)
                accumulated_kwh += charge_power_kw * slot_hours
                if accumulated_kwh >= required_kwh:
                    break

            if not cheapest_slots:
                return None

            cheapest_prices = [p.price for p in cheapest_slots]

            if ctx.price_now > max(cheapest_prices):
                return None

        # ------------------------------------------------
        # Latest start trigger
        # ------------------------------------------------
        if ctx.now >= latest_start:
            return DecisionResult(
                action="charge",
                ac_mode="input",
                charge_w=ctx.max_charge_w,
                discharge_w=0.0,
                reason="planning_latest_start",
                target_soc=effective_soc_max,
            )

        return None

    # -------------------------------------------------
    # MAIN EVALUATION
    # -------------------------------------------------

    def evaluate(self, ctx: DecisionContext) -> DecisionResult:
        try:
            if not self._night_controller.is_active(ctx):
                self._night_controller.last_assessment = None
                self._night_controller._z_charging_active = False
                self._planning_result = self._evaluate_adaptive_planning(ctx)
            else:
                result = self._night_controller.evaluate(self, ctx)
                if result is not None:
                    _LOGGER.debug(
                        "NightWindowController [%s] → %s (%s)",
                        result.layer or "?", result.action, result.reason,
                    )
                    return result
                # is_active() filtert manual pass-through — sollte nicht eintreten
                _LOGGER.debug("NightWindowController → pass (manual override)")
                self._planning_result = self._evaluate_adaptive_planning(ctx)

            for rule in self._rules:
                result = rule.evaluate(self, ctx)
                if result is not None:
                    _LOGGER.debug(
                        "Rule %s → %s (%s)",
                        rule.__class__.__name__, result.action, result.reason,
                    )
                    return result
                _LOGGER.debug("Rule %s → pass", rule.__class__.__name__)

            _LOGGER.debug("All rules passed → idle")
            return DecisionResult(
                action="idle",
                ac_mode="input",
                charge_w=0.0,
                discharge_w=0.0,
                reason="idle",
            )
        finally:
            self._planning_result = None
