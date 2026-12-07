"""Datenmodell: Haus und Räume (Standardwerte, Vorlagen, Validierung).

Reine Dictionaries, damit Storage, WebSocket und Oberfläche dasselbe JSON sprechen.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

import voluptuous as vol

from .const import (
    DEFAULT_COP_CURVE,
    HEATING_SYSTEMS,
    HOUSE_PLANS,
    LEVELS,
    MODES,
    PERM_LEVELS,
    PERM_MODES,
    ROOM_SORTS,
    SOURCES,
)
from .schedule import ScheduleError, default_schedule, validate_schedule


_LOGGER = logging.getLogger(__name__)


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


# --- Rechte ------------------------------------------------------------------------------------------
# Zwei Stufen: ``operate`` (Bedienen: Temperatur, Modus, Zeitplan wählen, Gute Nacht/Morgen, Haus-Plan) und ``configure``
# (Einrichten: Räume, Zeitpläne, Haus-Einstellungen).  Je Stufe ``mode`` all | admins | users (+ ``users`` = HA-Benutzer-IDs).
# Administratoren dürfen immer.  Die Rechte selbst ändert nur ``aura_klima/save_permissions`` (Administrator).
def default_permissions() -> dict[str, Any]:
    return {level: {"mode": "all", "users": []} for level in PERM_LEVELS}


_PERM_LEVEL_SCHEMA = vol.Schema(
    {vol.Required("mode"): vol.In(PERM_MODES), vol.Optional("users"): [vol.All(str, vol.Length(min=1, max=64))]},
    extra=vol.REMOVE_EXTRA,
)
_PERM_SCHEMA = vol.Schema({vol.Optional(level): _PERM_LEVEL_SCHEMA for level in PERM_LEVELS}, extra=vol.REMOVE_EXTRA)


def normalize_permissions(raw: Any, current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Prüft Rechte (Teil-Updates je Stufe möglich) und liefert den neuen Stand; wirft ``ModelError``."""
    try:
        clean = _PERM_SCHEMA(raw)
    except vol.Invalid as err:
        raise ModelError(f"Ungültige Rechte: {err}") from err
    out = {**default_permissions(), **copy.deepcopy(current or {})}
    for level, rule in clean.items():
        users = list(dict.fromkeys(rule["users"])) if "users" in rule else list(out[level].get("users", []))
        out[level] = {"mode": rule["mode"], "users": users}
    return out


def sanitize_permissions(raw: Any) -> dict[str, Any]:
    """Wie ``normalize_permissions``, aber tolerant (Laden, Migration): Fehlendes oder Kaputtes wird zum Standard „alle“."""
    out = default_permissions()
    if not isinstance(raw, dict):
        return out
    for level in PERM_LEVELS:
        try:
            out = normalize_permissions({level: raw[level]}, out) if level in raw else out
        except ModelError:
            out[level] = {"mode": "all", "users": []}
    return out


def has_permission(perms: dict[str, Any] | None, level: str, user_id: str | None, is_admin: bool) -> bool:
    """Darf dieser Benutzer die Stufe nutzen?  Administratoren immer; sonst nach ``mode``."""
    if is_admin:
        return True
    rule = (perms or {}).get(level) or default_permissions()[level]
    mode = rule.get("mode", "all")
    if mode == "all":
        return True
    return mode == "users" and user_id is not None and user_id in rule.get("users", [])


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
        "room_sort": "floor",
        "room_order": [],
        "good_night_rooms": None,  # None = alle Räume
        "good_morning_rooms": None,
        "permissions": default_permissions(),
    }


DEFAULT_PLAN_ID = "standard"
DEFAULT_PLAN_NAME = "Standard"
PLAN_NAME_MAX = 40


def default_room(name: str, floor: str = "", template: str = "wohnraum", room_id: str = "") -> dict[str, Any]:
    tpl = TEMPLATES.get(template, TEMPLATES["wohnraum"])
    return {
        "id": room_id,
        "name": name,
        "floor": floor,
        "homeoffice": False,
        "plans": [{"id": DEFAULT_PLAN_ID, "name": DEFAULT_PLAN_NAME, "levels": dict(tpl["levels"]), "schedule": copy.deepcopy(tpl["schedule"])}],
        "active_plan": DEFAULT_PLAN_ID,
        # Spiegel des aktiven Plans (Engine und alte Clients lesen diese Felder)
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
        vol.Optional("room_sort"): vol.In(ROOM_SORTS),
        vol.Optional("room_order"): [vol.All(str, vol.Length(min=1, max=80))],
        vol.Optional("good_night_rooms"): vol.Any(None, [vol.All(str, vol.Length(min=1, max=80))]),
        vol.Optional("good_morning_rooms"): vol.Any(None, [vol.All(str, vol.Length(min=1, max=80))]),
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
    ensure_plans(out)
    plan = active_plan(out)
    for key in ("name", "floor", "homeoffice", "mode", "source"):
        if key in clean:
            out[key] = clean[key]
    if "levels" in clean:  # bearbeitet den aktiven Plan (Abwärtskompatibilität)
        plan["levels"].update(clean["levels"])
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
            plan["schedule"] = validate_schedule(clean["schedule"], LEVELS)
        except ScheduleError as err:
            raise ModelError(str(err)) from err
    if not plan.get("schedule"):
        plan["schedule"] = default_schedule()
    sync_mirror(out)
    return out


# --- Zeitpläne --------------------------------------------------------------------------------------
def active_plan(room: dict[str, Any]) -> dict[str, Any]:
    """Der aktive Plan eines Raums (Raum muss ``plans`` haben, siehe ``ensure_plans``)."""
    for plan in room["plans"]:
        if plan["id"] == room.get("active_plan"):
            return plan
    return room["plans"][0]


def find_plan(room: dict[str, Any], plan_id: str) -> dict[str, Any]:
    for plan in room["plans"]:
        if plan["id"] == plan_id:
            return plan
    raise ModelError(f"Unbekannter Plan: {plan_id}")


def plan_by_name_or_id(room: dict[str, Any], ref: str) -> dict[str, Any]:
    """Plan nach ID oder (ohne Groß-/Kleinschreibung) nach Name."""
    for plan in room["plans"]:
        if plan["id"] == ref:
            return plan
    low = str(ref).strip().casefold()
    for plan in room["plans"]:
        if plan["name"].casefold() == low:
            return plan
    raise ModelError(f"Unbekannter Plan: {ref}")


def sync_mirror(room: dict[str, Any]) -> None:
    """``levels``/``schedule`` des Raums = Kopie des aktiven Plans."""
    plan = active_plan(room)
    room["active_plan"] = plan["id"]
    room["levels"] = copy.deepcopy(plan["levels"])
    room["schedule"] = copy.deepcopy(plan["schedule"])


def ensure_plans(room: dict[str, Any]) -> bool:
    """Migration/Reparatur: Raum ohne ``plans`` bekommt den Plan „Standard“ aus ``levels``/``schedule``.

    Idempotent.  Gibt ``True`` zurück, wenn etwas geändert wurde.
    """
    changed = False
    if not room.get("plans"):
        levels = {**TEMPLATES["wohnraum"]["levels"], **(room.get("levels") or {})}
        schedule = room.get("schedule") or default_schedule()
        room["plans"] = [{"id": DEFAULT_PLAN_ID, "name": DEFAULT_PLAN_NAME, "levels": levels, "schedule": copy.deepcopy(schedule)}]
        room["active_plan"] = DEFAULT_PLAN_ID
        changed = True
    if room.get("active_plan") not in {p["id"] for p in room["plans"]}:
        room["active_plan"] = room["plans"][0]["id"]
        changed = True
    mirror = (room.get("levels"), room.get("schedule"))
    sync_mirror(room)
    return changed or mirror != (room["levels"], room["schedule"])


def clean_plan_name(name: Any, room: dict[str, Any], own_id: str | None = None) -> str:
    """Prüft einen Plannamen: 1–40 Zeichen, je Raum eindeutig."""
    if not isinstance(name, str) or not name.strip():
        raise ModelError("Der Plan braucht einen Namen")
    name = " ".join(name.split())
    if len(name) > PLAN_NAME_MAX:
        raise ModelError(f"Der Name darf höchstens {PLAN_NAME_MAX} Zeichen haben")
    if any(p["id"] != own_id and p["name"].casefold() == name.casefold() for p in room["plans"]):
        raise ModelError(f"Es gibt schon einen Plan „{name}“")
    return name


def unique_plan_name(base: str, room: dict[str, Any]) -> str:
    taken = {p["name"].casefold() for p in room["plans"]}
    cand, n = base, 2
    while cand.casefold() in taken:
        cand, n = f"{base} {n}", n + 1
    return cand


def plan_id_for(name: str, taken: set[str]) -> str:
    from homeassistant.util import slugify

    base = slugify(name) or "plan"
    cand, n = base, 2
    while cand in taken:
        cand, n = f"{base}_{n}", n + 1
    return cand


def normalize_plan_content(levels: Any, schedule: Any, base: dict[str, Any]) -> tuple[dict[str, float], list[dict]]:
    """Stufen (Teil-Update auf ``base``) und Wochenplan prüfen."""
    out_levels = dict(base["levels"])
    if levels is not None:
        try:
            clean = vol.Schema({vol.Optional(k): _num(7, 30) for k in LEVELS}, extra=vol.REMOVE_EXTRA)(levels)
        except vol.Invalid as err:
            raise ModelError(str(err)) from err
        out_levels.update(clean)
    out_schedule = copy.deepcopy(base["schedule"])
    if schedule is not None:
        try:
            out_schedule = validate_schedule(schedule, LEVELS)
        except (ScheduleError, TypeError, AttributeError) as err:
            raise ModelError(str(err)) from err
    return out_levels, out_schedule


def new_plan(room: dict[str, Any], name: str | None = None, template: str | None = None, copy_from: str | None = None) -> dict[str, Any]:
    """Neuer Plan (nicht in den Raum eingetragen): leer, aus Vorlage oder als Kopie."""
    if template and copy_from:
        raise ModelError("Entweder Vorlage oder Kopie, nicht beides")
    if copy_from:
        src = find_plan(room, copy_from)
        levels, schedule, default_name = copy.deepcopy(src["levels"]), copy.deepcopy(src["schedule"]), f"{src['name']} (Kopie)"
    elif template:
        if template not in TEMPLATES:
            raise ModelError(f"Unbekannte Vorlage: {template}")
        tpl = TEMPLATES[template]
        levels, schedule, default_name = dict(tpl["levels"]), copy.deepcopy(tpl["schedule"]), template.capitalize()
    else:
        levels, schedule, default_name = dict(active_plan(room)["levels"]), default_schedule(), "Neuer Plan"
    name = clean_plan_name(name, room) if name is not None else unique_plan_name(default_name, room)
    return {"id": plan_id_for(name, {p["id"] for p in room["plans"]}), "name": name, "levels": levels, "schedule": schedule}


def load_room(raw: dict[str, Any]) -> dict[str, Any]:
    """Gespeicherten Raum laden und prüfen.  Ältere Räume ohne ``plans`` werden zu „Standard“ migriert."""
    base = default_room(raw["name"], raw.get("floor", ""), room_id=raw.get("id", ""))
    room = normalize_room({k: v for k, v in raw.items() if k not in ("id", "plans", "active_plan")}, base)
    room["id"] = raw["id"]
    # Ohne gespeicherte Pläne trägt normalize_room levels/schedule bereits in „Standard“ ein (= Migration)
    plans: list[dict[str, Any]] = []
    fallback = {"levels": TEMPLATES["wohnraum"]["levels"], "schedule": default_schedule()}
    for p in raw.get("plans") or []:
        try:
            pid = str(p["id"])
            if pid in {x["id"] for x in plans}:
                raise ModelError("Plan-ID doppelt")
            levels, schedule = normalize_plan_content(p.get("levels"), p.get("schedule"), fallback)
            name = " ".join(str(p.get("name") or "").split())[:PLAN_NAME_MAX] or pid
        except (ModelError, KeyError, TypeError, AttributeError) as err:
            _LOGGER.warning("Plan in Raum %s übersprungen: %s", raw.get("id"), err)
            continue
        plans.append({"id": pid, "name": name, "levels": levels, "schedule": schedule})
    if plans:
        room["plans"] = plans
        room["active_plan"] = raw.get("active_plan")
    ensure_plans(room)
    return room


def migrate_store_data(data: dict[str, Any]) -> dict[str, Any]:
    """Storage Version 1 → 2: jeder Raum bekommt Pläne.  Nur ergänzen, nichts entfernen."""
    out = copy.deepcopy(data)
    for room in out.get("rooms", []):
        if isinstance(room, dict):
            ensure_plans(room)
    return out


def migrate_house_v3(house: dict[str, Any]) -> dict[str, Any]:
    """Storage Version 2 → 3: neue Haus-Felder mit Standardwerten; der Haus-Plan „Homeoffice“ gibt es in der Oberfläche nicht mehr."""
    out = {**default_house(), **house}
    if out.get("plan") == "home":
        out["plan"] = "normal"
    return out


def migrate_house_v4(house: dict[str, Any]) -> dict[str, Any]:
    """Storage Version 3 → 4: ``permissions`` ergänzen (Standard: beide Stufen „alle“).  Nichts anderes ändert sich."""
    out = {**default_house(), **house}
    out["permissions"] = sanitize_permissions(house.get("permissions"))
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
