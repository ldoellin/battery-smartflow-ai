# Refactoring Plan — Battery SmartFlow AI

## 2026-06-11 — Priorisierte Maßnahmen aus Code Review (REVIEW_REPORT.md)

Referenzen (S/I/G/H-Nummern) verweisen auf die Findings in REVIEW_REPORT.md.
Aufwand: S = <30 min, M = 0,5–2 h, L = >2 h. Nach jedem P1-Block: HA-Neustart + Verifikation
(Python-Änderungen erfordern vollständigen Neustart, kein Integration-Reload).

### P1 — Stabilitätskritisch (zuerst)

> ✅ **Alle P1-Punkte umgesetzt am 2026-06-11** (v4.4.0-custom, siehe CHANGELOG.md).
> Zusätzlich aus der Abschluss-Review: Log-Deduplizierung für alle neuen Fehlerpfade
> (`_err_flags`/`_warn_once`) und Sofort-Save bei BYD-Flag-Transitionen (BUG-010-Schutz
> trotz delayed save). **HA-Neustart erforderlich** (Python-Änderungen).

| Datei | Änderung | Warum | Aufwand |
|---|---|---|---|
| `coordinator.py:699` | `dt_util.replace(dt, tzinfo=tz)` → `dt.replace(tzinfo=tz)` (S1) | Latenter AttributeError → alle Entities unavailable, sobald ein Preis-Slot naive Timestamps liefert | S |
| `coordinator.py:1445` | Store-Save entkoppeln: `async_delay_save` (60 s) oder Save nur bei Änderung; Save zusätzlich in `async_shutdown` (I1) | ~8 640 Flash-Writes/Tag auf HAOS — Verschleiß + I/O-Last | M |
| `byd_manager.py:216` | try/except um `input_number.set_value`-Call, analog `_set_mode` (S4) | Ein fehlgeschlagener BYD-Call darf nicht die ganze Integration unavailable machen | S |
| `coordinator.py:458–496` | Setpoint-Setter absichern: `last_set_*`-Cache erst nach erfolgreichem Service-Call setzen, Fehler loggen (S3) | Staler Setpoint-Cache = Gerät läuft mit altem Kommando weiter (z. B. Entladung stoppt nicht) | M |
| `coordinator.py:1399–1450` | try/except aufteilen: Preis-Parsing, BYD-Update und Profit-Tracking einzeln absichern, degradiert weiterlaufen (`engine_health` nutzen); `_LOGGER.exception` ergänzen (S2) | Teilfehler → Komplettausfall aller ~30 Entities; aktuell kaum diagnostizierbar | L |
| `select.py:115` | Moduswechsel sofort persistieren (debounced `_save`-Trigger) (S6) | Neustart ≤10 s nach Umschalten auf `manual` verliert den Modus — Batterie fährt ungewollt Automatik | S |
| `coordinator.py:585` | `float(...)` → `_to_float(..., 0.0)` in `_get_battery_capacity` (S9) | Setup-Crash bei korruptem Config-Entry | S |
| `config_flow.py` | Single-Instance-Schutz: unique_id aus `ac_mode_entity` + `_abort_if_unique_id_configured` (S7) | Zwei Einträge steuern sonst dasselbe Gerät gegeneinander | M |

### P2 — Qualitätsverbesserungen (danach)

| Datei | Änderung | Warum | Aufwand |
|---|---|---|---|
| `coordinator.py:602` | Preis-Parsing cachen (Key: `last_updated` der Preis-Entität) (I2) | 360 unnötige Voll-Parses pro Stunde | M |
| `coordinator.py:1180` | Profit-Tracking: nur AC-Ladung (`power_state == "charging"`) zum Netzpreis buchen, PV-Ladung separat (S10) | `avg_charge_price` verzerrt → Nacht-Break-Even-Entscheidungen systematisch falsch | M |
| `coordinator.py:1151, 1409` | `night_charge_required` vor `engine.evaluate()` aus frischem Assessment bauen (NWC.assess() vorab aufrufen) (S5) | Stale-Werte-Zyklus + kommentargesicherte Reihenfolge-Kopplung beseitigen | M |
| `coordinator.py:393` | `config_entry=entry` an `DataUpdateCoordinator.__init__` (G3/H1) | Deprecation seit HA 2024.8, künftig Breaking | S |
| `manifest.json` | `integration_type`, `loggers`, `after_dependencies: ["sun"]` ergänzen (G2) | Schema-Konformität; Sun-Race beim Start | S |
| `sensor.py`, `number.py`, `select.py`, `switch.py` | `entity_category` (CONFIG/DIAGNOSTIC) setzen; numerischen Sensoren `state_class` geben (G7/H3/H7) | Aufgeräumte UI, Langzeitstatistik für house_load/profit | M |
| `config_flow.py:83–206` | Optional-Key-Bereinigung in eine Helper-Funktion + `OPTIONAL_KEYS`-Liste zusammenziehen (I3) | ~80 Zeilen Duplikat, Drift-Gefahr zwischen user- und reconfigure-Flow | M |
| `config_flow.py:641` | `CONF_INSTALLED_PV_WP` ins Options-Schema aufnehmen oder toten Codepfad entfernen (G6) | Feld ist aktuell über Optionen nicht editierbar, Code suggeriert das Gegenteil | S |
| `coordinator.py:328–331, 956` | Hysterese-Schwellen + `GRID_EPSILON` nach `const.py` extrahieren (S8, Schritt 1) | Magic Numbers zentralisieren, Vorstufe zur Konfigurierbarkeit | S |
| `tests/` | Tests aus v4.3.1 ins Deployment/Repo holen; Tests für `_parse_price_points` und `_track_profit` ergänzen (G1) | Kein Regressionsschutz am Live-Stand der kritischsten Logik | L |
| `strings.json`, `translations/fr.json` | strings.json aus en.json regenerieren; fr.json nachziehen oder entfernen (G4/G5) | 288 bzw. 116 fehlende Keys | M |
| `__init__.py:26` | `coordinator._load()` → öffentliche `async_load()` (S11/H9) | Kapselung im Setup-Pfad | S |

### P3 — Nice-to-have (zuletzt)

| Datei | Änderung | Warum | Aufwand |
|---|---|---|---|
| `coordinator.py` | Control-Schritt (`_apply_setpoints`, `_byd.update`) aus `_async_update_data` herauslösen (Arch 1) | Saubere Trennung Fetch vs. Control; Aktor-Fehler entkoppeln Sensor-Verfügbarkeit | L |
| `coordinator.py`, `number.py`, `switch.py` | Settings auf eine Quelle konsolidieren (`entry.options` als Wahrheit, `runtime_settings` nur Cache oder entfernen) (Arch 2) | Doppelte Wahrheit = stille Inkonsistenz bei künftigen Schreibstellen | L |
| `coordinator.py` | `_persist` aufteilen: restart-kritischer State vs. flüchtiger Cache (Arch 4) | Weniger I/O, geringeres Korruptionsrisiko | M |
| `number.py`, `select.py`, `switch.py` | Auf `CoordinatorEntity` umstellen, `available`-Verhalten vereinheitlichen (Arch 6) | Konsistentes Entity-Lifecycle-Pattern | M |
| `config_flow.py:643` | Options-Schema aus `PROFILE_OVERRIDE_FIELDS` generieren (I4) | Metadaten-Duplikat beseitigen | M |
| `config_flow.py:260–503` | `_base_schema`-if/else-Duplikate via Helper abbauen (I5) | ~120 Zeilen weniger | M |
| `decision_engine.py`, `sensor.py` | Typannotationen vervollständigen (G8); `_to_float` → `to_float` (G14) | Tooling-Unterstützung, Konventionen | M |
| `sensor.py:353, 388` / `coordinator.py:1386` | ENUM-Fallback → None + Log (G10); Private-Zugriffe durch Accessor ersetzen (G9) | Bugs sichtbar machen, Kapselung | S |
| `const.py:168` | `UPDATE_INTERVAL` als Option konfigurierbar (G11) | Flexibilität für schwächere Hardware | M |
| `CODE_MAP.md`, `claude.md`, `ENTITY_REGISTRY.md` | Doku auf v4.3.2 aktualisieren oder Stale-Hinweis (G12) | Doc-Stack widerspricht Code, wird aber als Erstquelle empfohlen | M |
| `coordinator.py:1239`, `sensor.py:326`, `services.yaml` | Redundante Zeile, redundante `available`-Property, leeres services.yaml entfernen (I6/I7/G13) | Toter Code | S |

**Nicht anfassen ohne Migration:** unique_id-Muster vereinheitlichen (Arch 5) — würde ohne
Entity-Registry-Migration alle Historien/Anpassungen der Entities verlieren.
