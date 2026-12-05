"""Datenmodell: Haus und Räume (Standardwerte, Vorlagen, Validierung).

Reine Dictionaries, damit Storage, WebSocket und Oberfläche dasselbe JSON sprechen.
"""

from __future__ import annotations

import copy
import re
from typing import Any

import voluptuous as vol

from .const import (
    DEFAULT_COP_CURVE,
    HEATING_SYSTEMS,
    HOUSE_PLANS,
    LEVELS,
    MODES,
    SOURCES,
)
from .schedule import ScheduleError, default_schedule, validate_schedule


class ModelError(ValueError):
    """Ungültige Eingabe."""


_EID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


def _eid(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, str) and _EID_RE.match(value):
        return value
    raise vol.Invalid(f"Ungültige Entität: {value}")


def _num(lo: float, hi: float):
    return vol.All(vol.Coerce(float), vol.Range(min=lo, max=hi))


def _opt_num(lo: float, hi: float):
    return vol.Any(None, "", vol.All(vol.Coerce(float), vol.Range(min=lo, max=hi)))


def _clean_opt(v: Any) -> float | None:
    return None if v in (None, "") else float(v)


DEFAULT_FLOORS = ["Dachgeschoss", "1. Obergeschoss", "Erdgeschoss", "Keller"]

DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "fenster": {"enabled": True, "delay_min": 2},
    "tuer": {"enabled": True, "delay_min": 10},
    "kamin": {"enabled": True, "threshold": 45.0},
    "weg": {"enabled": True, "away_km": 2.0, "preheat_km": 5.0},
    "start": {"enabled": True, "max_min": 120},
    "wetter": {"enabled": True, "reduce_k": 0.5},
    "hand": {"enabled": True, "mode": "block", "timer_min": 120},
    "sommer": {"enabled": True, "threshold": 16.0, "hysteresis": 1.0},
    "kuehlen": {"enabled": True, "from_temp": 25.5, "protect_min": 4},
    "pflege": {"enabled": True, "weekday": 4, "hour": 10},
    "warn": {"enabled": True, "humidity": 65, "battery": 15},
}

_RULE_SCHEMAS: dict[str, dict] = {
    "fenster": {"delay_min": _num(0, 60)},
    "tuer": {"delay_min": _num(0, 120)},
    "kamin": {"threshold": _num(20, 200)},
    "weg": {"away_km": _num(0.1, 100), "preheat_km": _num(0.1, 200)},
    "start": {"max_min": _num(0, 480)},
    "wetter": {"reduce_k": _num(0, 5)},
    "hand": {"mode": vol.In(("block", "timer", "permanent")), "timer_min": _num(5, 1440)},
    "sommer": {"threshold": _num(5, 30), "hysteresis": _num(0, 5)},
    "kuehlen": {"from_temp": _num(20, 35), "protect_min": _num(0, 30)},
    "pflege": {"weekday": vol.All(vol.Coerce(int), vol.Range(min=0, max=6)), "hour": vol.All(vol.Coerce(int), vol.Range(min=0, max=23))},
    "warn": {"humidity": _num(30, 100), "battery": _num(0, 100)},
}

# Vorlagen für neue Räume: Stufen + Plan (Stunden → Minuten)
_h = lambda a, b, lv: {"start": int(a * 60), "end": int(b * 60), "level": lv}  # noqa: E731

TEMPLATES: dict[str, dict[str, Any]] = {
    "wohnraum": {
        "levels": {"nacht": 17.0, "eco": 18.0, "komfort": 21.0, "kuehl": 24.0},
        "schedule": [
            {"days": [0, 1, 2, 3, 4], "blocks": [_h(6, 8.5, "komfort"), _h(8.5, 16, "eco"), _h(16, 22.5, "komfort"), _h(22.5, 30, "nacht")]},
            {"days": [5, 6], "blocks": [_h(7.5, 12, "komfort"), _h(12, 15, "eco"), _h(15, 23, "komfort"), _h(23, 31.5, "nacht")]},
        ],
    },
    "bad": {
        "levels": {"nacht": 18.0, "eco": 19.0, "komfort": 23.0, "kuehl": 26.0},
        "schedule": [
            {"days": [0, 1, 2, 3, 4], "blocks": [_h(5.5, 7.5, "komfort"), _h(7.5, 18, "eco"), _h(18, 21.5, "komfort"), _h(21.5, 29.5, "nacht")]},
            {"days": [5, 6], "blocks": [_h(7, 10, "komfort"), _h(10, 18, "eco"), _h(18, 21.5, "komfort"), _h(21.5, 31, "nacht")]},
        ],
    },
    "schlafraum": {
        "levels": {"nacht": 16.5, "eco": 16.0, "komfort": 18.5, "kuehl": 22.0},
        "schedule": [
            {"days": [0, 1, 2, 3, 4], "blocks": [_h(6, 7, "komfort"), _h(7, 21, "eco"), _h(21, 22.5, "komfort"), _h(22.5, 30, "nacht")]},
            {"days": [5, 6], "blocks": [_h(8, 9.5, "komfort"), _h(9.5, 21, "eco"), _h(21, 23, "komfort"), _h(23, 32, "nacht")]},
        ],
    },
    "keller": {
        "levels": {"nacht": 15.0, "eco": 15.0, "komfort": 19.0, "kuehl": 25.0},
        "schedule": [
            {"days": [0, 1, 2, 3, 4], "blocks": [_h(17, 22, "komfort"), _h(22, 41, "eco")]},
            {"days": [5, 6], "blocks": [_h(10, 22, "komfort"), _h(22, 34, "eco")]},
        ],
    },
}


def default_house() -> dict[str, Any]:
    return {
        "plan": "normal",
        "vacation_until": None,
        "heating_system": "unknown",
        "prices": {"electricity": None, "fuel": None, "efficiency": None},
        "ac_cop_curve": copy.deepcopy(DEFAULT_COP_CURVE),
        "heartbeat_url": "",
        "heartbeat_minutes": 5,
        "persons": [],
        "distance_entity": None,
        "home_zone": "zone.home",
        "weather_entity": None,
        "outdoor_entity": None,
        "tado_mirror": False,
        "tado_service": "tado_ce.set_schedule",
        "floors": list(DEFAULT_FLOORS),
        "homeoffice_from": 480,
        "homeoffice_to": 1020,
    }


def default_room(name: str, floor: str = "", template: str = "wohnraum", room_id: str = "") -> dict[str, Any]:
    tpl = TEMPLATES.get(template, TEMPLATES["wohnraum"])
    return {
        "id": room_id,
        "name": name,
        "floor": floor,
        "homeoffice": False,
        "levels": dict(tpl["levels"]),
        "schedule": copy.deepcopy(tpl["schedule"]),
        "mode": "auto",
        "source": "heizkoerper",
        "rules": copy.deepcopy(DEFAULT_RULES),
        "devices": {
            "thermostats": [],
            "sensor": None,
            "humidity": None,
            "windows": [],
            "doors": [],
            "ac": None,
            "fireplace_sensor": None,
            "fireplace_switch": None,
        },
    }


_HOUSE_SCHEMA = vol.Schema(
    {
        vol.Optional("plan"): vol.In(HOUSE_PLANS),
        vol.Optional("vacation_until"): vol.Any(None, "", vol.Match(r"^\d{4}-\d{2}-\d{2}$")),
        vol.Optional("heating_system"): vol.In(HEATING_SYSTEMS),
        vol.Optional("prices"): vol.Schema(
            {
                vol.Optional("electricity"): _opt_num(0, 10),
                vol.Optional("fuel"): _opt_num(0, 10),
                vol.Optional("efficiency"): _opt_num(0.1, 10),
            },
            extra=vol.REMOVE_EXTRA,
        ),
        vol.Optional("ac_cop_curve"): vol.All([vol.ExactSequence([vol.Coerce(float), _num(0.5, 12)])], vol.Length(min=2)),
        vol.Optional("heartbeat_url"): vol.Any("", vol.Match(r"^https?://\S+$")),
        vol.Optional("heartbeat_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
        vol.Optional("persons"): [_eid],
        vol.Optional("distance_entity"): _eid,
        vol.Optional("home_zone"): _eid,
        vol.Optional("weather_entity"): _eid,
        vol.Optional("outdoor_entity"): _eid,
        vol.Optional("tado_mirror"): bool,
        vol.Optional("tado_service"): vol.Match(r"^[a-z0-9_]+\.[a-z0-9_]+$"),
        vol.Optional("floors"): [vol.All(str, vol.Length(min=1, max=40))],
        vol.Optional("homeoffice_from"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1439)),
        vol.Optional("homeoffice_to"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
    },
    extra=vol.REMOVE_EXTRA,
)

_TRV = vol.Schema(
    {
        vol.Required("entity_id"): vol.All(str, _eid),
        vol.Optional("offset", default=0.0): _num(-5, 5),
        vol.Optional("max_open"): _opt_num(0, 100),
        vol.Optional("child_lock"): _eid,
        vol.Optional("display_flip"): _eid,
        vol.Optional("battery"): _eid,
        vol.Optional("tado"): bool,
    },
    extra=vol.REMOVE_EXTRA,
)

_DEVICES = vol.Schema(
    {
        vol.Optional("thermostats"): [_TRV],
        vol.Optional("sensor"): _eid,
        vol.Optional("humidity"): _eid,
        vol.Optional("windows"): [vol.All(str, _eid)],
        vol.Optional("doors"): [vol.All(str, _eid)],
        vol.Optional("ac"): _eid,
        vol.Optional("fireplace_sensor"): _eid,
        vol.Optional("fireplace_switch"): _eid,
    },
    extra=vol.REMOVE_EXTRA,
)

_ROOM_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): str,
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=60)),
        vol.Optional("floor"): vol.All(str, vol.Length(max=40)),
        vol.Optional("homeoffice"): bool,
        vol.Optional("levels"): vol.Schema({vol.Optional(k): _num(7, 30) for k in LEVELS}, extra=vol.REMOVE_EXTRA),
        vol.Optional("schedule"): list,
        vol.Optional("mode"): vol.In(MODES),
        vol.Optional("source"): vol.In(SOURCES),
        vol.Optional("rules"): dict,
        vol.Optional("devices"): _DEVICES,
    },
    extra=vol.REMOVE_EXTRA,
)


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def normalize_house(raw: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        clean = _HOUSE_SCHEMA(raw)
    except vol.Invalid as err:
        raise ModelError(str(err)) from err
    base = current or default_house()
    out = _deep_merge(base, clean)
    for k in ("electricity", "fuel", "efficiency"):
        out["prices"][k] = _clean_opt(out["prices"].get(k))
    out["vacation_until"] = out.get("vacation_until") or None
    for k in ("distance_entity", "weather_entity", "outdoor_entity"):
        out[k] = out.get(k) or None
    if "ac_cop_curve" in clean:
        out["ac_cop_curve"] = [[float(t), float(c)] for t, c in clean["ac_cop_curve"]]
    return out


def normalize_rules(raw: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    out = _deep_merge(DEFAULT_RULES, current or {})
    for name, params in raw.items():
        if name not in DEFAULT_RULES or not isinstance(params, dict):
            continue
        schema = vol.Schema(
            {vol.Optional("enabled"): bool, **{vol.Optional(k): v for k, v in _RULE_SCHEMAS.get(name, {}).items()}},
            extra=vol.REMOVE_EXTRA,
        )
        try:
            out[name].update(schema(params))
        except vol.Invalid as err:
            raise ModelError(f"Regel {name}: {err}") from err
    return out


def normalize_room(raw: dict[str, Any], current: dict[str, Any] | None = None, template: str = "wohnraum") -> dict[str, Any]:
    """Prüft und ergänzt einen Raum.  ``current`` ist der bisherige Stand (Teil-Updates möglich)."""
    try:
        clean = _ROOM_SCHEMA({**({"name": current["name"]} if current else {}), **raw})
    except vol.Invalid as err:
        raise ModelError(str(err)) from err
    base = current or default_room(clean["name"], clean.get("floor", ""), template, clean.get("id", ""))
    out = copy.deepcopy(base)
    for key in ("name", "floor", "homeoffice", "mode", "source"):
        if key in clean:
            out[key] = clean[key]
    if "levels" in clean:
        out["levels"].update(clean["levels"])
    if "rules" in clean:
        out["rules"] = normalize_rules(clean["rules"], out["rules"])
    if "devices" in clean:
        dev = clean["devices"]
        for key, val in dev.items():
            if key == "thermostats":
                out["devices"]["thermostats"] = [
                    {"offset": 0.0, "max_open": None, "child_lock": None, "display_flip": None, "battery": None, **t, "tado": t.get("tado", "tado" in t["entity_id"])}
                    for t in val
                ]
            else:
                out["devices"][key] = val
        if out["devices"]["ac"] and out["devices"]["ac"] in [t["entity_id"] for t in out["devices"]["thermostats"]]:
            raise ModelError("Die Klimaanlage darf nicht gleichzeitig Thermostat sein")
    if "schedule" in clean:
        try:
            out["schedule"] = validate_schedule(clean["schedule"], LEVELS)
        except ScheduleError as err:
            raise ModelError(str(err)) from err
    if not out.get("schedule"):
        out["schedule"] = default_schedule()
    return out


def room_id_for(name: str, taken: set[str]) -> str:
    from homeassistant.util import slugify

    base = slugify(name) or "raum"
    cand, n = base, 2
    while cand in taken:
        cand, n = f"{base}_{n}", n + 1
    return cand


def has_ac(room: dict) -> bool:
    return bool(room["devices"].get("ac"))


def has_kamin(room: dict) -> bool:
    d = room["devices"]
    return bool(d.get("fireplace_sensor") or d.get("fireplace_switch"))
