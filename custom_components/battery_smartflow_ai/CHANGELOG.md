# Changelog — Battery SmartFlow AI

## v4.4.28-custom (2026-12-07)

- **BYD-Ladung bei laufender Entladung senkt den Output, statt ihn abzuschalten.** Fällt die
  Hauslast plötzlich, sieht der BYD (Automatik, Null-Einspeiseregelung) die Einspeisung und
  lädt mit dem Zendure-Strom. Ab 300 W (oder bei jeder kleinen Ladung bis 300 s danach) griff
  die Sperre gegen den Energiekreis und setzte beide SF2400 auf 0 W (07.12., 18:15 und 18:17:
  je ~2,5 kW Bezugsspitze). Läuft jetzt eine geregelte Entladung (`REGULATED_DISCHARGE_REASONS`)
  und steht der BYD auf Automatik, zählt seine Ladung in voller Höhe wie Einspeisung, und
  `delta_discharge` senkt den Output um diesen Betrag. Gesperrt wird nur noch, wenn der BYD
  trotzdem länger als `BYD_SOFT_MAX_TICKS` Takte weiterlädt. Im Modus „Laden“ (Nachtladung)
  und ohne laufende Entladung gilt die alte Regel. Logik in `decision_engine.byd_charge_block`.

## v4.4.27-custom (2026-12-07)

- **Laufende Entladung fällt bei kurzer Einspeisung nicht mehr auf 0 W.** `SelfConsumptionRule`
  setzte bei jeder Einspeisung über 100 W aus, die Engine fiel auf `idle` und beide SF2400
  gingen auf 0 W. Danach lagen ~1,5 kW Netzbezug an, bis der Regler aus 0 W wieder
  hochgefahren war (~50 s). Am 07.12. ab 17:30 löste eine im 3-s-Takt schaltende Last
  (~500 W) das jede Minute aus. Jetzt bleibt die Regel aktiv, solange die vorige Entscheidung
  eine Eigenverbrauchs-Entladung war. `delta_discharge` senkt den Output dann über
  `EXPORT_GUARD_W`, statt ihn abzuschalten.

## v4.4.26-custom (2026-12-05)

- **PV-Ladung bricht bei kurzem Netzbezug nicht mehr ab.** `SelfConsumptionRule` steht vor
  `PvRule` und schaltete bei jedem Bezug über ~120 W während der PV-Ladung auf Entladen.
  Die Ladung stoppte, der Überschuss ging ins Netz, und PvRule fing im nächsten Zyklus wieder
  bei 0 W an. Am 05.12. (12:00–13:30, PV 3,8 kW) passierte das alle 2–3 Minuten:
  Einspeisespitzen bis 2,8 kW, im 15-Minuten-Mittel 550–800 W bei nur 1–1,9 kW Ladung.
  Jetzt setzt die Regel aus, solange die vorige Entscheidung `pv_surplus_charge` war und der
  Bezug kleiner als die Ladeleistung ist. Dann nimmt PvRule die Ladeleistung zurück.

## v4.4.25-custom (2026-12-04)

- **BYD-Nachtladung höchstens 3000 W** (`BYD_NIGHT_MAX_CHARGE_W`, vorher 3600 W): SBS hängt
  mit der WP auf L1, SLS 50 A je Phase; Reserve für Warmwasser (~3,8 kW).
- **Ultrareview-Korrekturen:**
  - Notladung: Offline-Geräte (`connection_status` 0) zählen weder für `min_device_soc` noch
    für die Auswahl der zu ladenden Geräte. Ein stehender niedriger SoC konnte sonst eine
    Notladung auslösen, die bei keinem Gerät ankam und alle anderen Regeln sperrte.
  - BYD-Morgen-Halt endet auch, wenn die PV-Nachtladung abgeschaltet wird (`async_reset`).
  - Nach Neustart werden die Sollwert-Merker aller Geräte gelöscht, nicht nur von Gerät 1.
  - Sicherer Stopp: eigene 5-s-Frist je Gerät.
  - Suche nach connection_status/next_calibration/pack_num wiederholt sich, bis alle gefunden.
  - Übersetzungen `device_2_incomplete` und `grid_fast_entity` (en) ergänzt.

## v4.4.24-custom (2026-11-30)

- **Einspeisung ab 40 W statt 120 W sichtbar.** Die Totzone der Netzwerte war in beide
  Richtungen 120 W; Einspeisung darunter galt als 0, die Regelung blieb stehen (30.11.,
  15:16–15:18: bis 98 W Einspeisung bei unveränderten Sollwerten 776/785 W), und der
  Export-Guard (80 W) griff nie. Jetzt `GRID_EPSILON_EXPORT_W = 40`, Bezug weiter 120 W.
- Folge: Regeln, die bei Ladebedarf (`delta_charge > 0`) aussetzen (PeakRule), tun das jetzt
  schon ab etwa 41 W Einspeisung statt ab 120 W.

## v4.4.23-custom (2026-11-30)

### Phase 6: zwei SolarFlow 2400 AC

- **Gerät 2 optional im Reconfigure** (Schritt Netz): SoC, AC-Modus, Input-/Output-Limit,
  Batterieleistung, optional SoC-Limit und zenSDK-Host. Aktiv nur mit allen Pflichtfeldern;
  ohne Gerät 2 Verhalten wie 4.4.22. Wird Gerät 2 entfernt, geht sein Output auf 0.
- **Eine virtuelle Batterie:** SoC kapazitätsgewichtet (Kapazität je Gerät aus `pack_num`),
  Batterieleistung als Summe; `total_available_kwh` enthält damit beide Geräte.
- **Aufteiler `device_split.py`:** Entladen nach nutzbarer Energie über `soc_min`, Laden nach
  freiem Platz bis `soc_max`; je Gerät höchstens 2400 W, Rest ans andere. Unter 600 W nur ein
  Gerät (zurück auf zwei ab 700 W), Mindestanteil 100 W. Beide Geräte im selben AC-Modus;
  sinkende Sollwerte werden zuerst geschrieben.
- **Mitlaufende Obergrenze:** max. Laden/Entladen gelten je Gerät; die Summe zählt nur Geräte,
  die gerade Leistung annehmen (nicht offline, kein SoC-Limit, keine Entlade-Sperre).
- **Schutz je Gerät:** SoC-Limit, Entlade-Hysterese (Gerät 2: Schlüssel `dev2_*`),
  Gesundheit, Anti-Windup (Anteil ≤ gemessene Abgabe + 550 W). Notladung nach dem niedrigsten
  Geräte-SoC, Ladung nur an Geräte unter der Freigabeschwelle.
- **Kalibrierung je Gerät:** höchstens ein Gerät pro Nacht (früherer Termin), Prüfung auf
  100 % am SoC dieses Geräts; Ladung ganz an dieses Gerät.
- **Wächter smartMode je Gerät**, Merker `last_set_*` je Gerät (Gerät 1 alte Schlüssel).
- **Diagnose:** `details.devices` (SoC, Kapazität, SoC-Limit, Gesundheit, Sollwerte,
  smartMode, Kalibriertermin), `split_single_device`, `calibration_device`; Sensor
  „zenSDK smartMode“ mit Attribut `device_2`.

## v4.4.22-custom (2026-11-29)

### Morgen-Brücke 05–07 Uhr für den BYD

- **BYD pausiert morgens, solange Strom jetzt günstiger ist als später.** Bisher ging der BYD
  um 05:00 auf `Automatik` und deckte bis 07:00 die Hauslast zu 22,4 ct (26.–29.11.: jeden
  Morgen 35–50 % SoC ≈ 4–5 kWh). Diese Energie fehlte ab 07:00 zu 32,6/39,9 ct.
  Jetzt: 05:00–07:00 Modus `Pause`, wenn ein Slot der nächsten 12 h mindestens 2 ct teurer ist.
- **Freigabe (`Automatik`)** um 07:00, bei PV-Einspeisung > 200 W (Pause sperrt auch das Laden)
  oder ohne Preisvorteil. Danach am selben Tag keine erneute Pause.
- **Kein Überschreiben fremder Wahl:** Nur aus `Automatik`/`Pause`/`Laden` übernommen. Stellt
  jemand anderes um (Wallbox-Automation, Nutzer), endet die Pause ohne Rückholen.
- Merker `byd_morning_hold` / `byd_morning_hold_done` in `_persist` (übersteht Neustart).
- SF2400 Nr. 1 braucht das nicht: Die Reserve-Logik hält ihn schon zurück. Volle BYD-Integration
  in die Reserve bleibt Phase 6.

## v4.4.21-custom (2026-11-29)

### Härtung vor Phase 6 (Review 29.11.)

- **Notladung mit Hysterese:** Start bei `soc ≤ emergency_soc`, Ende erst bei
  `emergency_soc + 2`. Vorher endete sie beim ersten Prozent darüber (29.11. 18:12: SoC 2 → 4 %).
  Gilt auch im GO-Fenster. Merker `emergency_active` in `_persist`.
- **PvRule übernimmt keine fremde Ladeleistung:** Kam `prev_charge_w` aus einer anderen Regel
  (Notladung, Nacht, Planung), startet PvRule bei 0 W. Vorher fuhr sie die Leistung als
  `pv_surplus_charge` aus dem Netz herunter (29.11.: 2,4 kW ohne PV, rund 4 min zu 0,399 €).
  Eigene PV-Ladung regelt sie bei Wolken wie bisher herunter. Neues Kontextfeld `prev_reason`.
- **SummerRule respektiert die Peak-Reserve** (wie PeakRule in 4.4.20): mit Preisdaten und
  `cover_cap_w = 0` keine Sommer-Entladung.
- **Wirkungsgrad SF2400AC 0,92 → 0,80** (gemessen 78,4 %). Break-Even für das Decken steigt
  von 0,113 auf 0,130 €/kWh bei 0,104 € Ladepreis.
- **Statusanzeige:** `grid_protect_discharge` und `adaptive_peak_discharge` erscheinen als
  `expensive_discharge`, nur der Sehr-teuer-Zweig als `very_expensive_force`.
- **Nachtladestatus:** außerhalb 00–05 Uhr `inactive` statt des letzten Nachtstatus.
- Automationen entfernt: „SmartFlow: BYD Pause während Nachtladung“ (seit April aus, doppelt
  zum BYD-Manager) und „Einmalig: Batterien 07:00 zurück auf Automatik (29.11.)“.

## v4.4.20-custom (2026-11-29)

### Peak-Reserve hat Vorrang vor erzwungenem Entladen

Anlass: Am 29.11. lag der Tagespreis (0,326 €, 07–15 Uhr) über der adaptiven Peak-Schwelle
(min(Ø, Median) × peak_factor 1,05 ≈ 0,30 €). `PeakRule` entlud deshalb mit
`adaptive_peak_discharge`, obwohl `SelfConsumptionRule` für das teurere Fenster 15–20 Uhr
(0,399 €) aufsparen wollte (`cover_cap_w = 0`). SF1 fiel bis 15 Uhr von 90 auf 22 %, ab etwa
18 Uhr lief alles über das Netz.

- `PeakRule` greift nicht mehr, solange Preisdaten vorliegen und `cover_cap_w = 0` ist
  (Reserve für teurere Folge-Slots). Gilt für beide Zweige (adaptive Peak und Sehr-teuer).
- Ohne Preisdaten (`cover_breakeven = None`) unverändert.
- Hinweis: Die Number „Sehr-teuer-Schwelle“ wirkt nur ohne Preisdaten; mit Preisreihe gilt das
  95-%-Perzentil (`_derive_price_thresholds`). Die Änderung 0,29 → 0,35 € ist daher wirkungslos.
- Offen: Der BYD zählt nicht zur Peak-Reserve und entlädt nach 05 Uhr frei über den SMA.

## v4.4.19-custom (2026-11-28)

### Keine Rationierung im teuren Fenster

Anlass: Am 28.11. drosselte der Fork SF1 von 15 bis 20 Uhr auf verfügbare Energie / Reststunden
(etwa 1200–1350 W), obwohl die Hauslast zeitweise 3,7–4,4 kW betrug. Ergebnis: rund 2,6 kWh
Netzbezug zu 39,9 ct, während SF1 noch Energie hatte.

- Im Top-Fenster gilt jetzt immer die volle Geräteleistung (`profile_max_out`), auch ohne
  Preisdaten (Zeitfenster-Fallback). Bei einheitlichem Preis im Fenster ändert Strecken die
  Netzmenge nicht. Liegt die Last unter der Annahme, bleibt sonst um 20 Uhr Energie übrig.
- Unverändert: Vor dem Fenster und bei teureren Folge-Slots wird weiterhin über `reserve_kwh`
  aufgespart.

## v4.4.18-custom (2026-11-26)

### Anti-Windup im Entladeregler

Anlass: Beim Aus- und Einschalten von SF1 (26.11.) gab das Gerät keine Leistung ab, der Netzbezug
blieb. Der Regler erhöhte das Output-Limit Takt für Takt bis 2400 W. Beim Wiederanlauf gab SF1
sofort 2400 W ab, Einspeisung bis 573 W für etwa 9 s.

- `delta_discharge` begrenzt das Limit auf höchstens `MAX_STEP_UP` über der gemessenen
  Entladeleistung (`battery_ac_power`, z. B. `bat_in_out`). Gilt auch im Totband, wenn der BYD
  die Lücke deckt. Spielraum `MAX_STEP_UP`: hinkt die Messung einen Takt hinterher, bleibt das
  Limit stehen statt zu fallen.
- Ohne Zahlenwert am Sensor keine Grenze (Verhalten wie 4.4.17).
- Betrifft alle Regeln, die über `delta_discharge` entladen; feste Werte (manuell,
  Konstant-Entladung) und das Laden sind unverändert.

## v4.4.17-custom (2026-11-25)

### Wächter smartMode (zenSDK)

Anlass: Das Gerät schreibt bei `smartMode` 0 jeden Sollwert ins Flash. `smartMode` 1 bleibt
stehen, auch wenn `zendure_ha` ohne `smartMode` schreibt (gemessen 25.11.); nach einem
Neustart des Geräts gilt wieder der Flash-Wert.

- Neues optionales Feld „zenSDK-Host“ (IP des Geräts) im Netz-Schritt. Leer = Wächter aus,
  Verhalten wie 4.4.16.
- Alle 60 s `GET /properties/report`. Bei `smartMode` 0: `POST /properties/write` mit
  `smartMode` 1 und der Seriennummer aus dem Geräteregister, Warnung, Merker für Modus,
  Input und Output leeren (alle Sollwerte gehen neu raus). Schreibt nicht, wenn die SN im
  Report nicht passt.
- Fehler (HTTP, Timeout, `success` false) greifen nicht in die Regelung ein; Warnung erst
  nach drei Fehlschlägen in Folge, Meldung bei Rückkehr.
- Neuer Sensor „zenSDK smartMode“ mit Attributen `host`, `last_ok`, `corrections`,
  `failures_in_a_row`.

## v4.4.15-custom (2026-11-16)

### Absenkschutz für das Nachtladeziel

Anlass: In der Nacht zum 16.11. hob Solcast um 02:24 die Prognose für den Tag von 4,1 auf
7,2 kWh an. Der Fork berechnete den Ladebedarf neu, der BYD stoppte bei 35 % statt 71 %.

- Das höchste Nachtladeziel einer Nacht (gespeicherte Energie Zendure + BYD) wird gemerkt
  und darf bis zum Erreichen nicht mehr sinken. Anheben bleibt möglich. Bis zum Erreichen
  gilt das Tagesziel als nicht gedeckt: es wird weiter geladen und nachts nicht entladen.
- Gemerkt wird nur ein echter Ladeplan (Bedarf ab 0,5 kWh); ohne Bedarf bleibt nächtliches
  Entladen wie bisher möglich. Als erreicht gilt das Ziel bei weniger als 0,5 kWh Rest
  (wie die BYD-Stoppschwelle). Danach gilt wieder die normale Planung; ein neuer, größerer
  Plan in derselben Nacht wird erneut gemerkt. Der Reset-Service der Nachtladung löscht
  das gemerkte Ziel.
- Persistiert (`night_target_floor`: Datum, kWh, erreicht), damit ein Neustart in der
  Nacht das Ziel nicht verliert; gelöscht ab 05:00. Neues Detail `night_target_floor`.

## v4.4.14-custom (2026-11-15)

### Regelung der Entladung (Sprint „Regelung“ aus `docs/plan-smartflow-zwei-sf2400.md`)

Anlass: Bei Entladung fiel der Output alle 40–50 s einen Takt auf 0. Der Regler legte auf
einem bis zu 60 s alten Zählerwert nach, der BYD nahm das Überschwingen auf, und die
BYD-Sperre (einmal eingerastet schon ab 30 W) setzte die Entladung komplett aus.

- **Schneller Netzsensor (optional, `grid_fast_entity`):** Ein Sensor mit Vorzeichen
  (positiv = Bezug) hat Vorrang, solange er höchstens 20 s alt ist. Sonst gelten die
  bisherigen Zähler-Sensoren (150 s), danach wie bisher `grid_meter_stale`. Rückkehr zum
  schnellen Sensor erst nach drei frischen Takten. Neues Detail `grid_source`
  (`fast|base|none`), eine Log-Warnung pro Wechsel. Feld leer = Zählerwahl wie 4.4.13.
- **BYD-Ladung als Regelabweichung:** BYD-Ladung bis 300 W zählt im Entladeregler wie
  Einspeisung, der Output wird zurückgenommen statt auf 0 gesetzt. Gesperrt wird weiter
  bei über 300 W, bei mehr als 6 Takten in Folge über 30 W und bei über 30 W innerhalb von
  300 s nach großer Ladung. Die alte Einrast-Schwelle von 80 W gilt für die Entladesperre
  nicht mehr. Neue Details `byd_discharge_block` und `byd_charge_soft_w`. Unverändert
  mit der alten Regel arbeiten der Nacht-Guard (00–05 Uhr) und die Konstant-Entladung
  mit fester Leistung, weil dort nichts ausgeregelt wird.
- **Nachregeln nur bei neuem Messwert:** Läuft der Fork nicht auf dem schnellen Sensor,
  wird der Output nur erhöht, wenn der Zähler seit dem letzten Stellbefehl gemeldet hat
  (längstens 60 s Halten). Senken und der Start aus 0 bleiben frei. Gilt auch ohne
  schnellen Sensor und ändert damit das Verhalten gegenüber 4.4.13.

## v4.4.13-custom (2026-11-14)

### Härtung des Ein-Geräte-Betriebs (Phase 3 aus `docs/plan-smartflow-zwei-sf2400.md`)

- **Zähler-Altersprüfung:** Fehlt der Netzwert oder hat keiner der Zähler-Sensoren seit
  150 s gemeldet (`GRID_MAX_AGE_S`), wird die Entladung auf 0 gesetzt
  (`decision_reason: grid_meter_stale`). Bisher wurde der Wert als 0 W angenommen und der
  letzte Sollwert weitergefahren. Laden bleibt unberührt. 150 s statt der geplanten 30 s,
  weil die SMA-Sensoren im Ruhezustand nur alle 60 s melden; es genügt die Meldung eines
  der beiden Sensoren, weil der Export nachts minutenlang exakt 0 bleibt.
- **Geräte-Gesundheit:** `sensor.*_connection_status` (zendure_ha) am Gerät des SoC-Sensors
  wird ausgewertet (0 = offline). Bei Rückkehr werden alle Sollwerte neu gesendet.
  Neu in `details`: `device_health` (`ok|offline|unknown`), `grid_meter_valid`.
- **Stop-Hook:** Bei HA-Stop sowie Entladen/Reload des Eintrags werden Output 0 und
  Input 0 gesendet (5 s Timeout), unabhängig vom Merker. Hilft nicht bei Pi- oder
  WLAN-Ausfall.
- **AC-Modus:** Ein gelöschter Merker (Neustart, Gerät war offline) erzwingt das Neusenden
  des Modus, auch wenn die Entity ihn schon anzeigt.
- **Idle hält den AC-Modus:** Bei 0 W in beide Richtungen bleibt der aktuelle Modus stehen,
  statt auf `input` zu wechseln (bisher rund 400 Moduswechsel pro Tag).

**Files:** `coordinator.py`, `__init__.py`.

**Hinweis:** erfordert einen vollen `ha core restart`.

## v4.4.12-custom (2026-11-13)

### Fix — Adaptive Planung lud nach 05:00 zum Mischpreis (22,4 ct) aus dem Netz

Am 13.11. lud Zendure 05:11–06:21 mit 2400 W (`planning_latest_start`, SoC 69 → 85 %).
Ursachen in `_evaluate_adaptive_planning()`:
- **Peak zu breit:** `peak_threshold` = Basispreis × 1,05 ≈ 30,1 ct → schon der normale
  Tagespreis 32,6 ct ab 07:00 galt als Peak → `latest_start` lag sofort in der Vergangenheit.
  Fix: Für die Planung zählen nur Slots ≥ 95 % des höchsten künftigen Preises
  (`PLANNING_PEAK_TIER_RATIO`), bei Stufentarif also nur 15–20 Uhr (39,9 ct).
- **Multi-Peak-Faktor 1,4 griff immer:** jeder Stunden-Slot zählte als eigener Peak.
  Fix: `_peak_block_starts()` fasst zusammenhängende Slots zu einem Block zusammen.

Simuliert mit den Preisen vom 13.11.: alt → Laden um 05:11/06:00/06:30, neu → kein Laden.
Dynamischer Tarif (billig 15 ct, Peak 40 ct in 1,5 h) lädt weiterhin.
**Files:** `decision_engine.py`.

**Hinweis:** erfordert einen vollen `ha core restart`.

---

## v4.4.11-custom (2026-11-01)

### Feature — Nacht-Rückschau: Entscheidungen der letzten Nacht bis mittags lesbar

Bisher zeigte `sensor.*_nachtladung_status` nach 05:00 nur den letzten Status der Nacht
(z.B. „Kein Bedarf“), obwohl nachts geladen wurde. Jetzt:
- `BydNightChargeManager.log_night_event()` protokolliert im GO-Fenster jeden Wechsel von
  Zendure-Reason / BYD-Status (Zeit, Ziel-SoC; max. 30 Einträge) → `night_log`.
- `_finalize_night()` friert beim ersten Zyklus nach 05:00 die Bilanz ein → `night_last`
  (Start-/End-SoC, geladene kWh, geplante Ziele, Ampel-Flags, PV-Prognose, Protokoll).
- Beides als Attribute `last_night` / `night_log` am Sensor `nachtladung_status`
  (ändert sich nur bei Wechseln → Recorder-schonend).
- Dashboard (`home.yaml`, `home_mobile.yaml`): Nachtladungs-Karte phasenabhängig
  (00–05 live, 05–12 „letzte Nacht“, danach aktueller Stand) + neue Slide mit dem
  Entscheidungs-Protokoll.
**Files:** `byd_manager.py`, `coordinator.py`, `sensor.py`.

**Hinweis:** erfordert einen vollen `ha core restart`.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

---

## v4.4.10-custom (2026-11-01)

### Fix — BYD lud nachts über ihr Ziel hinaus bis 05:00

`BydNightChargeManager._decide_byd_mode()`: War das BYD-Ziel erreicht, während die
Zendure noch lud (bzw. Brücke/Tagesziel noch offen), blieb eine bereits ladende BYD
im Modus „Laden“; gleichzeitig wurde `night_active` gelöscht. Beim späteren
„Ziel erreicht“ fehlten damit beide Flags → kein Wechsel auf „Automatik“, die BYD
lud bis zum 05:00-Sicherheitsstopp (31.10./01.11.: Ziel ~45 %, tatsächlich 62 %).
Jetzt: BYD wechselt in diesen Fällen auf „Pause“ und `discharge_paused` wird gesetzt.

### Fix — Nachtladung zählte den Nachtverbrauch als Ladebedarf

`NightWindowController.assess()`: Tagesziel (`_pv_aware_day_target_kwh`) und
Abend-Zweig enthielten `nighttime_kwh` (Verbrauch bis 05:00) im Ladebedarf. Während
Laden/Pause läuft das Haus aber übers Netz, der Akku wird dafür nicht entladen.
Um 00:00 war der Bedarf dadurch ~7,5 kWh zu hoch → mehr als die Zendure aufnehmen
konnte → Overflow in die BYD. Jetzt: Ladebedarf ohne Nachtverbrauch
(`include_night=False`); die `*_covered`-Flags (inkl. Nacht) entscheiden weiterhin,
ob nachts entladen werden darf — dazwischen wird pausiert.
**Files:** `decision_engine.py`, `byd_manager.py`.

### Feature — BYD-Mindestreserve 10 % für die Morgenbrücke (05–08 Uhr)

Die Zendure liefert max. 2400 W; Wasserkocher + Kaffeemaschine + Warmwasser können
morgens darüber liegen. Steht die BYD bei ~0 %, fehlt die zweite Quelle. Jetzt lädt
`BydNightChargeManager` die BYD im GO-Fenster auf mind. `BYD_NIGHT_MIN_SOC` = 10 %
(`const.py`), auch kleine Restmengen < 0,5 kWh. An der Reserve (≤ 11 %) wird die BYD
bis 05:00 auf „Pause“ gehalten (kein Laden/Entladen-Pendeln), ab 05:00 wie bisher
„Automatik“. Nur bei gültigem BYD-SoC (unavailable wird nicht als 0 % gewertet).
**Files:** `const.py`, `byd_manager.py`.

**Hinweis:** erfordert einen vollen `ha core restart`.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

---

## v4.4.9-custom (2026-10-30)

### Feature — Zendure-SoC-Kalibrierung ins GO-Fenster vorziehen

Die Zendure-Firmware erzwingt alle ~30 Tage ohne 100 %-Ladung eine Kalibrierung und
lädt dann mit voller Leistung aus dem Netz — unabhängig von `ac_mode`/Limits, ggf.
zum Peak-Preis (z.B. 30.10. 17:20 Uhr, ~0,40 €/kWh). Jetzt: Ist
`sensor.*_next_calibration` (zendure_ha, gleiches Gerät wie der SoC-Sensor) in
≤ 5 Tagen fällig, lädt der `NightWindowController` im GO-Fenster mit max. Leistung
auf 100 % (reason `night_charge_calibration`). Bei 100 % setzt zendure_ha die
nächste Kalibrierung auf +30 Tage → Bedingung endet von selbst. Im Assessment wird
`z_charge_kwh` auf "bis 100 %" angehoben, damit `BydManager` die BYD-Entladung
pausiert. **Files:** `decision_engine.py`, `coordinator.py`, Übersetzungen.

**Hinweis:** erfordert einen vollen `ha core restart`.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

---

## v4.4.8-custom (2026-10-30)

### Fix — Nachtladung "Geladen" zeigte Netto-Differenz statt geladener Energie

`zendure_laden_kwh`/`byd_laden_kwh` wurden als `SoC jetzt − SoC 00:00` berechnet.
Lud der Akku früh in der Nacht und entlud danach bis 05:00 wieder, hob sich das
gegenseitig auf (z.B. Zendure 45→67→47 % ⇒ Anzeige 0,3 kWh statt ~22 %).
Jetzt werden in `_calc_targets()` nur SoC-Anstiege seit Nachtbeginn aufsummiert
(`night_soc_snapshot` um `z_last`/`byd_last`/`z_charged_pct`/`byd_charged_pct`
erweitert). Unavailable-Phasen des BYD-SoC (→ -1) werden übersprungen, damit der
Sprung beim Wiederkommen nicht als Ladung zählt. **Files:** `byd_manager.py`.

**Hinweis:** erfordert einen vollen `ha core restart`.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

---

## v4.4.7-custom (2026-08-01)

### Feature — Nachtladung-Ampel (letzte Nacht auf einen Blick)

Neuer Sensor `night_traffic_light` (grün/gelb/rot), kombiniert über Zendure + BYD:
- **Grün:** in der letzten Nacht wurde tatsächlich geladen (`zendure_actual_kwh` oder
  `byd_actual_kwh` ≥ 0.05 kWh seit Nachtbeginn) — überschreibt eine vorherige Pause.
- **Gelb:** nichts geladen, aber Entladung wurde pausiert (BYD `discharge_paused` oder
  Zendure-`NightWindowController`-Reason aus `_NIGHT_PAUSE_REASONS`).
- **Rot:** weder geladen noch pausiert.

Neuer persistenter State `self._persist["night_summary"] = {"charged", "paused"}`,
zurückgesetzt synchron mit `night_soc_snapshot` bei Nachtbeginn (`byd_manager.py`,
`_calc_targets()`), damit der Status tagsüber bis zur nächsten Nacht stehen bleibt
(analog zu `zendure_laden_kwh`/`byd_laden_kwh`). **Files:** `byd_manager.py`,
`coordinator.py`, `sensor.py`, Übersetzungen (`de.json`/`en.json`, root + `translations/`).
Dashboard: 3-LED-Ampel im Titel der "Nachtladung"-Card (`dashboards/views/home.yaml`,
`home_mobile.yaml`), gespeist aus `sensor.battery_smartflow_ai_nachtladung_ampel`.

**Hinweis:** `coordinator.py`/`byd_manager.py`-Änderungen erfordern einen vollen
`ha core restart`.

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>

---

## v4.4.6-custom (2026-07-30)

### Bugfix — PV-bewusstes Tagesziel zählte Nacht/Brücke doppelt

**Problem:** `_pv_aware_day_target_kwh()` (Punkt 3, PLAN_MODUL3_IMPROVEMENTS.md) addierte
`bridge_kwh + nighttime_kwh` explizit vorne und zusätzlich noch einmal implizit über
`daily_consumption_kwh` (`nighttime_w × 11h + daytime_w × 10h`), dessen Nighttime-Anteil
Nacht/Brücke bereits enthielt. Der PV-Abzug (`pv_for_battery = pv_forecast − pv_self_consumption_kwh`)
neutralisierte davon nur den Tagesanteil und nutzte zudem — anders als `evening_covered` —
nicht den `pv_optimism_factor`. Ergebnis: unnötige Netzladung trotz komfortabler
PV-Prognose. Konkret in der Nacht 29.→30.07.: Ziel wurde mit 14,8 kWh berechnet
(`battery_usable` bereits bei 11,6 kWh), obwohl Brücke und Abend rechnerisch längst
gedeckt waren — richtig wären ~6,4 kWh gewesen, also kein Ladebedarf.

**Analyse:** Vergleich PV-Prognose (Solcast, Wert um 0 Uhr) vs. realer Tagesertrag der
letzten 7 Tage zeigt, dass die Prognose an jedem einzelnen Tag unter dem realen Ertrag
lag (+7 % bis +199 %, Median ~+20–30 %) — der von der alten Formel unterstellte
"PV-Defizit" war damit in der Praxis nie gegeben, der Doppelzähl-Fehler hat also
systematisch, nicht nur theoretisch, zu unnötiger Netzladung geführt.

**Fix:** Formel ersetzt durch `bridge_kwh + nighttime_kwh + max(0, (pv_self_consumption_kwh
+ evening_need) − pv_forecast_kwh × pv_optimism_factor)` — analog zur bereits korrekten
`evening_covered`-Logik, ohne Doppelzählung von Nacht/Brücke, mit konsistentem
Optimismus-Faktor. `daily_consumption_kwh` wird dadurch nicht mehr verwendet (Feld bleibt
im `DecisionContext` bestehen, da es sonst nirgends referenziert wird und die Änderung
sonst über den Scope des Fixes hinausgegangen wäre). Betrifft sowohl
`NightWindowController.assess()` (Nachtladung) als auch
`DecisionEngine._calc_pv_aware_zendure_target_soc()` (PlanningRule tagsüber), da beide
dieselbe Formel teilen. **Files:** `decision_engine.py`.

**Hinweis:** Änderungen in `decision_engine.py` erfordern einen vollen `ha core restart`
(Modul bleibt sonst in `sys.modules` und die alte Formel greift weiter).

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>

---

## v4.4.5-custom (2026-07-23)

### Fix — Konfiguriertes Peak-Schutzfenster (15-20 Uhr) wurde bei vorhandenen Preisdaten ignoriert

**Problem:** `grid_protect_active`/`top_hours` (Netzbezugsschutz-Rationierung, Modul 3)
wurden bei vorhandenen Preisdaten ausschließlich aus `very_expensive_threshold`
abgeleitet — das über `SETTING_PEAK_PROTECT_START`/`SETTING_PEAK_PROTECT_END`
konfigurierte Zeitfenster (Default 15-20 Uhr) galt nur als Fallback **ohne**
Preisdaten und wurde komplett ignoriert, sobald eine Preisreihe vorlag. Unterschreitet
der Preis innerhalb von 15-20 Uhr kurz die `very_expensive`-Schwelle (z.B. ein
Preis-Einbruch mitten im teuren Fenster), wurde diese Stunde nicht mitgezählt —
der Akku hätte in genau dieser Stunde ungeschützt sein können.

**Fix:** Das konfigurierte Fenster gilt jetzt zusätzlich als Mindest-Garantie:
`top_hours = max(preisgetriebene_top_hours, restliche_stunden_im_konfigurierten_fenster)`.
Die preisgetriebene Erkennung kann den Schutz weiterhin über 20 Uhr hinaus
verlängern, falls die Preise dort noch teuer sind — das Fenster hebt den Schutz
nur an, nie ab. **Files:** `coordinator.py`.

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>

---

## v4.4.4-custom (2026-07-23)

### Bugfix — Entladeschutz-Fall in `NightWindowController.assess()` fehlte (Regression)

**Problem:** ARCHITECTURE.md dokumentiert für Schritt 1 (Brücke 05–08 Uhr) zwei Fälle
für `projected_at_5 < bridge_kwh`: bei `battery_usable >= bridge_kwh` genügt reiner
Entladeschutz (`idle`, kein Laden), erst bei `battery_usable < bridge_kwh` wird
tatsächlich geladen. Der Code kannte nur noch den zweiten Fall — `charge_needed`
wurde immer aus dem pessimistischen `projected_at_5` berechnet (das den erwarteten
Nachtverbrauch bereits abzieht), auch wenn der aktuelle Stand die Brücke längst
gedeckt hätte. Ergebnis: unnötiges Nachladen, obwohl reines Pausieren (Zendure/BYD
entladen ohnehin nicht, `ac_mode=input`) ausgereicht hätte. Diese Fallunterscheidung
war vor einigen Wochen vorhanden und ist bei einem Refactoring versehentlich entfernt
worden.

**Fix:** `assess()` prüft `battery_usable >= ctx.bridge_kwh` vor der
`projected_at_5`-Rechnung und setzt `charge_needed = 0.0`, falls die Brücke bereits
gedeckt ist. `_apply_constraints()` gibt für diesen Fall den eigenen reason
`night_bridge_discharge_protection` zurück (statt des generischen
`night_charge_pause`), damit er im Rule-Trace-Debug-Log von "z_charge < 0.2 kWh trotz
echtem Bedarf" unterscheidbar ist. Zusätzlich wurde der Nachbar-Zweig
(`battery_usable < bridge_kwh`) von `charge_needed = bridge_kwh - projected_at_5` auf
`charge_needed = bridge_kwh - battery_usable` umgestellt (ARCHITECTURE.md Zeile 118)
— der erwartete Nachtverbrauch fällt durch den Entladeschutz während des Ladens
(`ac_mode=input`) ohnehin nicht an, die alte Formel lud daher unnötig mehr.
**Files:** `decision_engine.py`.

**Test:** `tests/test_night_window_controller.py` deckt beide Zweige (Entladeschutz
vs. echter Ladebedarf) sowie den unveränderten `bridge_covered=True`-Fall ab —
erster automatisierter Test im Projekt.

---

## v4.4.3-custom (2026-07-22)

### Bugfix — BYD ignorierte das neue Tagesziel (Anschluss an v4.4.2-custom)

**Problem:** `BydNightChargeManager._decide_byd_mode()` pausierte BYD nur bei
`bridge_covered=False`, nicht bei `day_target_covered=False` (dem in v4.4.2-custom
eingeführten, umfassenderen Tagesziel inkl. Peak-Fenster ab 15 Uhr). Beobachtet in
der Nacht 21.→22.07.: Zendure lud korrekt gegen das eingebrochene PV-Forecast nach,
BYD blieb aber auf `bridge_covered=True` hängen (Brücke allein war gedeckt) und lief
auf eigener Automatik weiter, statt zu pausieren.

**Fix:** `_calc_targets()` gibt jetzt zusätzlich `day_target_covered` zurück,
`_decide_byd_mode()` bekommt es als Parameter und pausiert BYD bei
`not bridge_covered or not day_target_covered`. **Files:** `byd_manager.py`.

Zendure-Priorität vor BYD (`z_charge = min(gap, need)`, `byd = max(0, need - z_charge)`,
BUG-004) und Brücken-Schutz auch im manuellen Modus (BUG-013) waren bereits korrekt
implementiert — kein Fix nötig, siehe DEBUG_NOTES.md.

---

## v4.4.2-custom (2026-07-21)

### Feature — Nachtladung deckt Peak-Fenster ab 15 Uhr vor (Punkt 3, PLAN_MODUL3_IMPROVEMENTS.md)

**Problem:** `NightWindowController` lud im GO-Fenster (0–5 Uhr) bisher nur bis
`bridge_kwh` (Brücke 05–08) + `evening_need` (18–24 Uhr). Reichte die
PV-Prognose nicht für den restlichen Tag inkl. Preis-Peak (15–20 Uhr), musste
`PlanningRule` danach zu einem teureren Tagespreis nachladen (beobachtet:
Nachladung im 5–7-Uhr-Fenster zu 0,224 €/kWh statt im 0,104-€/kWh-GO-Fenster).

**Fix:** Neue Modulfunktion `_pv_aware_day_target_kwh` (dieselbe Formel wie
`DecisionEngine._calc_pv_aware_zendure_target_soc`, jetzt aus beiden Stellen
aufgerufen statt dupliziert). `NightWindowController.assess()` prüft zusätzlich
das PV-bewusste Tagesziel (`day_target_covered`, neues Feld in
`NightEnergyAssessment`) und lädt im GO-Fenster nach, falls die PV-Prognose den
Tagesverbrauch nicht deckt. Bei ausreichender PV-Prognose ≈ `bridge_kwh` →
kein Effekt auf bestehendes Verhalten.

`_apply_constraints()`: `needs_charge` berücksichtigt jetzt zusätzlich
`day_target_covered`.

Kein neuer Schalter — hängt am bestehenden PV-Forecast-Feature
(`pv_forecast_kwh < 0` → deaktiviert wie zuvor).

---

## v4.4.1-custom (2026-06-26)

### Bugfix

**30W Deadband für `_byd_blocks_discharge` (decision_engine.py)**
`_byd_blocks_discharge` blockierte Zendure-Entladung bei jedem BYD-Ladewert > 0 W —
also auch bei Messrauschen und Restwerten direkt nach dem Pausieren der BYD.
Schwellwert analog zu `_byd_blocks_charge` (120 W) auf 30 W angehoben.
Praktische Auswirkung: Manual constant_discharge startet jetzt sofort nach dem
BYD-Pause-Befehl, ohne auf das vollständige Abklingen der Leistung warten zu müssen.

---

## v4.4.0 (2026-06-11)

### Stabilität — P1-Fixes aus Code Review (REVIEW_REPORT.md)

**Flash-Schonung: Store-Save entkoppelt (I1)**
`_persist` wurde bisher bei jedem 10-s-Zyklus auf `.storage` geschrieben (~8 600
Writes/Tag). Jetzt verzögertes Speichern via `Store.async_delay_save` (60 s,
gebündelt); sofortiges Speichern nur noch bei Moduswechsel und Shutdown
(`async_shutdown` flusht). Der Store schreibt offene Saves bei HA-Stop automatisch.

**Latenter Crash im Preis-Parser behoben (S1)**
`dt_util.replace(dt, tzinfo=tz)` existiert nicht in `homeassistant.util.dt` —
naive Zeitstempel in Preisdaten hätten einen AttributeError und damit
Unavailability aller Entities ausgelöst. Korrigiert zu `dt.replace(tzinfo=tz)`.

**Setpoint-Setter: Cache nur bei Erfolg (S3)**
`last_set_mode/input_w/output_w` wurden vor dem Service-Call gesetzt
(`blocking=False`, keine Fehlerbehandlung) — fehlgeschlagene Kommandos wurden
nie wiederholt. Jetzt `blocking=True` mit try/except; bei Fehler bleibt der
Cache alt → automatischer Retry im nächsten Zyklus. Redundantes Überschreiben
von `last_set_output_w` in `_apply_setpoints` entfernt.

**Fehler-Isolation im Update-Zyklus (S2)**
Preis-Parsing, BYD-Nachtlade-Update und Profit-Tracking sind einzeln
abgesichert und degradieren (Zyklus läuft weiter, `engine_health` zeigt
Preisprobleme an), statt alle ~30 Entities unavailable zu schalten.
Unerwartete Fehler werden jetzt mit Traceback geloggt (`_LOGGER.exception`).

**BYD-Leistungs-Call abgesichert (S4)**
`input_number.set_value` in `byd_manager.update()` analog `_set_mode` mit
try/except; Cache-Update nur bei Erfolg.

**Moduswechsel sofort persistiert (S6)**
ai_mode/manual_action/season_override werden bei Auswahl sofort gespeichert —
ein Neustart ≤10 s nach Umschalten verliert den Modus nicht mehr.

**Single-Instance-Schutz im Config Flow (S7)**
unique_id aus der AC-Mode-Entität + `_abort_if_unique_id_configured`, plus
Daten-Vergleich für Alt-Einträge ohne unique_id. Verhindert zwei Einträge,
die dasselbe Zendure-Gerät gegeneinander steuern. Abort-Übersetzungen in
de/en/fr/strings.json ergänzt.

**Robustes Config-Parsing (S9)**
`_get_battery_capacity()` nutzt `_to_float` statt ungeschütztem `float()` —
kein Setup-Crash mehr bei korruptem `pack_capacity_kwh`.

---

## v4.3.2 (2026-06-08)

### Übernahme aus offiziellem PalmManiac-Branch

**Hauslast-Berechnung bei AC-Ladung (PalmManiac 4.0.6)**
Bei AC-Ladung der Zendure-Batterie wurde die Ladeleistung über `grid_import`
fälschlich als zusätzlicher Hausverbrauch gewertet. Korrigiert durch Abzug von
`battery_charge_w` in [coordinator.py](custom_components/battery_smartflow_ai/coordinator.py)
`_read_sensors()`. Betrifft alle abgeleiteten Entscheidungen während aktiver
AC-Netzladung.

**DB-Wachstum durch große Sensor-Attribute (PalmManiac 4.2.0-Beta2)**
Bisher wurde der vollständige interne `details`-Dict an alle ~25 Sensoren als
`extra_state_attributes` gehängt. Bei 10-s-Updates ließ das die Home-Assistant-
Recorder-DB unnötig schnell wachsen. Nur noch `device_profile` bekommt eine
gekürzte Profil-/Diagnoseübersicht.

**Stabile Zeitstempel (PalmManiac 4.2.0-Beta2)**
`next_action_time` wird nicht mehr bei jedem Regelzyklus auf die aktuelle
Uhrzeit gesetzt, sondern nur beim Start einer Aktion. Helper `_stable_iso_minute`
rundet zusätzlich auf volle Minuten, um Sekunden-Jitter im Recorder zu vermeiden.

---

## v4.3.1 (2026-04-19)

### Refactoring — Code-Qualität (kein Verhaltens-Änderung für Endnutzer)

**NightWindowController 4-Layer-Architektur**
`evaluate()` ist jetzt in vier klar getrennte Schichten aufgeteilt:

1. `assess()` — reine Energiebilanz (Physik, keine Seiteneffekte)
2. `_apply_constraints()` — Energie-Constraints (Emergency, bridge/evening-Ladebedarf)
3. `_apply_system_guards()` — Geräte-Koordination (Wallbox, BYD, BYD-Zyklus-Flags)
4. `_apply_policy()` — Strategie (Manual, Auto-Entladen, Idle) — keine Guard-Aufrufe

Korrekturen im Rahmen des Refactorings:
- Wallbox-Guard hat in `_apply_system_guards` Priorität vor BYD-Guard — stellt ursprüngliches
  Verhalten (Output-Modus halten bei aktiver Wallbox) korrekt wieder her
- `night_charge_required` / `night_charge_active` aus `_apply_constraints` in
  `_apply_system_guards` verschoben (BYD-Systemzustand ≠ Energie-Physik)
- `_bridge_reserve_blocks_discharge()` im NWC-Pfad als mathematisch redundant
  identifiziert und entfernt (`bridge_covered = True` impliziert `bridge_reserve = False`)

**Unit Tests — NightWindowController**
21 Tests für `assess()` und `discharge_is_profitable()` in `tests/test_night_controller.py`.
Pytest läuft lokal ohne HA-Installation (direkte `importlib`-Loader in `conftest.py`).

---

## v4.3.0 (2026-04-19)

### Neue Features — Transparenz & Observability

**Night-Assessment Sensoren (Punkt 1)**
Vier neue Sensoren machen die Nacht-Energiebilanz des `NightWindowController` sichtbar:
- `sensor.battery_smartflow_ai_night_assessment_projected_at_5` — projizierter Energievorrat bei 05:00 (kWh)
- `sensor.battery_smartflow_ai_night_assessment_battery_at_18` — projizierter Energievorrat bei 18:00 (kWh)
- `sensor.battery_smartflow_ai_night_assessment_charge_needed_kwh` — Gesamtladebedarf dieser Nacht (kWh)
- `sensor.battery_smartflow_ai_night_break_even_price` — Break-Even-Preis für Entladung (`avg_charge_price / round_trip_efficiency`) in €/kWh; `None` wenn noch kein avg_charge_price vorliegt

Außerhalb des 00–05-Fensters zeigen alle vier Sensoren `None` (kein Assessment aktiv).

**Season Override (Punkt 5)**
Neue Select-Entity `select.battery_smartflow_ai_jahreszeit_override` (`auto` / `summer` / `winter`).
Im `auto`-Modus (Default) läuft die bisherige Auto-Detection unverändert. Bei `summer` oder `winter`
wird `_season_detection()` übersprungen und der Wert direkt als `ctx.season` verwendet —
ohne `ai_mode` wechseln zu müssen. Der Override überlebt HA-Neustarts (gespeichert in `runtime_mode`
→ `_persist`). Motiviert durch beobachtetes Flattern zwischen `summer`/`winter` an Übergangstagen.

**Abendverbrauch konfigurierbar (Punkt 4)**
Neue Number-Entity `number.battery_smartflow_ai_evening_consumption_w` (0–2000 W, Schritt 50 W,
Default 500 W). Ersetzt die hardcodierte Formel `bridge_kwh × 2.0` in `NightWindowController.assess()`.
Der Wert beschreibt den Hausverbrauch von 18–24 Uhr (6h); `evening_need = evening_consumption_w / 1000 × 6`.
Default 500 W ergibt 3,0 kWh — identisch zum bisherigen Verhalten, kein Breaking Change.

**Tägliches Profit-Tracking (Punkt 2)**
Neuer Sensor `sensor.battery_smartflow_ai_profit_today_eur` zeigt den Arbitrage-Gewinn
des laufenden Tages. Wird täglich um Mitternacht auf 0 zurückgesetzt (Datumsprüfung in
`_track_profit()`). Der kumulierte Gesamt-Sensor `profit_eur` bleibt unverändert.

---

## v4.2.0 (2026-04-18)

### Refactoring — Code-Qualität (kein Verhaltens-Änderung)

**`NightWindowController.is_active()` — explizite Fenster-Ownership**
Die Nacht-Bedingung (00–05 Uhr + Modus-Check) ist jetzt in einer eigenen
Methode `is_active(ctx)` gekapselt. `DecisionEngine.evaluate()` ruft sie
auf und ist dadurch deutlich schlanker. Die Logik ist isoliert und testbar.

**`BydNightChargeManager.update()` aufgesplittet**
Der 90-Zeilen-Monolith wurde in drei Hilfsmethoden zerlegt:
- `_calc_targets()` — berechnet Lade-Ziele aus Assessment und SoC-Snapshot
- `_decide_byd_mode()` — bestimmt Ziel-Modus, aktualisiert State-Flags
- `_persist_night_plan()` — schreibt Nachtplan in `_persist`

**`_CycleState`-Dataclass + `_async_update_data()` aufgesplittet**
Der 300-Zeilen-Monolith `_async_update_data()` in `coordinator.py` wurde in
8 fokussierte Methoden zerlegt. `_CycleState` fasst alle Sensor-Werte und
abgeleiteten Größen eines Zyklus zusammen und wird durch die Methoden
durchgereicht — keine losen Variablen mehr zwischen den Abschnitten:
- `_sensor_invalid_payload()` — Frühausstieg bei fehlenden Pflichtsensoren
- `_read_sensors(now)` — liest alle Sensoren, gibt `_CycleState` zurück
- `_build_decision_context(state)` — baut `DecisionContext` aus `_CycleState`
- `_apply_soc_guards(decision, state)` — BMS-Limit- und Hysterese-Guards
- `_track_profit(decision, state)` — Profit-Tracking für Laden und Entladen
- `_apply_setpoints(decision, now)` — schreibt Zendure-Sollwerte
- `_build_response_payload(ctx, decision, state, ...)` — baut Coordinator-Payload
- `_async_update_data()` — schlanker Orchestrator (~20 Zeilen)

**Bool-Flags korrigiert**
`runtime_settings` ist jetzt `dict[str, Any]` statt `dict[str, float]`.
`pv_forecast_enabled` und `wallbox_block_enabled` werden mit `bool()`
ausgewertet statt `float() >= 1.0`, was der tatsächlichen Semantik entspricht.

---

## v4.1.0 (2026-04-18)

### Refactoring — Code-Qualität (kein Verhaltens-Änderung)

**`DecisionResult` ist jetzt immutable (`frozen=True`)**
Direkte Attribut-Mutationen nach `engine.evaluate()` wurden durch
`dataclasses.replace()` ersetzt. Die drei Guards (`soc_limit_upper`,
`soc_limit_lower`, `soc_min_resume_block`) in `coordinator.py` erzeugen
jetzt explizit neue Objekte statt das Ergebnis still zu überschreiben.
Debugging und Nachvollziehbarkeit werden dadurch deutlich einfacher.

**`build_device_info()` — zentrale Device-Metadaten**
Statt den identischen Device-Info-Block in `sensor.py`, `number.py`,
`select.py` und `switch.py` je einzeln zu pflegen, gibt es jetzt einen
einzigen Helper in `const.py`. Eine Änderung (z.B. `sw_version`) wirkt
sich automatisch auf alle Entities aus.

**`_SETTING_DEFAULTS`-Dict in `number.py`**
Die 15-gliedrige `if/elif`-Chain für Setting-Defaults beim Setup wurde
durch ein Dict-Lookup ersetzt. Neue Settings müssen nur noch an einer
Stelle (im Dict) eingetragen werden.

**Version-Konsistenz hergestellt**
`const.py` und `manifest.json` zeigten unterschiedliche Versionsnummern
(`3.6.0-custom` vs. `4.0.0-custom`). Beide sind jetzt auf `4.1.0-custom`
synchronisiert.

---

## v4.0.0 (2026-04-17)

Initiale Version des Custom Forks.
Einführung von `NightWindowController`, `BydNightChargeManager`,
PV-Forecast-basierter Nachtladung, Season Detection und
`NightEnergyAssessment` als Single Source of Truth.
