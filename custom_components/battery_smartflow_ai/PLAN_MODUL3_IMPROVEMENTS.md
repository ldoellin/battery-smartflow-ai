# Plan: Weitere Verbesserungen — EnWG 14a Modul 3 / SmartFlow-Preisreihe

Stand: 2026-06-17. Voraussetzung: die in dieser Session umgesetzten Änderungen
(Parser-Einheiten-Normalisierung, sensor-abgeleitete Schwellen, 1h-Slot-Granularität).

## Bereits umgesetzt (Referenz)
- **Parser**: ct/kWh-Erkennung per Median-Magnitude → vereinheitlicht auf €/kWh
  (`coordinator._parse_price_points`).
- **Schwellen aus Sensor**: `very_cheap / expensive / very_expensive` als
  Perzentile (P25/P75/P95) der Tagespreis-Reihe (`_derive_price_thresholds`).
- **Granularität**: günstigste Slots duration-basiert aufsummiert statt fixe 15min
  (`decision_engine._evaluate_adaptive_planning`).

---

## P1 — Hohe Wirkung

> Status 2026-06-17: **P1.1 + P1.2 umgesetzt & verifiziert.** P1.3 auf
> Owner-Entscheidung **zurückgestellt** (fixer 2026-Tarif → Tief liegt ohnehin
> 00–05, aktueller Nutzen gering).

### 1. `price_now` aus der Preisreihe statt Zweit-Sensor  ✅ ERLEDIGT
Aktuell: `price_now` = `sensor.octopus_a_..._electricity_price` (€/kWh),
`price_export` = `sensor.octopus_smartflow_price_series` (ct/kWh). Zwei Quellen →
Risiko leichter Abweichungen genau an Tarif-Grenzen (z. B. very_cheap-Gate greift,
weil die Sensoren um 0,5 ct differieren).
**Vorschlag:** `price_now` aus dem aktuell laufenden Slot der Preisreihe ableiten
(der Slot mit `start <= now < end`). Eine Quelle, konsistente Einheit, kein
zweiter Sensor nötig. Fallback auf den Zweit-Sensor beibehalten.

### 2. Volle 24h-Forecast statt nur Rest-Slots für die Schwellen-Ableitung  ✅ ERLEDIGT
`_derive_price_thresholds` rechnet aktuell über `price_points`, die durch
`if t_end <= now: continue` nur noch die **verbleibenden** Slots enthalten. Abends
schrumpft die Stichprobe → Perzentile verzerren (z. B. nur noch Peak-Slots übrig →
very_cheap rutscht nach oben, Laden wird blockiert).
**Vorschlag:** Schwellen aus dem **kompletten** Tages-Array (inkl. Vergangenheit)
ableiten, nur die Slot-**Auswahl** zukunftsbasiert lassen. Da die Stufen für 2026
fix sind, ist der ganze Tag die stabilste Basis.

### 3. Hardcodiertes GO-Fenster 00–05 an Modul-3-Fenster koppeln  ✅ TEILWEISE ERLEDIGT (v4.4.2-custom)

> Umgesetzt: NightWindowController lädt im 0–5-Fenster jetzt zusätzlich bis zum
> PV-bewussten Tagesziel (`_pv_aware_day_target_kwh`, s. CHANGELOG v4.4.2-custom),
> statt nur bis bridge_kwh/evening_need. Das Fenster selbst bleibt weiterhin fix
> 00–05 Uhr (Uhrzeit-basiert) — die ursprüngliche Idee unten ("günstigstes Fenster
> aus der Preisreihe bestimmen") ist damit NICHT umgesetzt, nur der Zielwert wurde
> erweitert.
`NightWindowController` ownt fix 00–05 Uhr. Modul 3 / die Preisreihe können das
günstigste Fenster verschieben. Heute liegt das 10,4-ct-Tief tatsächlich 00–05,
das muss aber nicht jeden Tag so sein.
**Vorschlag:** „Günstigstes Fenster" aus der Preisreihe bestimmen (N billigste
zusammenhängende Stunden) und den Night-Controller daran ausrichten, statt an der
Uhrzeit. Uhrzeit nur noch als Fallback ohne Preisdaten.

---

## P2 — Transparenz & Korrektheit

### 4. Abgeleitete Schwellen als Sensor-Attribute exponieren
Die neuen `very_cheap/expensive/very_expensive`-Werte sind aktuell unsichtbar.
**Vorschlag:** als Attribute am Status-Sensor (oder eigenem Diagnose-Sensor)
ausgeben, damit im Dashboard nachvollziehbar ist, warum geladen/entladen wird.

### 5. Break-Even mit echten Modul-3-Netzentgelten
`discharge_is_profitable` nutzt `avg_charge_price / round_trip_efficiency`. Mit
Modul 3 ist der Einkaufspreis pro Slot exakt bekannt.
**Vorschlag:** Lade-Einkaufspreis pro Slot mitschreiben und den Break-Even gegen
den realen geladenen Preis statt gegen einen Durchschnitt rechnen.

### 6. Verbrauchs-Zeitfenster an Tarif-Fenster ausrichten
`pv_self_consumption` etc. nutzen fixe Blöcke (00–05 / 05–08 / 08–18 / 18–24).
Falls die Modul-3-Fenster davon abweichen, driften Mengen-Kalkulation und
Preis-Logik auseinander.
**Vorschlag:** ein gemeinsames Fenster-Schema (aus den Tarifstufen abgeleitet) für
Verbrauch und Preis verwenden.

---

## P3 — Robustheit / Tech-Debt

### 7. Tests
- Parser: ct-Reihe → €/kWh; Tibber-€-Reihe bleibt unverändert; gemischte Quellen.
- `_derive_price_thresholds`: Perzentil-Korrektheit, < 2 Slots → None, Reihenfolge
  very_cheap < expensive < very_expensive.
- Granularität: 1h- und 15min-Slots decken `required_kwh` korrekt.

### 8. Perzentil-Grenzen konfigurierbar
P25/P75/P95 sind sinnvoll, aber fix. Optional als Number-Entities exponieren, damit
ohne Code-Änderung nachjustierbar.

### 9. Magnitude-Heuristik härten
`median > 3.0 €/kWh → ct` ist robust für DE-Preise, aber implizit. Optional einen
expliziten „Einheit"-Hinweis pro Konfigurations-Sensor zulassen (€/ct) und die
Heuristik nur als Fallback nutzen.

---

## Offener manueller Schritt (nicht Code)
`price_export_entity` der Integration auf `sensor.octopus_smartflow_price_series`
umstellen (Integration → Konfigurieren). Erst dann liefert die Reihe die
Forecast-Daten. `price_now_entity` vorerst auf dem €/kWh-Sensor belassen (siehe P1.1).
Anschließend **vollständiger HA-Neustart** (Python-Code-Änderung).
