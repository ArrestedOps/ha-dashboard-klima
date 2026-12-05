"""Regel-Engine: aus Raumkonfiguration, Messwerten und Laufzeitzustand wird eine Entscheidung.

Reine Funktionen ohne Home Assistant.  ``rt`` ist der veränderliche, speicherbare Laufzeitzustand
eines Raums (JSON-fähig).  Prioritäten (hoch nach niedrig):

1. Betriebsart Aus (Frostschutz)
2. Fenster offen (nach Verzögerung)
3. Kamin brennt (Heizung hält sich zurück)
4. Kühlen (Klimaanlage) – nie gleichzeitig mit Heizen, Kompressorschutz
5. Boost, Handänderung, Stufe bis zur nächsten Schaltung (``level_override``)
6. Plan mit Haus-Plan, Früher Start, Abwesenheit, Tür, Wetter
7. Sommermodus (Heizen aus; Boost/Handänderung gehen vor)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import schedule as sched
from .const import (
    BOOST_MINUTES,
    BOOST_TEMP,
    FROST_TEMP,
    ST_COOL,
    ST_HEAT,
    ST_IDLE,
    ST_KAMIN,
    ST_OFF,
    ST_SUMMER,
    ST_WINDOW,
)
from .learning import lead_minutes
from .model import has_ac, has_kamin
from .sources import choose_source

KAMIN_HOLD_K = 3.0
HEAT_EPS = 0.2
HELP_ON_K = 2.0
HELP_OFF_K = 1.0
VALVE_PHASE_MIN = 5


@dataclass
class Inputs:
    now: datetime
    room_temp: float | None = None
    sensor_failed: bool = False
    humidity: float | None = None
    window_open_s: float | None = None  # Sekunden seit dem Öffnen, None = zu
    door_open_s: float | None = None
    fireplace: bool = False
    away: bool = False
    preheat: bool = False
    outdoor: float | None = None
    summer: bool = False
    sunny: bool = False
    device_warnings: list[str] = field(default_factory=list)


@dataclass
class Decision:
    state: str = ST_IDLE
    level: str = "eco"  # nacht|eco|komfort|kuehl|frost|boost|manuell
    target: float = FROST_TEMP  # gewünschte Raumtemperatur (Anzeige „Soll“)
    rad_target: float = FROST_TEMP  # Soll für die Heizkörper (vor Sensor-Korrektur)
    rad_heat: bool = False
    ac_mode: str = "off"  # off|heat|cool
    ac_target: float | None = None
    source_now: str | None = None  # heizkoerper|klima|beide
    heating: bool = False
    cooling: bool = False
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    until: datetime | None = None  # Ende von Boost/Handänderung
    next_at: datetime | None = None
    next_level: str | None = None
    learning_paused: bool = False
    valve: str | None = None  # open|close (Ventilpflege)
    expire_manual: bool = False
    source_available: bool = True


def _p(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def new_runtime() -> dict[str, Any]:
    return {
        "override": None,
        "boost_until": None,
        "level_override": None,
        "cooling": False,
        "ac_mode": None,
        "ac_changed": None,
        "source": None,
        "help": False,
        "rate": 1.0,
        "valve": {"phase": None, "since": None, "last_done": None},
    }


# --- Befehle (verändern nur den Laufzeitzustand) ----------------------------------------------
def hand_until(room: dict, now: datetime) -> datetime | None:
    """Ende einer Handänderung nach der Regel „Handänderung“."""
    rule = room["rules"]["hand"]
    if not rule["enabled"] or rule["mode"] == "permanent":
        return None
    if rule["mode"] == "timer":
        return now + timedelta(minutes=rule["timer_min"])
    return sched.resolve(room["schedule"], now).until


def set_override(room: dict, rt: dict, target: float, now: datetime) -> None:
    until = hand_until(room, now)
    rt["override"] = {"target": round(float(target) * 2) / 2, "until": until.isoformat() if until else None}
    rt["boost_until"] = None
    rt["level_override"] = None


def switch_end(room: dict, now: datetime) -> datetime:
    """Nächste Schaltung im aktiven Plan (nächster Stufenwechsel); ohne Wechsel Mitternacht."""
    until = sched.resolve(room["schedule"], now).until
    return until or (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))


def set_level_override(room: dict, rt: dict, level: str, until: datetime) -> None:
    """Stufe bis ``until`` festhalten (löst Handänderung und Boost ab)."""
    rt["level_override"] = {"level": level, "until": until.isoformat(), "plan": room.get("active_plan")}
    rt["override"] = None
    rt["boost_until"] = None


def clear_level_override(rt: dict) -> None:
    rt["level_override"] = None


def clear_override(rt: dict) -> None:
    rt["override"] = None


def start_boost(rt: dict, now: datetime) -> None:
    rt["boost_until"] = (now + timedelta(minutes=BOOST_MINUTES)).isoformat()
    rt["level_override"] = None


def stop_boost(rt: dict) -> None:
    rt["boost_until"] = None


# --- Hilfsfunktionen ----------------------------------------------------------------------------
def summer_next(prev: bool, mean24: float | None, threshold: float, hysteresis: float) -> bool:
    """Sommermodus mit Hysterese: an über ``threshold``, aus unter ``threshold - hysteresis``."""
    if mean24 is None:
        return prev
    if prev:
        return not mean24 < threshold - hysteresis
    return mean24 > threshold


def valve_step(rt: dict, now: datetime, rule: dict, summer: bool) -> str | None:
    """Ventilpflege: Phase ``open`` → ``close`` → fertig, einmal pro Woche im Sommer."""
    v = rt.setdefault("valve", {"phase": None, "since": None, "last_done": None})
    if not rule["enabled"] or not summer:
        v["phase"] = None
        return None
    phase = v.get("phase")
    since = _p(v.get("since"))
    if phase is None:
        last = _p(v.get("last_done"))
        due = now.weekday() == rule["weekday"] and now.hour >= rule["hour"] and (last is None or now - last > timedelta(days=6))
        if not due:
            return None
        v.update(phase="open", since=now.isoformat())
        return "open"
    if since and now - since >= timedelta(minutes=VALVE_PHASE_MIN):
        if phase == "open":
            v.update(phase="close", since=now.isoformat())
            return "close"
        v.update(phase=None, since=None, last_done=now.isoformat())
        return None
    return phase


def _hold_ac(rt: dict, now: datetime, wanted: str, protect_min: float) -> tuple[str, bool]:
    """Kompressorschutz: Modus frühestens ``protect_min`` Minuten nach dem letzten Wechsel ändern."""
    last_mode = rt.get("ac_mode")
    changed = _p(rt.get("ac_changed"))
    if last_mode is not None and wanted != last_mode and changed and now - changed < timedelta(minutes=protect_min):
        return last_mode, True
    if wanted != last_mode:
        rt["ac_mode"] = wanted
        # Beim ersten Befehl nach dem Start ist die Ruhezeit unbekannt: nur ein Einschalten zählt
        rt["ac_changed"] = None if last_mode is None and wanted == "off" else now.isoformat()
    return wanted, False


# --- Entscheidung ------------------------------------------------------------------------------
def decide(room: dict, house: dict, inp: Inputs, rt: dict) -> Decision:
    now = inp.now
    rules = room["rules"]
    levels = room["levels"]
    ac = has_ac(room)
    d = Decision()
    temp = inp.room_temp

    # Ablauf von Boost und Handänderung
    boost_until = _p(rt.get("boost_until"))
    if boost_until and now >= boost_until:
        rt["boost_until"] = None
        boost_until = None
    ov = rt.get("override")
    if ov and ov.get("until") and now >= _p(ov["until"]):
        rt["override"] = None
        ov = None
        if room["mode"] == "manual":
            d.expire_manual = True

    lo = rt.get("level_override")
    if lo and (now >= _p(lo["until"]) or lo.get("plan") != room.get("active_plan") or lo["level"] not in levels):
        rt["level_override"] = lo = None  # abgelaufen, anderer Plan oder Stufe gibt es nicht mehr

    active = sched.resolve(room["schedule"], now)
    d.next_at, d.next_level = active.until, active.next_level
    d.warnings = list(inp.device_warnings)
    if inp.sensor_failed:
        d.warnings.append("sensor")
    if rules["warn"]["enabled"] and inp.humidity is not None and inp.humidity > rules["warn"]["humidity"]:
        d.warnings.append("humidity")

    mode = room["mode"]
    window = bool(rules["fenster"]["enabled"] and inp.window_open_s is not None and inp.window_open_s >= rules["fenster"]["delay_min"] * 60)
    kamin = bool(has_kamin(room) and rules["kamin"]["enabled"] and inp.fireplace)
    summer = bool(rules["sommer"]["enabled"] and inp.summer)
    boost = bool(boost_until and mode != "off")
    manual = bool(ov and mode != "off")
    d.learning_paused = window or kamin
    d.valve = valve_step(rt, now, rules["pflege"], summer)

    # --- gewünschte Raumtemperatur -------------------------------------------------------------
    level = active.level
    reasons = d.reasons
    if mode == "off":
        d.level, d.target = "frost", FROST_TEMP
    elif boost:
        d.level, d.target, d.until = "boost", BOOST_TEMP, boost_until
        reasons.append("boost")
    elif manual:
        d.level, d.target = "manuell", ov["target"]
        d.until = _p(ov.get("until"))
        reasons.append("manual")
    elif lo and mode != "off":
        level = lo["level"]
        d.level, d.target, d.until = level, levels[level], _p(lo["until"])
        reasons.append("level")
    else:
        target = levels[level]
        plan = house.get("plan", "normal")
        if plan == "urlaub" and not _vacation_over(house, now):
            level, target = "eco", min(target, levels["eco"])
            reasons.append("urlaub")
        elif plan == "home" and room.get("homeoffice") and now.weekday() < 5 and house.get("homeoffice_from", 480) <= now.hour * 60 + now.minute < house.get("homeoffice_to", 1020) and level in ("nacht", "eco"):
            level, target = "komfort", levels["komfort"]
            reasons.append("homeoffice")
        weg = rules["weg"]
        away = bool(weg["enabled"] and inp.away and not inp.preheat)
        if away:
            target = min(target, levels["eco"])
            reasons.append("away")
        door = bool(rules["tuer"]["enabled"] and inp.door_open_s is not None and inp.door_open_s >= rules["tuer"]["delay_min"] * 60)
        if door:
            target = min(target, levels["eco"])
            reasons.append("door")
        if rules["wetter"]["enabled"] and inp.sunny and level == "komfort" and not away:
            target = max(levels["eco"], target - rules["wetter"]["reduce_k"])
            reasons.append("sun")
        # Früher Start: kommenden wärmeren Block rechtzeitig beginnen
        start = rules["start"]
        if start["enabled"] and not away and not door and not window and not kamin and not summer and plan != "urlaub" and temp is not None and active.until and active.next_level in ("nacht", "eco", "komfort"):
            nxt = levels[active.next_level]
            if nxt > target:
                lead = lead_minutes(rt.get("rate", 1.0), temp, nxt, start["max_min"])
                if lead > 0 and active.until - now <= timedelta(minutes=lead):
                    target, level = nxt, active.next_level
                    reasons.append("preheat")
        d.level, d.target = level, round(target, 2)

    heat_target = d.target
    suppress_heat = mode == "off" or window or kamin or (summer and not boost and not manual)

    # --- Kühlen --------------------------------------------------------------------------------
    cool_rule = rules["kuehlen"]
    cooling_wanted = False
    if ac and cool_rule["enabled"] and mode != "off" and not window and temp is not None:
        demand = heat_target - temp > HEAT_EPS + 0.1 and not suppress_heat
        if rt.get("cooling"):
            rt["cooling"] = temp > levels["kuehl"] and not demand
        else:
            rt["cooling"] = temp >= cool_rule["from_temp"] and not demand
        cooling_wanted = bool(rt["cooling"])
    else:
        rt["cooling"] = False

    # --- Quelle und Ausgaben -----------------------------------------------------------------
    rad_heat, ac_wanted, ac_target = False, "off", None
    if cooling_wanted:
        ac_wanted, ac_target = "cool", levels["kuehl"]
    elif not suppress_heat:
        deficit = heat_target - temp if temp is not None else 0.0
        help_on = bool(boost) or (deficit > HELP_ON_K) or (rt.get("help") and deficit > HELP_OFF_K)
        rt["help"] = help_on
        if ac:
            src = room["source"]
            if src == "auto":
                ch = choose_source(house, inp.outdoor, rt.get("source"))
                rt["source"] = ch.source
                d.source_available = ch.available
                src = ch.source
            if src == "klima":
                ac_wanted, ac_target = "heat", heat_target
                rad_heat = help_on
            else:
                rad_heat = True
                if help_on:
                    ac_wanted, ac_target = "heat", heat_target
        else:
            rad_heat = True

    # Kompressorschutz
    if ac:
        final_ac, held = _hold_ac(rt, now, ac_wanted, cool_rule["protect_min"])
        if held:
            reasons.append("protect")
            ac_wanted = final_ac
            ac_target = (levels["kuehl"] if final_ac == "cool" else heat_target) if final_ac != "off" else None
        if ac_wanted == "cool":
            rad_heat = False  # nie gleichzeitig kühlen und heizen
        cooling_wanted = ac_wanted == "cool"
    d.ac_mode, d.ac_target = ac_wanted, ac_target
    d.rad_heat = rad_heat
    d.rad_target = max(FROST_TEMP, heat_target) if rad_heat else FROST_TEMP
    if kamin and mode != "off":
        d.rad_target = max(FROST_TEMP, min(heat_target, levels["eco"]) - KAMIN_HOLD_K)
        d.rad_heat = False
        d.ac_mode, d.ac_target = "off", None
    d.cooling = cooling_wanted

    # --- Zustand -------------------------------------------------------------------------------
    demand = temp is None or heat_target - temp > HEAT_EPS
    if mode == "off":
        d.state = ST_OFF
    elif window:
        d.state = ST_WINDOW
    elif kamin:
        d.state = ST_KAMIN
    elif cooling_wanted:
        d.state = ST_COOL
    elif suppress_heat:
        d.state = ST_SUMMER
    elif demand and (d.rad_heat or d.ac_mode == "heat"):
        d.state = ST_HEAT
    else:
        d.state = ST_IDLE
    d.heating = d.state == ST_HEAT
    if d.heating and ac:
        d.source_now = "beide" if d.rad_heat and d.ac_mode == "heat" else ("klima" if d.ac_mode == "heat" else "heizkoerper")
    elif d.heating:
        d.source_now = "heizkoerper"
    return d


def _vacation_over(house: dict, now: datetime) -> bool:
    """Am Rückreisetag (und danach) gilt wieder der normale Plan, damit vorgeheizt wird."""
    until = house.get("vacation_until")
    return bool(until and now.date().isoformat() >= until)
