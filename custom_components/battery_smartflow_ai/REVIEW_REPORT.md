# BatterySmartFlow AI — Code Review Report

**Datum:** 2026-06-11 · **Stand:** v4.3.2-custom · **Reviewer:** Claude Code (Design- & Code-Review, read-only)

> Hinweis: Der Review-Auftrag nannte `battery_smart_flow` v4.0.1 — tatsächlich installiert ist
> `battery_smartflow_ai` v4.3.2-custom. Review wurde auf den realen Bestand durchgeführt.

## Summary

Die Integration ist für einen Custom Fork überdurchschnittlich gut strukturiert: klare Schichtung
(Coordinator → DecisionEngine/NightWindowController → PowerController), dokumentierte
Architektur-Entscheidungen, durchdachte Hysterese- und Guard-Logik. Die größten Risiken liegen
nicht in der Fachlogik, sondern im Infrastruktur-Verhalten: ein Store-Write bei **jedem
10-Sekunden-Zyklus** (Flash-Verschleiß auf HAOS), ein latenter Crash durch das nicht existente
`dt_util.replace()`, fehlende Fehlerbehandlung um Service-Calls und ein monolithischer
try/except, der bei jedem Teilfehler alle ~30 Entities unavailable schaltet. Dazu kommen
Qualitätslücken: stark veraltete `strings.json`/`fr.json`, im Deployment fehlende Tests,
duplizierter Config-Flow-Code und veraltete Doku-Dateien. Gesamtbewertung: **solide Logik,
mittlere Stabilitätsrisiken, klar priorisierbare Fixes** — kein Grund für einen Rewrite.

## File Inventory

| Datei | Rolle | Zeilen | Risiko |
|---|---|---|---|
| `coordinator.py` | DataUpdateCoordinator, Sensor-Lesen, Setpoints, Persistenz, Profit-Tracking | 1452 | **HIGH** |
| `decision_engine.py` | Rule-Chain + NightWindowController (00–05h), Planungslogik | 1010 | MEDIUM |
| `config_flow.py` | Config-/Reconfigure-/Options-Flow | 784 | MEDIUM |
| `byd_manager.py` | BYD-Nachtlade-Zustandsmaschine, PV-Yield-Fallback | 380 | MEDIUM |
| `number.py` | 16 Settings-Entities, schreiben in `runtime_settings` + `entry.options` | 361 | MEDIUM |
| `sensor.py` | ~30 Status-/Transparenz-Sensoren | 427 | LOW |
| `const.py` | Konstanten, Defaults, Enums | 267 | LOW |
| `device_profiles.py` | 4 Geräteprofile + Override-Metadaten | 217 | LOW |
| `power_controller.py` | P-Regler für Lade-/Entladeleistung (statisch, pure) | 123 | LOW |
| `select.py` | ai_mode / manual_action / season_override | 126 | LOW |
| `switch.py` | PV-Forecast- und Wallbox-Block-Schalter | 126 | LOW |
| `__init__.py` | Setup, Unload, Migration v1→v2 | 58 | LOW |
| `utils.py` | `_to_float` Helper | 21 | LOW |
| `manifest.json` | Manifest (fehlende Felder) | 11 | MEDIUM |
| `strings.json` | Basis-Übersetzung — **stark veraltet** (73 von 350 Keys) | 62 | MEDIUM |
| `translations/de,en,fr.json` | de/en synchron (350 Keys), **fr fehlen 116 Keys** | — | LOW |
| `services.yaml` | Platzhalter, leer | 1 | LOW |
| `*.md` (7 Dateien) | Doku — teils veraltet (CODE_MAP: v3.6.1, claude.md: v3.2.1) | — | LOW |

## Findings by Category

### Inefficiencies

| # | Ort | Beschreibung | Impact | Fix |
|---|---|---|---|---|
| I1 | `coordinator.py:1445` | `await self._save()` bei **jedem** erfolgreichen 10s-Zyklus → ~8 640 JSON-Writes/Tag auf `.storage` | Flash-Verschleiß (HAOS auf SD/eMMC), unnötige I/O-Last | `Store.async_delay_save()` (z. B. 60 s) oder nur bei tatsächlicher Änderung des `_persist`-Inhalts speichern; zusätzlich Save in `async_shutdown` |
| I2 | `coordinator.py:602–789` | `_parse_price_points()` parst bei jedem 10s-Zyklus die komplette Preisliste (bis ~96+ Slots, viele `parse_datetime`-Aufrufe), obwohl sich der Quell-Sensor nur alle 15–60 min ändert | CPU-Last ×360/h ohne Nutzen | Ergebnis cachen, Key = `state.last_updated` der Preis-Entität; nur bei Änderung neu parsen |
| I3 | `config_flow.py:83–121` vs. `175–206` | Zwei nahezu identische Blöcke mit je ~12 `if not get(): pop()`-Wiederholungen (user-Flow vs. reconfigure-Flow) | Wartungsfehler vorprogrammiert (ein Block wird vergessen) | Liste `OPTIONAL_KEYS` + eine Helper-Funktion `_clean_optional(data)` |
| I4 | `config_flow.py:643–731` | Options-Schema dupliziert min/max/step/unit, die bereits in `device_profiles.PROFILE_OVERRIDE_FIELDS` stehen | Doppelte Pflege, Drift-Gefahr | Schema generisch aus `PROFILE_OVERRIDE_FIELDS` generieren |
| I5 | `config_flow.py:260–503` | `_base_schema`: 8× identisches if/else-Muster für Optional-Felder mit/ohne Default | ~120 Zeilen vermeidbarer Code | `vol.Optional(key, **({"default": v} if v else {}))`-Helper oder `add_suggested_values_to_schema` |
| I6 | `coordinator.py:1239` | `last_set_output_w` wird nach `_set_output_limit()` (das bereits int speichert) nochmal mit float überschrieben | Redundanz; unterläuft die Dedup-Semantik des Setters | Zeile entfernen, Setter ist alleiniger Owner des Caches |
| I7 | `sensor.py:326–328` | `available`-Property repliziert exakt das Default-Verhalten von `CoordinatorEntity` | Toter Code | Entfernen |
| I8 | `number.py:325–329` + `292–305` | `runtime_settings` wird doppelt initialisiert (defensiv im `__init__` und nochmal in `async_setup_entry`) | Verwirrende doppelte Wahrheit | Initialisierung an einer Stelle (Coordinator-Konstruktor) |

### Instabilities

| # | Ort | Beschreibung | Impact | Fix |
|---|---|---|---|---|
| S1 | `coordinator.py:699` | `dt_util.replace(dt, tzinfo=tz)` — **`homeassistant.util.dt` hat keine Funktion `replace`** | AttributeError sobald ein Preis-Slot einen naiven (tz-losen) Zeitstempel liefert → `UpdateFailed` → alle Entities unavailable. Latent, da Tibber/Octopus tz-aware liefern — aber genau der Fallback-Pfad, der naive Timestamps abfangen soll, crasht | `dt.replace(tzinfo=tz)` (datetime-Methode statt Modul-Funktion). Vor Fix verifizieren: `python3 -c "from homeassistant.util import dt; dt.replace"` |
| S2 | `coordinator.py:1399–1450` | Ein einziger try/except um den gesamten Update-Zyklus; jeder Teilfehler (z. B. ein kaputter Preis-Slot, BYD-Call) → `UpdateFailed` → **alle** ~30 Entities unavailable | Komplettausfall statt Degradation; `str(err)` verliert Fehlerkontext | Nicht-kritische Teile (Preis-Parsing, BYD-Update, Profit-Tracking) einzeln absichern und degradiert weiterlaufen (`engine_health` existiert dafür bereits); `_LOGGER.exception` vor dem Re-Raise |
| S3 | `coordinator.py:458–496` | `_set_ac_mode/_set_input_limit/_set_output_limit`: `last_set_*` wird **vor** dem Service-Call gesetzt, Call läuft `blocking=False` ohne Fehlerbehandlung. Schlägt der Call fehl (Zendure offline, Entität unavailable), glaubt der Cache, der Wert sei gesetzt — Setpoint wird bis zur nächsten Wertänderung nicht erneut gesendet | Gerät läuft mit stalem Setpoint weiter (z. B. Entladung läuft, obwohl Stopp gesendet werden sollte) | try/except + Cache nur bei Erfolg setzen; optional periodischer Re-Sync (Ist-Zustand der Ziel-Entität vergleichen, gibt es ansatzweise nur in `_set_ac_mode`) |
| S4 | `byd_manager.py:216–222` | `input_number.set_value`-Call ohne try/except (im Gegensatz zu `_set_mode`, das abgesichert ist) | Exception propagiert bis `_async_update_data` → ganze Integration unavailable für den Zyklus | try/except analog `_set_mode` |
| S5 | `coordinator.py:1151–1154` + `1409–1413` | `night_charge_required` wird aus dem `last_assessment` des **Vorzyklus** gebaut, die Engine konsumiert den stalen Wert, erst danach wird ctx korrigiert (wirkt nur noch für `_byd.update`). Reihenfolge-Abhängigkeit ist nur per Kommentar dokumentiert | Im Fensterwechsel (Mitternacht, 05:00) ein Zyklus mit inkonsistenter Guard-Entscheidung; schwer debugbar | Assessment vor `engine.evaluate()` berechnen (NWC `assess()` ist seiteneffektfrei und kann vorab laufen) oder Flag komplett in den NWC verlagern |
| S6 | `select.py:115–120` | Moduswechsel (ai_mode/manual_action/season_override) landet nur in `runtime_mode` (RAM); persistiert erst beim nächsten erfolgreichen Coordinator-Save | HA-Crash/Neustart ≤10 s nach Umschalten verliert den Modus — bei `manual` sicherheitsrelevant (Batterie macht wieder Automatik) | In `async_select_option` ein sofortiges `coordinator._save()` (debounced) anstoßen |
| S7 | `config_flow.py:54–133` | Kein `async_set_unique_id` / Single-Instance-Check: Integration kann mehrfach mit denselben Zendure-Steuerentitäten angelegt werden | Zwei Coordinators senden konkurrierende Setpoints an dasselbe Gerät (Flattern) | unique_id z. B. aus `ac_mode_entity` ableiten + `_abort_if_unique_id_configured`, oder `single_config_entry: true` im Manifest falls Single-Device-Annahme gilt |
| S8 | `coordinator.py:328–331, 956, 977` | Hardcoded Magic Numbers: Hysterese-Schwellen (80 W, 500 W, 7000 W), Delays (15/25/300 s), `GRID_EPSILON=120` | 7 kW-Schnelllade-Annahme passt nicht für 22-kW-Wallboxen oder 3,6-kW-Lader; nicht anpassbar ohne Code-Edit | Nach `const.py` extrahieren, langfristig als Options/Number-Entities |
| S9 | `coordinator.py:585` | `float(entry.data.get(CONF_PACK_CAPACITY_KWH, 0))` ungeschützt (im Gegensatz zu `_get_setting`) | ValueError bei korruptem Entry → Setup-Crash | `_to_float(..., 0.0)` verwenden |
| S10 | `coordinator.py:1180–1224` | `_track_profit`: **jede** SoC-Erhöhung wird zum aktuellen Netzpreis als Einkauf gewertet — auch reine PV-Ladung | `avg_charge_price` zu hoch → `night_break_even_price` falsch → Entlade-Entscheidungen der Nacht-Profitabilitätsprüfung systematisch verzerrt | Nur bei `power_state == "charging"` (AC-Ladung) zum Netzpreis buchen; PV-Ladung mit 0 € oder Einspeisevergütung |
| S11 | `__init__.py:26` | `await coordinator._load()` — Aufruf einer privaten Methode aus fremdem Modul | Bricht bei Refactoring; verschleiert Lifecycle | In `async_load()` umbenennen oder in `async_config_entry_first_refresh`-Pfad integrieren |

### Gaps

| # | Ort | Beschreibung | Impact | Fix |
|---|---|---|---|---|
| G1 | Projekt-Root | **Keine Tests im Deployment.** CHANGELOG v4.3.1 referenziert `tests/test_night_controller.py` (21 Tests) — Verzeichnis existiert hier nicht | Regressionsschutz für die kritischste Logik (Nacht-Energiebilanz) fehlt am Live-Stand; unklar wo die Tests leben | Tests ins Repo/Deployment aufnehmen oder CHANGELOG-Referenz mit Fundort versehen; Tests für `_parse_price_points` und `_track_profit` ergänzen |
| G2 | `manifest.json` | Fehlend: `integration_type` (→ `"hub"` oder `"service"`), `loggers`, optional `single_config_entry`. `sun.sun` wird in `byd_manager.py:71` genutzt, ohne `dependencies`/`after_dependencies: ["sun"]` | Schemawarnung in neueren HA-Versionen; Sun-Race beim Start (PV-Yield-Flanke kann verloren gehen) | Felder ergänzen |
| G3 | `coordinator.py:393–398` | `DataUpdateCoordinator.__init__` ohne `config_entry=entry` | Deprecation-Warnung ab HA 2024.8, künftig Fehler | Parameter ergänzen |
| G4 | `strings.json` | 73 Keys vs. 350 in `en.json` — 288 Keys fehlen | Entwickler-Referenz/Fallback veraltet; neue Entities ohne Basis-Strings | Aus `en.json` regenerieren |
| G5 | `translations/fr.json` | 116 Keys fehlen gegenüber en/de | Französische UI zeigt rohe Keys für alle v3.2+-Entities | Nachziehen oder Datei entfernen |
| G6 | `config_flow.py:641–784` | `suggested_values` enthält `CONF_INSTALLED_PV_WP`, aber das Options-Schema hat **kein** Feld dafür — `user_input.get(CONF_INSTALLED_PV_WP, …)` greift immer auf den Fallback | installierte PV-Leistung ist über den Options-Flow faktisch nicht editierbar (nur via Reconfigure); toter Codepfad | Feld ins Schema aufnehmen oder Code entfernen |
| G7 | `number.py`, `select.py`, `switch.py`, `sensor.py` | Keine `entity_category`: Settings-Entities gehören zu `EntityCategory.CONFIG`, Transparenz-Sensoren (night_assessment_*, engine_health, …) zu `DIAGNOSTIC` | Alle ~50 Entities erscheinen als primäre Steuerelemente; Auto-Dashboards unbrauchbar voll | `entity_category` in den EntityDescriptions setzen |
| G8 | `decision_engine.py:140 ff.` | Rule-`evaluate()`-Methoden ohne Typannotationen (Signatur `(self, engine, ctx)`); `coordinator.py:602` `_parse_price_points(self, now)` ohne Typ; `sensor.py:317` Konstruktor untypisiert | IDE/mypy blind auf den Kernpfaden | Typen ergänzen (`Optional[DecisionResult]`, `datetime`) |
| G9 | `sensor.py:388` / `coordinator.py:1386` | Zugriff auf Private: `coordinator._persist` aus Sensor, `_night_controller._round_trip_efficiency` aus Coordinator | Kapselungsbruch, Refactoring-Falle | Properties/Accessor-Methoden anbieten |
| G10 | `sensor.py:353–358` | ENUM-Fallback liefert stillschweigend `options[0]` bei unbekanntem Wert | Bugs werden als „init"/erster Enum-Wert maskiert statt sichtbar | `None` zurückgeben + Debug-Log |
| G11 | `const.py:168` | `UPDATE_INTERVAL = 10` hardcoded | Keine Anpassung für schwächere Hardware/weniger I/O möglich | Als Options-Eintrag mit Default 10 s |
| G12 | `CODE_MAP.md`, `claude.md`, `ENTITY_REGISTRY.md` | Doku-Stände v3.6.1 bzw. v3.2.1 vs. Code v4.3.2 (NightWindowController, season_override, evening_consumption fehlen) | Doc-Stack widerspricht dem Code — gefährlich, da `claude.md` explizit „Docs vor Code lesen" anweist | Doku aktualisieren oder Stale-Warnung einfügen |
| G13 | `services.yaml` | Leerer Platzhalter | Kosmetisch | Entfernen oder Service implementieren |
| G14 | `utils.py:9` | Geteilter Helper heißt `_to_float` (privat markiert), wird aber von 3 Modulen importiert | Naming-Konvention verletzt | In `to_float` umbenennen |

## Architectural Issues

1. **Coordinator als God-Object (Steuerung im Update-Pfad).** `_async_update_data` liest nicht nur
   Daten, sondern **steuert Geräte** (Zendure-Setpoints, BYD-Modus) und persistiert State. Das
   DataUpdateCoordinator-Pattern ist für Fetch gedacht; Steuerung im Update-Pfad bedeutet: ein
   Lesefehler verhindert auch das Senden von Stopp-Kommandos, und `UpdateFailed` (S2) koppelt
   Sensor-Verfügbarkeit an Aktor-Fehler. Empfehlung: Control-Schritt (`_apply_setpoints`,
   `_byd.update`) aus dem Fetch herauslösen und nach erfolgreichem Update als separater, einzeln
   abgesicherter Schritt ausführen.
2. **Doppelte Settings-Wahrheit.** Werte leben parallel in `coordinator.runtime_settings` (RAM)
   und `entry.options` (Storage); Konsumenten lesen uneinheitlich — `_get_setting()` liest
   `entry.options`, PV-Forecast/Consumption-Werte lesen `runtime_settings`
   (coordinator.py:986/1001–1003 vs. 498–503). Beide werden zwar von number.py/switch.py synchron
   beschrieben, aber jede neue Schreibstelle muss daran denken. Eine Quelle wählen (z. B.
   `entry.options` mit Property-Accessor) und die zweite zum reinen Cache degradieren.
3. **Reihenfolge-Kopplung über Zyklusgrenzen.** `night_charge_required` (S5),
   `prev_charge_w`-Sonderbehandlung (coordinator.py:1426–1437) und `_z_charging_active`
   (decision_engine.py:535) bilden implizite Zustandsmaschinen über mehrere Module hinweg, deren
   Korrektheit nur durch Kommentare („muss vor _byd.update liegen") gesichert ist. Ein expliziter
   Zyklus-Ablaufplan (Methode `_run_cycle` mit nummerierten Phasen) würde das robust machen.
4. **Persistenz-Design.** `_persist` mischt Setpoint-Cache (flüchtig, nach Restart invalide),
   Analytics (profit), Zustandsflags (BYD) und Debug in einem Dict, das komplett alle 10 s
   geschrieben wird (I1). Trennung in „restart-kritisch" (selten schreiben, sofort bei Änderung)
   vs. „Cache" (gar nicht persistieren) würde I/O und Korruptionsrisiko senken.
5. **Inkonsistente unique_id-Muster.** Sensor: `f"{DOMAIN}_{entry_id}_{key}"`, number/select/
   switch: `f"{entry_id}_{key}"`. Funktioniert, ist aber bei Migrationen fehleranfällig. (Nicht
   ändern ohne Registry-Migration — sonst verlieren Entities ihre Historie!)
6. **Gemischte Patterns bei Entities.** Sensor nutzt `CoordinatorEntity`, number/select/switch
   registrieren Listener manuell; select/sensor haben `available`-Gating, number/switch nicht.
   Einheitlich `CoordinatorEntity` ableiten.

## HA Best Practice Violations

| # | Punkt | Detail |
|---|---|---|
| H1 | `config_entry` nicht an `DataUpdateCoordinator` übergeben | coordinator.py:393 — Deprecation seit HA 2024.8 (= G3) |
| H2 | Kein `integration_type` im Manifest | Pflichtfeld-Empfehlung für neue/aktualisierte Integrationen (= G2) |
| H3 | Keine `entity_category` | Settings/Diagnostik landen alle als primäre Entities (= G7) |
| H4 | Kein Single-Instance-Schutz | Weder `async_set_unique_id` noch `single_config_entry` (= S7) |
| H5 | Steuerlogik in `_async_update_data` | Coordinator-Pattern-Verletzung (= Arch 1) |
| H6 | `hass.data[DOMAIN][entry_id]` statt `entry.runtime_data` | Modernes Pattern (HA 2024.6+) reduziert Boilerplate und Typprobleme — niedrige Priorität |
| H7 | Sensoren ohne `state_class` | Numerische Sensoren (house_load, profit_eur, …) ohne `SensorStateClass.MEASUREMENT`/`TOTAL` → keine Langzeitstatistik (LTS) möglich |
| H8 | `iot_class: local_polling` | Korrekt gewählt ✓ — kein Befund |
| H9 | Private Methode im Setup-Pfad | `__init__.py:26` ruft `coordinator._load()` (= S11) |

## Quick Wins

1. **S1:** `dt_util.replace(dt, tzinfo=tz)` → `dt.replace(tzinfo=tz)` — Einzeiler, beseitigt latenten Totalausfall.
2. **I1:** `_save()` durch `self._store.async_delay_save(lambda: self._persist, 60)` ersetzen — größter I/O-Gewinn der ganzen Review.
3. **S4:** try/except um den `input_number.set_value`-Call in `byd_manager.py:216`.
4. **G3/H1:** `config_entry=entry` an `super().__init__()` übergeben.
5. **S9:** `float(...)` → `_to_float(..., 0.0)` in `_get_battery_capacity`.
6. **G2:** Manifest um `integration_type`, `loggers`, `after_dependencies: ["sun"]` ergänzen.
7. **I2:** Preis-Parsing-Cache mit `last_updated`-Key (~15 Zeilen).
8. **G7/H3:** `entity_category` in die EntityDescriptions eintragen (rein deklarativ).
9. **S2 (Teil):** `_LOGGER.exception(...)` vor `raise UpdateFailed` — sofort bessere Diagnose.
10. **I6:** Redundante Zeile `coordinator.py:1239` entfernen.

---
*Alle Zeilenangaben beziehen sich auf den Stand vom 2026-06-11. Keine Quelldateien wurden verändert.*
