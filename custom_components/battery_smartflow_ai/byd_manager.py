from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    BYD_NIGHT_MAX_CHARGE_W,
    BYD_NIGHT_MIN_SOC,
    DEFAULT_PV_DAILY_YIELD_FALLBACK_KWH,
    DEFAULT_PV_FORECAST_ENABLED,
    SETTING_PV_FORECAST_ENABLED,
)
from .decision_engine import DecisionContext, NightEnergyAssessment
from .utils import _to_float

if TYPE_CHECKING:
    from .coordinator import SelectedEntities

_LOGGER = logging.getLogger(__name__)



class BydNightChargeManager:
    """Steuert BYD-Nachtladung und PV-Forecast-Fallback.

    Eigenständige Zustandsmaschine für:
    - Nachtladen im GO-Fenster (00:00–05:00 Lokalzeit)
    - PV-Tagesertrag Rolling-History als Solcast-Fallback

    Wird vom Coordinator instanziiert und bei jedem Zyklus via update() aufgerufen.
    _persist wird als Referenz übergeben — Coordinator bleibt alleiniger Owner
    von Load/Save.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entities: SelectedEntities,
        persist: dict[str, Any],
        runtime_settings: dict[str, Any],
        charge_mode: str,
        stop_mode: str,
        pause_mode: str,
    ) -> None:
        self.hass = hass
        self.entities = entities
        self._persist = persist            # Referenz auf coordinator._persist
        self._runtime_settings = runtime_settings  # Referenz auf coordinator.runtime_settings
        self._charge_mode = charge_mode
        self._stop_mode = stop_mode
        self._pause_mode = pause_mode

        # State-Flags (werden vom Coordinator via _load/_save persistiert)
        self.night_active: bool = False
        self.discharge_paused: bool = False
        # Log-Dedup: Fehler beim Leistungs-Setzen nur einmal loggen bis zum nächsten Erfolg
        self._power_set_failed: bool = False

    # --------------------------------------------------
    # PV-Forecast Fallback
    # --------------------------------------------------

    def update_pv_yield_history(self) -> None:
        """Speichert PV-Tagesertrag bei Sonnenuntergang (sun.sun → below_horizon).

        Erkennt die Flanke above_horizon → below_horizon und speichert den aktuellen
        Tagesertrag in einer Rolling-History der letzten 3 Tage.
        """
        if not self.entities.pv_daily_yield:
            return

        sun_state = self._state("sun.sun")
        last_sun_state = self._persist.get("pv_yield_last_sun_state")

        # Flanke: above_horizon → below_horizon
        if last_sun_state == "above_horizon" and sun_state == "below_horizon":
            raw = self._state(self.entities.pv_daily_yield)
            val = _to_float(raw, None)
            if val is not None and val > 0:
                history: list = list(self._persist.get("pv_yield_history", []))
                history.append(float(val))
                self._persist["pv_yield_history"] = history[-3:]
                _LOGGER.info(
                    "SmartFlow PV-Yield: Tagesertrag %.1f kWh gespeichert (History: %s)",
                    val,
                    self._persist["pv_yield_history"],
                )

        if sun_state in ("above_horizon", "below_horizon"):
            self._persist["pv_yield_last_sun_state"] = sun_state

    def get_pv_forecast_kwh(self) -> float:
        """Gibt PV-Forecast-Wert zurück.

        Priorität:
        1. Solcast-Sensor (wenn verfügbar)
        2. Rolling-Average der letzten 1–3 Tageserträge
        3. Hardcoded Default (25 kWh)

        Gibt -1.0 zurück wenn Feature deaktiviert.
        """
        pv_forecast_enabled = bool(
            self._runtime_settings.get(SETTING_PV_FORECAST_ENABLED, DEFAULT_PV_FORECAST_ENABLED)
        )

        if not pv_forecast_enabled:
            return -1.0

        # Primär: Solcast-Sensor
        if self.entities.pv_forecast:
            raw = self._state(self.entities.pv_forecast)
            val = _to_float(raw, None)
            if val is not None:
                return float(val)

        # Fallback: Rolling-Average der letzten Tage
        history: list = self._persist.get("pv_yield_history", [])
        if history:
            avg = sum(history) / len(history)
            _LOGGER.debug(
                "SmartFlow PV-Forecast Fallback: %.1f kWh (avg von %d Tag(en))",
                avg,
                len(history),
            )
            return avg

        # Hard-Default
        _LOGGER.debug(
            "SmartFlow PV-Forecast Fallback: %.1f kWh (default, keine History)",
            DEFAULT_PV_DAILY_YIELD_FALLBACK_KWH,
        )
        return DEFAULT_PV_DAILY_YIELD_FALLBACK_KWH

    # --------------------------------------------------
    # Nachtlade-Zustandsmaschine
    # --------------------------------------------------

    async def async_reset(self) -> None:
        """Erzwingt Sicherheitsstopp unabhängig vom Nachtfenster (z.B. bei Switch-off).

        Gleiches Verhalten wie der Fenster-Sicherheitsstopp in update(), aber
        von außen (Coordinator) auslösbar statt an das GO-Fenster gebunden.
        """
        self._persist.pop("night_soc_snapshot", None)
        if self.night_active:
            _LOGGER.info("SmartFlow Nachtladen: PV-Nachtladung deaktiviert – BYD → %s", self._stop_mode)
            await self._set_mode(self._stop_mode)
            self.night_active = False
        if self.discharge_paused:
            _LOGGER.info("SmartFlow Nachtladen: PV-Nachtladung deaktiviert – Entladepause aufheben → %s", self._stop_mode)
            await self._set_mode(self._stop_mode)
            self.discharge_paused = False
        if self._persist.get("byd_morning_hold"):
            # Ohne Feature läuft update() nicht mehr; die Pause würde sonst stehen bleiben
            _LOGGER.info("SmartFlow Morgen-Brücke: PV-Nachtladung deaktiviert – BYD → %s", self._stop_mode)
            await self._set_mode(self._stop_mode)
            self._persist["byd_morning_hold"] = False
            self._persist["byd_morning_hold_done"] = dt_util.now().date().isoformat()

    async def update(
        self,
        ctx: DecisionContext,
        now: datetime,
        assessment: NightEnergyAssessment | None = None,
    ) -> None:
        """Steuert BYD-Ladung während des GO-Günstigfensters (00:00–05:00 Lokalzeit).

        Wird bei jedem Coordinator-Zyklus (10s) aufgerufen wenn Feature aktiv.
        Schreibt nur bei Zustandswechsel (Modus-Änderung) auf HA-Entitäten.
        """
        # Außerhalb des Nacht-Fensters: Sicherheitsstopp falls noch aktiv + Pause aufheben
        if not (0 <= now.hour < 5):
            self._finalize_night(ctx, now)
            self._persist.pop("night_soc_snapshot", None)
            # Morgen-Brücke (4.4.22): Ist der Strom jetzt (05–07 Uhr, 22,4 ct) billiger
            # als in den kommenden Stunden, BYD-Entladung pausieren statt freigeben.
            # Sonst deckt der BYD die Morgenlast und fehlt ab 07 Uhr (32,6/39,9 ct).
            if await self._update_morning_hold(ctx, now):
                self.night_active = False
                self.discharge_paused = False
                return
            if self.night_active:
                _LOGGER.info("SmartFlow Nachtladen: Fenster 05:00 überschritten – BYD → %s", self._stop_mode)
                await self._set_mode(self._stop_mode)
                self.night_active = False
            if self.discharge_paused:
                _LOGGER.info("SmartFlow Nachtladen: 05:00 – Entladepause aufheben → %s", self._stop_mode)
                await self._set_mode(self._stop_mode)
                self.discharge_paused = False
            return

        # Nur in Betriebsmodi, in denen auch NightChargeRule aktiv ist.
        if ctx.ai_mode not in ("automatic", "winter", "summer", "manual"):
            if self.night_active:
                _LOGGER.info(
                    "SmartFlow Nachtladen: Modus wechselte zu %s während GO-Fenster – BYD → %s",
                    ctx.ai_mode, self._stop_mode,
                )
                await self._set_mode(self._stop_mode)
                self.night_active = False
            if self.discharge_paused:
                _LOGGER.info(
                    "SmartFlow Nachtladen: Modus wechselte zu %s – Entladepause aufheben → %s",
                    ctx.ai_mode, self._stop_mode,
                )
                await self._set_mode(self._stop_mode)
                self.discharge_paused = False
            return

        # Ohne konfigurierte BYD-Steuerentität: keine Aktion
        if not self.entities.additional_battery_mode:
            return

        (byd_target_soc, z_target_soc, byd_charge, bridge_covered, day_target_covered,
         current_byd_soc, byd_actual_kwh, zendure_actual_kwh, z_charge) = self._calc_targets(ctx, assessment)

        current_mode = self._state(self.entities.additional_battery_mode)

        night_status, mode_to_set = self._decide_byd_mode(
            byd_charge=byd_charge,
            bridge_covered=bridge_covered,
            day_target_covered=day_target_covered,
            current_mode=current_mode,
            byd_target_soc=byd_target_soc,
            current_byd_soc=current_byd_soc,
            z_charge=z_charge,
            byd_soc_valid=ctx.additional_battery_soc >= 0,
        )
        if mode_to_set is not None:
            await self._set_mode(mode_to_set)

        if night_status == "discharge_paused":
            self._persist.setdefault("night_summary", {"charged": False, "paused": False})["paused"] = True

        # Geplante Ziele für die Rückschau merken (nur wenn tatsächlich geladen wird —
        # sonst ist "Ziel" = aktueller SoC und sagt nichts aus).
        _snap = self._persist.get("night_soc_snapshot")
        if _snap is not None:
            if night_status == "charging":
                _snap["byd_target_max"] = round(max(_snap.get("byd_target_max") or 0.0, byd_target_soc), 1)
            if z_charge >= 0.2:
                _snap["z_target_max"] = round(max(_snap.get("z_target_max") or 0.0, z_target_soc), 1)

        byd_power_w: int | None = None
        if night_status == "charging":
            remaining_h = max(0.25, 5.0 - now.hour - now.minute / 60.0)
            byd_power_w = int(min(BYD_NIGHT_MAX_CHARGE_W,
                                  max(500, round(byd_charge / remaining_h * 10) * 100)))

            if current_mode != self._charge_mode:
                _LOGGER.info(
                    "SmartFlow Nachtladen: BYD %.1fkWh laden → Ziel %.0f%%, %dW (%s bleibt)",
                    byd_charge, byd_target_soc, byd_power_w, f"{remaining_h:.1f}h",
                )
                await self._set_mode(self._charge_mode)

            if self.entities.additional_battery_power:
                _last_pw = self._persist.get("last_set_byd_power_w")
                _last_ts = self._persist.get("last_set_byd_power_ts")
                _elapsed = (now.timestamp() - _last_ts) if _last_ts is not None else float("inf")
                if byd_power_w != _last_pw and _elapsed >= 300:
                    try:
                        await self.hass.services.async_call(
                            "input_number",
                            "set_value",
                            {"entity_id": self.entities.additional_battery_power, "value": byd_power_w},
                        )
                        self._persist["last_set_byd_power_w"] = byd_power_w
                        self._persist["last_set_byd_power_ts"] = now.timestamp()
                        self._power_set_failed = False
                    except Exception as err:  # noqa: BLE001
                        if not self._power_set_failed:
                            self._power_set_failed = True
                            _LOGGER.error(
                                "SmartFlow BYD: Leistung %d W konnte nicht gesetzt werden: %s",
                                byd_power_w, err,
                            )
            self.night_active = True

        self._persist_night_plan(
            now=now,
            night_status=night_status,
            ctx=ctx,
            byd_target_soc=byd_target_soc,
            z_target_soc=z_target_soc,
            byd_actual_kwh=byd_actual_kwh,
            zendure_actual_kwh=zendure_actual_kwh,
            byd_power_w=byd_power_w,
        )

    # --------------------------------------------------
    # Nacht-Rückschau (Dashboard: Entscheidungen der letzten Nacht bis mittags lesbar)
    # --------------------------------------------------

    def log_night_event(self, now: datetime, zendure_reason: str | None) -> None:
        """Protokolliert Entscheidungswechsel im GO-Fenster (nur bei Änderung).

        Ein Eintrag je Wechsel von Zendure-Reason oder BYD-Status — so bleibt das
        Protokoll klein und das Sensor-Attribut ändert sich nur bei echten Wechseln
        (Recorder-schonend).
        """
        if "night_soc_snapshot" not in self._persist:
            return
        _np = self._persist.get("night_plan", {})
        byd_status = _np.get("status")
        log: list = self._persist.setdefault("night_log", [])
        if log and log[-1].get("z") == zendure_reason and log[-1].get("b") == byd_status:
            return
        entry: dict[str, Any] = {"t": now.strftime("%H:%M"), "z": zendure_reason, "b": byd_status}
        if byd_status == "charging" and _np.get("byd_ziel_soc") is not None:
            entry["bt"] = round(float(_np["byd_ziel_soc"]))
        if zendure_reason in ("night_charge_go_window", "night_charge_calibration") \
                and _np.get("zendure_ziel_soc") is not None:
            entry["zt"] = round(float(_np["zendure_ziel_soc"]))
        log.append(entry)
        if len(log) > 30:
            del log[1:len(log) - 29]  # ersten Eintrag (00:00) behalten

    def _finalize_night(self, ctx: DecisionContext, now: datetime) -> None:
        """Friert beim ersten Zyklus nach 05:00 die Bilanz der Nacht ein (night_last)."""
        snap = self._persist.get("night_soc_snapshot")
        if not snap:
            return
        summary = self._persist.get("night_summary", {})
        log = list(self._persist.pop("night_log", []))
        log.append({"t": now.strftime("%H:%M"), "z": "window_end", "b": None})
        byd_cap = ctx.additional_battery_capacity_kwh
        self._persist["night_last"] = {
            "date": now.date().isoformat(),
            "z_start_soc": round(snap.get("zendure", 0.0)),
            "z_end_soc": round(ctx.soc),
            "z_kwh": round(snap.get("z_charged_pct", 0.0) / 100.0 * ctx.battery_capacity_kwh, 2),
            "z_target_max": snap.get("z_target_max"),
            "byd_start_soc": round(snap.get("byd", 0.0)),
            "byd_end_soc": round(ctx.additional_battery_soc) if ctx.additional_battery_soc >= 0 else None,
            "byd_kwh": round(snap.get("byd_charged_pct", 0.0) / 100.0 * byd_cap, 2) if byd_cap > 0 else 0.0,
            "byd_target_max": snap.get("byd_target_max"),
            "charged": bool(summary.get("charged")),
            "paused": bool(summary.get("paused")),
            "pv_kwh": self._persist.get("night_plan", {}).get("pv_kwh"),
            "log": log,
        }
        _LOGGER.info("SmartFlow Nachtladen: Nacht-Bilanz gespeichert (%s)", self._persist["night_last"])

    def _calc_targets(
        self,
        ctx: DecisionContext,
        assessment: NightEnergyAssessment | None,
    ) -> tuple[float, float, float, bool, bool, float, float, float, float]:
        """Berechnet Lade-Ziele aus Assessment und SoC-Snapshot.

        Returns (byd_target_soc, z_target_soc, byd_charge, bridge_covered,
                 day_target_covered, current_byd_soc, byd_actual_kwh,
                 zendure_actual_kwh, z_charge).
        """
        charge_needed      = assessment.charge_needed_kwh   if assessment else 0.0
        z_charge           = assessment.z_charge_kwh        if assessment else 0.0
        bridge_covered     = assessment.bridge_covered      if assessment else True
        day_target_covered = assessment.day_target_covered  if assessment else True
        byd_charge     = max(0.0, charge_needed - z_charge)

        current_byd_soc = ctx.additional_battery_soc if ctx.additional_battery_soc >= 0 else 0.0

        # Mindestreserve: BYD bis 05:00 auf mind. BYD_NIGHT_MIN_SOC laden, damit sie
        # morgens Lastspitzen über der Zendure-Maximalleistung mit abfangen kann.
        # Nur bei gültigem SoC (unavailable → -1 würde sonst als 0 % gelten).
        if ctx.additional_battery_soc >= 0 and ctx.additional_battery_capacity_kwh > 0:
            reserve_kwh = max(0.0, (BYD_NIGHT_MIN_SOC - current_byd_soc) / 100.0
                              * ctx.additional_battery_capacity_kwh)
            byd_charge = max(byd_charge, reserve_kwh)

        if "night_soc_snapshot" not in self._persist:
            self._persist["night_soc_snapshot"] = {"byd": current_byd_soc, "zendure": ctx.soc}
            self._persist["night_summary"] = {"charged": False, "paused": False}
        _snap = self._persist["night_soc_snapshot"]
        # Geladene Energie = Summe aller SoC-Anstiege seit Nachtbeginn. Eine reine
        # Netto-Differenz (SoC jetzt − SoC 00:00) würde Laden + anschließende
        # Entladung gegeneinander aufrechnen (z.B. 45→67→47 % ⇒ nur 2 % "geladen").
        _snap.setdefault("z_last", _snap["zendure"])
        _snap.setdefault("byd_last", _snap["byd"] if ctx.additional_battery_soc >= 0 else None)
        _snap.setdefault("z_charged_pct", 0.0)
        _snap.setdefault("byd_charged_pct", 0.0)
        _snap["z_charged_pct"] += max(0.0, ctx.soc - _snap["z_last"])
        _snap["z_last"] = ctx.soc
        # BYD-SoC ist zeitweise unavailable (→ -1) — dann nicht fortschreiben,
        # sonst zählt der Sprung 0 → x % beim Wiederkommen als Ladung.
        if ctx.additional_battery_soc >= 0:
            if _snap["byd_last"] is not None:
                _snap["byd_charged_pct"] += max(0.0, current_byd_soc - _snap["byd_last"])
            _snap["byd_last"] = current_byd_soc
        byd_actual_kwh = (
            _snap["byd_charged_pct"] / 100.0 * ctx.additional_battery_capacity_kwh
            if ctx.additional_battery_capacity_kwh > 0 else 0.0
        )
        zendure_actual_kwh = _snap["z_charged_pct"] / 100.0 * ctx.battery_capacity_kwh

        # Ampel-Zusammenfassung: Laden überschreibt Pause (siehe night_summary["paused"]
        # in _decide_byd_mode und coordinator.py für Zendure-Pause-Reasons).
        # Schwelle 0.2 kWh analog zu z_charge/byd_charge im Rest der Datei — die
        # Zendure-SoC-Quantisierung (1%-Schritte, ≈0.058 kWh) würde bei einer
        # niedrigeren Schwelle sonst reines Messrauschen als "geladen" werten.
        if byd_actual_kwh >= 0.2 or zendure_actual_kwh >= 0.2:
            self._persist.setdefault("night_summary", {"charged": False, "paused": False})["charged"] = True

        byd_target_soc = current_byd_soc
        if ctx.additional_battery_capacity_kwh > 0:
            byd_target_soc = min(
                100.0,
                current_byd_soc + byd_charge / ctx.additional_battery_capacity_kwh * 100.0,
            )

        z_target_soc = ctx.soc
        if ctx.battery_capacity_kwh > 0:
            z_target_soc = min(ctx.soc_max, ctx.soc + z_charge / ctx.battery_capacity_kwh * 100.0)

        return (byd_target_soc, z_target_soc, byd_charge, bridge_covered,
                day_target_covered, current_byd_soc, byd_actual_kwh, zendure_actual_kwh, z_charge)

    def _decide_byd_mode(
        self,
        byd_charge: float,
        bridge_covered: bool,
        day_target_covered: bool,
        current_mode: str,
        byd_target_soc: float,
        current_byd_soc: float,
        z_charge: float,
        byd_soc_valid: bool = True,
    ) -> tuple[str, str | None]:
        """Bestimmt (night_status, mode_to_set).

        mode_to_set ist None wenn kein Moduswechsel nötig.
        Aktualisiert self.night_active und self.discharge_paused.
        """
        # Reserve offen: auch kleine Restmengen (< 0.5 kWh) laden.
        reserve_open = byd_soc_valid and current_byd_soc < BYD_NIGHT_MIN_SOC and byd_charge > 0.0
        if current_byd_soc >= byd_target_soc - 0.5 or (byd_charge < 0.5 and not reserve_open):
            was_night_active = self.night_active
            self.night_active = False

            # BYD-Ziel erreicht (oder kein BYD-Bedarf), aber Entladung muss noch
            # gesperrt bleiben → BYD auf Pause. Auch wenn sie gerade noch auf
            # "Laden" steht: früher blieb sie dann bis zum 05:00-Sicherheitsstopp
            # im Lademodus und lud weit übers Ziel (Analyse 2026-11-01).
            if z_charge >= 0.2:
                self.discharge_paused = True
                if current_mode != self._pause_mode:
                    _LOGGER.info(
                        "SmartFlow Nachtladen: Zendure lädt noch (%.2f kWh) → BYD pausieren", z_charge,
                    )
                    return "discharge_paused", self._pause_mode
                return "discharge_paused", None

            if not bridge_covered or not day_target_covered:
                self.discharge_paused = True
                if current_mode != self._pause_mode:
                    _LOGGER.info(
                        "SmartFlow Nachtladen: %s (Assessment) → %s",
                        "Brücke nicht gesichert" if not bridge_covered else "Tagesziel (Peak ab 15 Uhr) nicht gesichert",
                        self._pause_mode,
                    )
                    return "discharge_paused", self._pause_mode
                return "discharge_paused", None

            # BYD steht an der Mindestreserve → bis 05:00 auf Pause halten. Sonst
            # entlädt der SMA-WR sie in "Automatik" für die Grundlast und es gibt
            # ein Laden/Entladen-Pendeln um die Reservegrenze.
            if byd_soc_valid and current_byd_soc <= BYD_NIGHT_MIN_SOC + 1.0:
                self.discharge_paused = True
                if current_mode != self._pause_mode:
                    _LOGGER.info(
                        "SmartFlow Nachtladen: BYD an Mindestreserve (%.0f%%) → %s bis 05:00",
                        current_byd_soc, self._pause_mode,
                    )
                    return "discharge_paused", self._pause_mode
                return "discharge_paused", None

            if current_mode in (self._charge_mode, self._pause_mode):
                if was_night_active or self.discharge_paused:
                    _LOGGER.info(
                        "SmartFlow Nachtladen: BYD Ziel %.0f%% erreicht (aktuell %.0f%%) → %s",
                        byd_target_soc, current_byd_soc, self._stop_mode,
                    )
                    self.discharge_paused = False
                    return "goal_reached" if byd_charge >= 0.5 else "no_need", self._stop_mode
            return "goal_reached" if byd_charge >= 0.5 else "no_need", None

        return "charging", None

    def _persist_night_plan(
        self,
        now: datetime,
        night_status: str,
        ctx: DecisionContext,
        byd_target_soc: float,
        z_target_soc: float,
        byd_actual_kwh: float,
        zendure_actual_kwh: float,
        byd_power_w: int | None,
    ) -> None:
        """Schreibt night_plan in _persist."""
        self._persist["night_plan"] = {
            "status": night_status,
            "pv_kwh": round(ctx.pv_forecast_kwh, 2),
            "byd_ziel_soc": round(byd_target_soc, 1),
            "byd_laden_kwh": round(byd_actual_kwh, 2),
            "byd_leistung_w": (
                byd_power_w if byd_power_w is not None
                else self._persist.get("night_plan", {}).get("byd_leistung_w")
            ),
            "zendure_ziel_soc": round(z_target_soc, 1),
            "zendure_laden_kwh": round(zendure_actual_kwh, 2),
            "timestamp": now.strftime("%H:%M %d.%m.%Y"),
        }

    # --------------------------------------------------
    # Morgen-Brücke 05–07 Uhr (4.4.22)
    # --------------------------------------------------

    MORNING_HOLD_START_H = 5
    MORNING_HOLD_END_H = 7          # harte Freigabe spätestens 07:00
    MORNING_PRICE_MARGIN = 0.02     # €/kWh: später muss spürbar teurer sein
    MORNING_HORIZON_H = 12          # Preisvergleich bis max. 12 h voraus
    MORNING_EXPORT_RELEASE_W = 200  # PV-Überschuss → freigeben (Pause sperrt auch Laden)

    def _morning_hold_wanted(self, ctx: DecisionContext, now: datetime) -> tuple[bool, str]:
        """Prüft, ob der BYD morgens zum günstigeren Preis pausieren soll."""
        if not (self.MORNING_HOLD_START_H <= now.hour < self.MORNING_HOLD_END_H):
            return False, "window"
        if ctx.ai_mode not in ("automatic", "winter", "summer", "manual"):
            return False, "mode"
        if ctx.price_now is None or not ctx.price_points:
            return False, "no_prices"
        horizon_end = now.timestamp() + self.MORNING_HORIZON_H * 3600
        later_max = max(
            (p.price for p in ctx.price_points
             if p.start > now and p.start.timestamp() < horizon_end),
            default=None,
        )
        if later_max is None or later_max < ctx.price_now + self.MORNING_PRICE_MARGIN:
            return False, "not_cheaper"
        if ctx.grid_export_w > self.MORNING_EXPORT_RELEASE_W:
            return False, "pv_export"
        return True, "hold"

    async def _update_morning_hold(self, ctx: DecisionContext, now: datetime) -> bool:
        """Hält/beendet die Morgen-Pause. True = Pause aktiv (Aufrufer gibt nicht frei)."""
        if not self.entities.additional_battery_mode:
            return False
        today = now.date().isoformat()
        active = bool(self._persist.get("byd_morning_hold", False))
        current_mode = self._state(self.entities.additional_battery_mode)

        if active and current_mode not in (None, "unknown", "unavailable", self._pause_mode):
            # Jemand anderes (Wallbox-Automation, Nutzer) hat umgestellt → nicht zurückholen
            _LOGGER.info("SmartFlow Morgen-Brücke: BYD extern auf %s gestellt – Pause beendet", current_mode)
            self._persist["byd_morning_hold"] = False
            self._persist["byd_morning_hold_done"] = today
            return False

        wanted, why = self._morning_hold_wanted(ctx, now)
        if self._persist.get("byd_morning_hold_done") == today and not active:
            wanted = False  # einmal freigegeben → heute nicht erneut pausieren

        if wanted:
            if not active:
                # Nur aus Nacht-/Automatikzuständen übernehmen, keine manuelle Wahl überschreiben
                if current_mode not in (self._stop_mode, self._pause_mode, self._charge_mode):
                    self._persist["byd_morning_hold_done"] = today
                    return False
                _LOGGER.info(
                    "SmartFlow Morgen-Brücke: Strom jetzt %.3f € günstiger als später – BYD → %s bis %02d:00",
                    ctx.price_now, self._pause_mode, self.MORNING_HOLD_END_H,
                )
                if current_mode != self._pause_mode:
                    await self._set_mode(self._pause_mode)
                self._persist["byd_morning_hold"] = True
            return True

        if active:
            _LOGGER.info("SmartFlow Morgen-Brücke: Ende (%s) – BYD → %s", why, self._stop_mode)
            await self._set_mode(self._stop_mode)
            self._persist["byd_morning_hold"] = False
            self._persist["byd_morning_hold_done"] = today
        return False

    async def _set_mode(self, mode: str) -> None:
        """Schreibt BYD-Steuermodus auf input_select (nur wenn Entität konfiguriert)."""
        if not self.entities.additional_battery_mode:
            return
        _LOGGER.debug("SmartFlow BYD: setze Modus → %s (Entität: %s)", mode, self.entities.additional_battery_mode)
        try:
            await self.hass.services.async_call(
                "input_select",
                "select_option",
                {
                    "entity_id": self.entities.additional_battery_mode,
                    "option": mode,
                },
                blocking=False,
            )
            _LOGGER.debug("SmartFlow BYD: Modus %s erfolgreich gesetzt", mode)
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("SmartFlow BYD: Modus %s konnte nicht gesetzt werden: %s", mode, err)

    # --------------------------------------------------
    # Helper
    # --------------------------------------------------

    def _state(self, entity_id: str | None) -> Any:
        """Liest HA-Sensor-State (None wenn nicht konfiguriert oder unavailable)."""
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        return st.state if st else None
