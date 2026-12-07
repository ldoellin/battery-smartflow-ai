"""Aufteilen eines Gesamt-Sollwerts auf mehrere Zendure-Geräte (Phase 6, 4.4.23).

Reine Funktionen ohne Home-Assistant-Abhängigkeit, damit sie per Stub-Test
prüfbar sind. Die Entscheidungslogik sieht eine virtuelle Batterie; hier wird
deren Lade- oder Entladeleistung auf die Geräte verteilt.
"""
from __future__ import annotations

from dataclasses import dataclass

# Unter SINGLE_BELOW_W arbeitet nur ein Gerät; zurück auf zwei erst ab SINGLE_RELEASE_W
SINGLE_BELOW_W = 600.0
SINGLE_RELEASE_W = 700.0
# Kleinerer Anteil als dieser geht ans andere Gerät (Anlaufzeit kleiner Leistungen)
MIN_SHARE_W = 100.0


@dataclass
class DeviceView:
    key: str
    soc: float | None
    capacity_kwh: float
    healthy: bool
    soc_limit: int | None = None          # 1 = oben voll, 2 = unten leer (BMS)
    discharge_blocked: bool = False       # Entlade-Hysterese um soc_min
    measured_out_w: float | None = None   # gemessene Entladung (≥ 0), None = kein Wert
    max_w: float = 2400.0


def can_charge(d: DeviceView, soc_max: float) -> bool:
    return d.healthy and d.soc is not None and d.soc_limit != 1 and d.soc < soc_max


def can_discharge(d: DeviceView) -> bool:
    return d.healthy and d.soc is not None and d.soc_limit != 2 and not d.discharge_blocked


def _weight(d: DeviceView, mode: str, soc_min: float, soc_max: float) -> float:
    cap = max(d.capacity_kwh, 0.0) or 1.0
    soc = float(d.soc or 0.0)
    if mode == "output":
        return max(0.0, soc - soc_min) * cap
    return max(0.0, soc_max - soc) * cap


def _fill(total: float, keys: list[str], weights: dict[str, float], caps: dict[str, float]) -> dict[str, float]:
    """Proportional verteilen, Überschuss über die Grenze ans nächste Gerät (Wasserfüllung)."""
    out = {k: 0.0 for k in keys}
    open_keys = list(keys)
    rest = total
    while rest > 1e-6 and open_keys:
        wsum = sum(weights[k] for k in open_keys)
        shares = {
            k: rest * (weights[k] / wsum if wsum > 0 else 1.0 / len(open_keys))
            for k in open_keys
        }
        rest = 0.0
        still_open = []
        for k in open_keys:
            room = caps[k] - out[k]
            take = min(shares[k], room)
            out[k] += take
            rest += shares[k] - take
            if caps[k] - out[k] > 1e-6:
                still_open.append(k)
        if len(still_open) == len(open_keys):
            break
        open_keys = still_open
    return out


def split_power(
    total_w: float,
    mode: str,
    devices: list[DeviceView],
    soc_min: float,
    soc_max: float,
    prev_single: str | None = None,
    only: set[str] | None = None,
    step_up_w: float | None = None,
) -> tuple[dict[str, int], str | None]:
    """Verteilt total_w (W, ≥ 0) im Modus "input" (Laden) oder "output" (Entladen).

    Gibt (Sollwert je Gerät in W, Einzelgerät oder None) zurück. Geräte, die keine
    Leistung annehmen, bekommen 0. `only` beschränkt auf bestimmte Geräte
    (Kalibrierung, Notladung). `step_up_w`: Anti-Windup je Gerät beim Entladen,
    Anteil höchstens gemessene Abgabe + step_up_w (ohne Messwert keine Grenze).
    """
    result = {d.key: 0 for d in devices}
    total = max(0.0, float(total_w or 0.0))
    eligible = [
        d for d in devices
        if (can_discharge(d) if mode == "output" else can_charge(d, soc_max))
        and (only is None or d.key in only)
    ]
    if total <= 0.0 or not eligible:
        return result, None

    caps: dict[str, float] = {}
    for d in eligible:
        cap = float(d.max_w)
        if mode == "output" and step_up_w is not None and d.measured_out_w is not None:
            cap = min(cap, max(0.0, d.measured_out_w) + float(step_up_w))
        caps[d.key] = cap
    weights = {d.key: _weight(d, mode, soc_min, soc_max) for d in eligible}
    keys = [d.key for d in eligible]

    single: str | None = None
    if len(keys) > 1:
        limit = SINGLE_RELEASE_W if prev_single in keys else SINGLE_BELOW_W
        if total < limit:
            single = prev_single if prev_single in keys else max(keys, key=lambda k: weights[k])

    if single is not None:
        shares = {k: 0.0 for k in keys}
        shares[single] = min(total, caps[single])
        rest = total - shares[single]
        if rest >= MIN_SHARE_W:
            others = [k for k in keys if k != single]
            shares.update(_fill(rest, others, weights, caps))
    else:
        shares = _fill(total, keys, weights, caps)
        # Kleiner Restanteil: ans andere Gerät, soweit dort Platz ist, sonst entfällt er
        for k in keys:
            if 0.0 < shares[k] < MIN_SHARE_W and len(keys) > 1:
                for o in (o for o in keys if o != k):
                    move = min(caps[o] - shares[o], shares[k])
                    shares[o] += move
                    shares[k] -= move
                if shares[k] < MIN_SHARE_W:
                    shares[k] = 0.0

    # Ganzzahlig (abrunden); Rundungsrest an das Gerät mit dem größten Nachkommarest
    ints = {k: int(shares[k]) for k in keys}
    diff = int(round(sum(shares.values()))) - sum(ints.values())
    for k in sorted(keys, key=lambda k: shares[k] - ints[k], reverse=True):
        if diff <= 0:
            break
        if shares[k] > 0 and ints[k] + 1 <= caps[k] + 1e-6:
            ints[k] += 1
            diff -= 1
    result.update(ints)
    return result, single
