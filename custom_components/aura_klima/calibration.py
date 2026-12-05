"""Regelung nach Raumsensor: Zielwert-Korrektur am Thermostat („target temperature based“)."""

from __future__ import annotations

from dataclasses import dataclass

from .const import FROST_TEMP

MAX_CORRECTION = 3.0


@dataclass
class TrvInfo:
    entity_id: str
    internal_temp: float | None
    offset: float = 0.0
    min_temp: float = 5.0
    max_temp: float = 30.0
    step: float = 0.5


def round_step(value: float, step: float) -> float:
    step = step or 0.5
    return round(round(value / step) * step, 2)


def room_temperature(sensor: float | None, trvs: list[TrvInfo]) -> tuple[float | None, bool]:
    """Raumtemperatur und Flag, ob der Sensor ausgefallen ist (Fallback: Mittel der Thermostat-Fühler)."""
    if sensor is not None:
        return sensor, False
    temps = [t.internal_temp for t in trvs if t.internal_temp is not None]
    return (sum(temps) / len(temps) if temps else None), True


def trv_setpoint(desired: float, room_temp: float | None, trv: TrvInfo, *, correct: bool = True) -> float:
    """Sollwert für ein Thermostat.

    Der Fühler im Thermostat misst am Heizkörper meist zu warm.  Damit der Raum (Sensor) den
    gewünschten Wert erreicht, wird das Ziel um die Differenz Fühler − Raumsensor verschoben.
    Frostschutz wird nie verschoben.
    """
    if desired <= FROST_TEMP:
        target = FROST_TEMP
    else:
        corr = 0.0
        if correct and room_temp is not None and trv.internal_temp is not None:
            corr = max(-MAX_CORRECTION, min(MAX_CORRECTION, trv.internal_temp - room_temp))
        target = desired + corr + trv.offset
    target = max(trv.min_temp, min(trv.max_temp, target))
    return round_step(max(target, min(FROST_TEMP, trv.max_temp)), trv.step)
