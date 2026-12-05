"""Wärmequelle: Kosten je kWh Wärme für Heizkörper und Klimaanlage (COP-Kurve)."""

from __future__ import annotations

from dataclasses import dataclass

from .const import DEFAULT_COP_CURVE, DEFAULT_EFFICIENCY

HYSTERESIS = 0.05


@dataclass(frozen=True)
class SourceChoice:
    source: str  # "heizkoerper" | "klima"
    available: bool  # False, wenn Preise fehlen (Fallback Heizkörper)
    cost_rad: float | None
    cost_ac: float | None


def cop_at(outdoor: float, curve: list[list[float]] | None = None) -> float:
    pts = sorted((float(t), float(c)) for t, c in (curve or DEFAULT_COP_CURVE))
    if outdoor <= pts[0][0]:
        return pts[0][1]
    if outdoor >= pts[-1][0]:
        return pts[-1][1]
    for (t0, c0), (t1, c1) in zip(pts, pts[1:]):
        if t0 <= outdoor <= t1:
            return c0 + (c1 - c0) * (outdoor - t0) / (t1 - t0)
    return pts[-1][1]


def radiator_cost(house: dict) -> float | None:
    """€ je kWh Wärme im Heizkörper-Kreis."""
    system = house.get("heating_system", "unknown")
    prices = house.get("prices", {})
    eff = prices.get("efficiency") or DEFAULT_EFFICIENCY.get(system)
    if system == "heatpump":
        el = prices.get("electricity")
        return el / eff if el and eff else None
    fuel = prices.get("fuel")
    if system in ("gas", "oil", "district") and fuel and eff:
        return fuel / eff
    return None


def choose_source(house: dict, outdoor: float | None, previous: str | None = None) -> SourceChoice:
    """Günstigere Quelle für „Automatisch“.  Ohne Preise: Heizkörper, ``available=False``."""
    el = house.get("prices", {}).get("electricity")
    rad = radiator_cost(house)
    if outdoor is None or not el or rad is None:
        return SourceChoice("heizkoerper", False, rad, None)
    cost_ac = el / cop_at(outdoor, house.get("ac_cop_curve"))
    if previous == "klima":
        pick = "heizkoerper" if rad < cost_ac * (1 - HYSTERESIS) else "klima"
    elif previous == "heizkoerper":
        pick = "klima" if cost_ac < rad * (1 - HYSTERESIS) else "heizkoerper"
    else:
        pick = "klima" if cost_ac < rad else "heizkoerper"
    return SourceChoice(pick, True, rad, cost_ac)
