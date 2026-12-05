"""Aufheizrate je Raum lernen (K/h, exponentiell geglättet)."""

from __future__ import annotations

from datetime import datetime

MIN_RATE = 0.2
MAX_RATE = 4.0
DEFAULT_RATE = 1.0
ALPHA = 0.3
MIN_WINDOW_MIN = 10.0
MIN_RISE = 0.1


def update_rate(rt: dict, now: datetime, temp: float | None, heating: bool, paused: bool) -> None:
    """Fortschreiben der Lernprobe in ``rt`` (``rate``, ``learn_t``, ``learn_at``).

    Eine Probe beginnt, sobald geheizt wird; sie endet, wenn nicht mehr geheizt wird oder
    pausiert ist (Fenster, Kamin).  Gewertet wird nur, wenn mindestens 10 Minuten vergangen
    und die Temperatur um mindestens 0,1 K gestiegen ist.
    """
    rt.setdefault("rate", DEFAULT_RATE)
    if temp is None or paused or not heating:
        if rt.get("learn_at") and temp is not None and not paused:
            _finish(rt, now, temp)
        rt["learn_at"] = None
        rt["learn_t"] = None
        return
    if rt.get("learn_at") is None:
        rt["learn_at"] = now.isoformat()
        rt["learn_t"] = temp


def _finish(rt: dict, now: datetime, temp: float) -> None:
    start = datetime.fromisoformat(rt["learn_at"])
    minutes = (now - start).total_seconds() / 60
    rise = temp - (rt.get("learn_t") or temp)
    if minutes < MIN_WINDOW_MIN or rise < MIN_RISE:
        return
    observed = max(MIN_RATE, min(MAX_RATE, rise / (minutes / 60)))
    rt["rate"] = round((1 - ALPHA) * rt["rate"] + ALPHA * observed, 3)


def lead_minutes(rate: float, temp: float, target: float, max_min: float) -> float:
    """Vorlaufzeit, um ``target`` zu erreichen."""
    if target <= temp:
        return 0.0
    return min(max_min, (target - temp) / max(rate, MIN_RATE) * 60)
