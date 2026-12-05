"""Wochenplan: Tagesgruppen mit Blöcken (Minuten ab 0:00, Blöcke über Mitternacht).

Modell
------
``schedule`` ist eine Liste von Gruppen ``{"days": [0..6], "blocks": [...]}`` (0 = Montag).
Ein Block ist ``{"start": 0..1439, "end": start+1..start+1440, "level": "nacht|eco|komfort"}``.
``end > 1440`` bedeutet: der Block läuft über Mitternacht und endet am selben Plan zyklisch
(Auflösung gruppenlokal, wie im Handy-Mockup).  Lücken im Plan gelten als Eco.

Dieses Modul kennt kein Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

DAY = 1440
DEFAULT_LEVEL = "eco"


class ScheduleError(ValueError):
    """Ungültiger Plan."""


@dataclass(frozen=True)
class Active:
    level: str
    index: int | None  # Index des Blocks in der Gruppe, None bei Lücke
    until: datetime | None  # Beginn des nächsten Blocks
    next_level: str | None
    group: int | None


def validate_blocks(blocks: list[dict], levels: tuple[str, ...]) -> list[dict]:
    """Prüft Blöcke einer Gruppe, gibt sie nach Start sortiert zurück."""
    out: list[dict] = []
    for b in blocks:
        try:
            start, end, level = int(b["start"]), int(b["end"]), b["level"]
        except (KeyError, TypeError, ValueError) as err:
            raise ScheduleError("Block unvollständig") from err
        if level not in levels:
            raise ScheduleError(f"Unbekannte Stufe {level}")
        if not 0 <= start < DAY:
            raise ScheduleError("Start außerhalb 0:00–23:59")
        if not start < end <= start + DAY:
            raise ScheduleError("Ende muss nach dem Start liegen (max. 24 h)")
        out.append({"start": start, "end": end, "level": level})
    out.sort(key=lambda b: b["start"])
    for cur, nxt in zip(out, out[1:]):
        if nxt["start"] < cur["end"]:
            raise ScheduleError("Blöcke überlappen sich")
    if len(out) > 1 and out[-1]["end"] - DAY > out[0]["start"]:
        raise ScheduleError("Der letzte Block überlappt den ersten")
    return out


def validate_schedule(groups: list[dict], levels: tuple[str, ...]) -> list[dict]:
    """Jeder Wochentag muss in genau einer Gruppe stehen."""
    seen: set[int] = set()
    out = []
    for g in groups:
        days = sorted({int(d) for d in g.get("days", [])})
        if not days or any(d < 0 or d > 6 for d in days):
            raise ScheduleError("Ungültige Tage")
        if seen & set(days):
            raise ScheduleError("Ein Tag steht in mehreren Gruppen")
        seen |= set(days)
        out.append({"days": days, "blocks": validate_blocks(g.get("blocks", []), levels)})
    if seen != set(range(7)):
        raise ScheduleError("Jeder Wochentag braucht eine Gruppe")
    out.sort(key=lambda g: g["days"][0])
    return out


def group_index(schedule: list[dict], weekday: int) -> int | None:
    for i, g in enumerate(schedule):
        if weekday in g["days"]:
            return i
    return None


def day_timeline(blocks: list[dict]) -> list[tuple[int, int, str, bool, int | None]]:
    """Lückenlose Segmente 0..1440: (start, end, level, fortsetzung, blockindex).

    Ein Block über Mitternacht wird geteilt; das Stück nach 0:00 hat ``fortsetzung=True``.
    Lücken werden mit Eco gefüllt.
    """
    segs: list[tuple[int, int, str, bool, int | None]] = []
    for i, b in enumerate(blocks):
        s, e = b["start"], b["end"]
        if e <= DAY:
            segs.append((s, e, b["level"], False, i))
        else:
            segs.append((s, DAY, b["level"], False, i))
            segs.append((0, e - DAY, b["level"], True, i))
    segs.sort(key=lambda x: x[0])
    out: list[tuple[int, int, str, bool, int | None]] = []
    pos = 0
    for s, e, lv, cont, i in segs:
        if s > pos:
            out.append((pos, s, DEFAULT_LEVEL, False, None))
        out.append((s, e, lv, cont, i))
        pos = e
    if pos < DAY:
        out.append((pos, DAY, DEFAULT_LEVEL, False, None))
    return out


def _midnight(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def resolve(schedule: list[dict], now: datetime) -> Active:
    """Wirksame Stufe zum Zeitpunkt ``now`` und Beginn des nächsten Blocks."""
    gi = group_index(schedule, now.weekday())
    if gi is None:
        return Active(DEFAULT_LEVEL, None, None, None, None)
    minute = now.hour * 60 + now.minute + now.second / 60
    seg = _segment_at(day_timeline(schedule[gi]["blocks"]), minute)
    until, next_level = next_change(schedule, now)
    return Active(seg[2], seg[4], until, next_level, gi)


def _segment_at(tl, minute: float):
    for seg in tl:
        if seg[0] <= minute < seg[1]:
            return seg
    return tl[-1]


def next_change(schedule: list[dict], now: datetime) -> tuple[datetime | None, str | None]:
    """Nächster Zeitpunkt, an dem sich die Stufe ändert (Teilung um Mitternacht zählt nicht)."""
    base = _midnight(now)
    minute = now.hour * 60 + now.minute + now.second / 60
    cur_level: str | None = None
    for offset in range(0, 9):
        day = base + timedelta(days=offset)
        gi = group_index(schedule, day.weekday())
        if gi is None:
            continue
        for s, _e, lv, _cont, _i in day_timeline(schedule[gi]["blocks"]):
            if offset == 0 and s <= minute:
                cur_level = lv
                continue
            if cur_level is None:
                cur_level = lv
                continue
            if lv != cur_level:
                return day + timedelta(minutes=s), lv
    return None, None


def day_segments(schedule: list[dict], weekday: int) -> list[tuple[int, int, str, bool, int | None]]:
    gi = group_index(schedule, weekday)
    return day_timeline(schedule[gi]["blocks"]) if gi is not None else []


def default_schedule(blocks: list[dict] | None = None) -> list[dict]:
    """Eine Gruppe Mo–So mit einem Eco-Block über den ganzen Tag."""
    return [{"days": list(range(7)), "blocks": blocks or [{"start": 0, "end": DAY, "level": "eco"}]}]
