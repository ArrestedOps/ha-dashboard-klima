"""Koordinator: Storage, Zustandsüberwachung, 60-s-Takt, Entscheidungen anwenden."""

from __future__ import annotations

import copy
import logging
import math
from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.components.climate import ATTR_HVAC_MODES, ATTR_MAX_TEMP, ATTR_MIN_TEMP, ATTR_TARGET_TEMP_STEP
from homeassistant.const import ATTR_ENTITY_ID, ATTR_LATITUDE, ATTR_LONGITUDE, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import engine
from . import schedule as sched
from .calibration import TrvInfo, room_temperature, trv_setpoint
from .const import DOMAIN, HEAT_LEVELS, ISSUE_SENSOR_FAILED, SCENES, STORAGE_BACKUP_KEY, STORAGE_BACKUP_KEY_V2, STORAGE_BACKUP_KEY_V3, STORAGE_KEY, STORAGE_VERSION, TICK_SECONDS
from .learning import update_rate
from .limiter import WriteLimiter
from .model import (
    ModelError,
    active_plan,
    clean_plan_name,
    default_house,
    find_plan,
    load_room,
    migrate_house_v3,
    migrate_house_v4,
    migrate_store_data,
    new_plan,
    normalize_house,
    normalize_permissions,
    normalize_plan_content,
    normalize_room,
    plan_by_name_or_id,
    room_id_for,
    sanitize_permissions,
    sync_mirror,
)
from .tado_mirror import TadoMirror

_LOGGER = logging.getLogger(__name__)

SAMPLE_EVERY_S = 600
HIST_EVERY_S = 300
HIST_KEEP = 288
LONG_EVERY_S = 1800
LONG_KEEP = 336  # 7 Tage
WIN_LOG_KEEP = 400
LINKS = {
    "homekit_controller": "Lokal · HomeKit",
    "matter": "Lokal · Matter",
    "zha": "Lokal · Zigbee",
    "zigbee2mqtt": "Lokal · Zigbee",
    "mqtt": "Lokal · Zigbee",
    "deconz": "Lokal · Zigbee",
    "tado": "Cloud",
    "tado_ce": "Cloud",
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = 0.5 - math.cos((lat2 - lat1) * p) / 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lon2 - lon1) * p)) / 2
    return 12742 * math.asin(math.sqrt(a))


def _float(state: State | None) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


class AuraStore(Store):
    """Storage mit Migration.

    Version 1 → 2 ergänzt Zeitpläne, Version 2 → 3 die Haus-Felder (Sortierung, Gute-Nacht-Auswahl) und nimmt den
    Haus-Plan „Homeoffice“ zurück, Version 3 → 4 die Rechte (``house.permissions``, Standard: alle).  Vor jedem Schritt wird die alte Datei einmal gesichert (nie überschrieben).
    """

    async def _backup(self, key: str, data: dict[str, Any]) -> None:
        backup = Store(self.hass, 1, key)
        if await backup.async_load() is None:
            await backup.async_save(copy.deepcopy(data))

    async def _async_migrate_func(self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]) -> dict[str, Any]:
        data = old_data
        if old_major_version < 2:
            await self._backup(STORAGE_BACKUP_KEY, old_data)
            data = migrate_store_data(data)
        elif old_major_version < 3:
            await self._backup(STORAGE_BACKUP_KEY_V2, old_data)
        elif old_major_version < 4:
            await self._backup(STORAGE_BACKUP_KEY_V3, old_data)
        if old_major_version < 4:
            data = copy.deepcopy(data)
            if old_major_version < 3:
                data["house"] = migrate_house_v3(data.get("house") or {})
            data["house"] = migrate_house_v4(data.get("house") or {})
            _LOGGER.info("Aura Klima: Speicher von Version %s auf %s migriert (Sicherung in %s)", old_major_version, STORAGE_VERSION, ".storage")
        return data


class AuraKlimaCoordinator:
    """Hält Haus, Räume und Laufzeitzustand und regelt."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._store: Store = AuraStore(hass, STORAGE_VERSION, STORAGE_KEY)
        self.house: dict[str, Any] = default_house()
        self.rooms: dict[str, dict[str, Any]] = {}
        self.runtime: dict[str, dict[str, Any]] = {}
        self.house_rt: dict[str, Any] = {"summer": False, "samples": [], "dist_prev": None, "approaching": False}
        self.decisions: dict[str, engine.Decision] = {}
        self.status: dict[str, dict[str, Any]] = {}
        self.limiter = WriteLimiter()
        self.tado = TadoMirror(hass)
        self.heartbeat: Any = None
        self._listeners: list[Callable[[], None]] = []
        self._room_listeners: list[Callable[[], None]] = []
        self._subscribers: dict[int, Callable[[dict], None]] = {}
        self._unsubs: list[CALLBACK_TYPE] = []
        self._state_unsub: CALLBACK_TYPE | None = None
        self._open_since: dict[str, datetime] = {}
        self._last_tick: datetime | None = None
        self._flush_unsub: CALLBACK_TYPE | None = None
        self.outdoor: float | None = None
        self.distance: float | None = None

    # --- Laden / Speichern ---------------------------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.house = {**default_house(), **data.get("house", {})}
        self.house["permissions"] = sanitize_permissions(self.house.get("permissions"))
        for raw in data.get("rooms", []):
            try:
                room = load_room(raw)
            except (ModelError, KeyError) as err:
                _LOGGER.warning("Raum übersprungen: %s", err)
                continue
            self.rooms[room["id"]] = room
        rt = data.get("runtime", {})
        for rid in self.rooms:
            self.runtime[rid] = {**engine.new_runtime(), **rt.get("rooms", {}).get(rid, {})}
        self.house_rt.update(rt.get("house", {}))

    def _payload(self) -> dict[str, Any]:
        return {
            "house": self.house,
            "rooms": list(self.rooms.values()),
            "runtime": {"rooms": self.runtime, "house": self.house_rt},
        }

    def _save(self, delay: float = 2) -> None:
        self._store.async_delay_save(self._payload, delay)

    # --- Start / Stop ----------------------------------------------------------------------------
    async def async_start(self) -> None:
        self._resubscribe()
        self._unsubs.append(async_track_time_interval(self.hass, self._async_tick, timedelta(seconds=TICK_SECONDS)))
        await self._async_tick(dt_util.now())

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._state_unsub:
            self._state_unsub()
            self._state_unsub = None
        if self._flush_unsub:
            self._flush_unsub()
            self._flush_unsub = None

    def _watched(self) -> set[str]:
        ids: set[str] = set(self.house.get("persons", []))
        for key in ("distance_entity", "weather_entity", "outdoor_entity", "home_zone"):
            if self.house.get(key):
                ids.add(self.house[key])
        ids.add("sun.sun")
        for room in self.rooms.values():
            d = room["devices"]
            ids.update(t["entity_id"] for t in d["thermostats"])
            ids.update(d["windows"])
            ids.update(d["doors"])
            ids.update(e for e in (d["sensor"], d["humidity"], d["ac"], d["fireplace_sensor"], d["fireplace_switch"]) if e)
        return ids

    def _resubscribe(self) -> None:
        if self._state_unsub:
            self._state_unsub()
        self._state_unsub = async_track_state_change_event(self.hass, list(self._watched()), self._on_state)
        for ids in self._room_windows().values():
            for eid in ids:
                st = self.hass.states.get(eid)
                if st and st.state == STATE_ON and eid not in self._open_since:
                    self._open_since[eid] = st.last_changed

    def _room_windows(self) -> dict[str, list[str]]:
        return {rid: r["devices"]["windows"] + r["devices"]["doors"] for rid, r in self.rooms.items()}

    @callback
    def _on_state(self, event: Event) -> None:
        eid = event.data["entity_id"]
        new = event.data.get("new_state")
        for ids in self._room_windows().values():
            if eid in ids:
                if new is not None and new.state == STATE_ON:
                    self._open_since.setdefault(eid, new.last_changed)
                else:
                    since = self._open_since.pop(eid, None)
                    if since:
                        self._log_window(eid, since, dt_util.utcnow())
        # entprellt neu bewerten
        if self._flush_unsub is None:
            self._flush_unsub = async_call_later(self.hass, 2, self._flush)

    async def _flush(self, _now: datetime) -> None:
        self._flush_unsub = None
        await self._async_tick(dt_util.now())

    def _log_window(self, eid: str, start: datetime, end: datetime) -> None:
        for rid, room in self.rooms.items():
            if eid in room["devices"]["windows"]:
                rt = self.runtime.setdefault(rid, engine.new_runtime())
                log = rt.setdefault("win_log", [])
                log.append([start.isoformat(), end.isoformat()])
                del log[:-WIN_LOG_KEEP]

    # --- Listener ------------------------------------------------------------------------------
    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def async_add_room_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._room_listeners.append(cb)
        return lambda: self._room_listeners.remove(cb)

    @callback
    def async_subscribe(self, key: int, cb: Callable[[dict], None]) -> CALLBACK_TYPE:
        self._subscribers[key] = cb
        return lambda: self._subscribers.pop(key, None)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()
        if self._subscribers:
            snap = self.snapshot()
            for cb in list(self._subscribers.values()):
                cb(snap)

    # --- Eingänge ------------------------------------------------------------------------------
    def _state(self, eid: str | None) -> State | None:
        return self.hass.states.get(eid) if eid else None

    def _outdoor(self) -> float | None:
        h = self.house
        if h.get("outdoor_entity"):
            return _float(self._state(h["outdoor_entity"]))
        w = self._state(h.get("weather_entity"))
        if w and w.attributes.get("temperature") is not None:
            try:
                return float(w.attributes["temperature"])
            except (TypeError, ValueError):
                return None
        return None

    def _update_outdoor(self, now: datetime) -> None:
        self.outdoor = self._outdoor()
        hr = self.house_rt
        samples: list[list[float]] = hr.setdefault("samples", [])
        ts = now.timestamp()
        if self.outdoor is not None and (not samples or ts - samples[-1][0] >= SAMPLE_EVERY_S):
            samples.append([ts, self.outdoor])
        del samples[: max(0, len(samples) - 144)]
        while samples and ts - samples[0][0] > 86400:
            samples.pop(0)
        mean: float | None = None
        if len(samples) >= 2 and samples[-1][0] - samples[0][0] >= 6 * 3600:
            mean = sum(s[1] for s in samples) / len(samples)
        hr["mean24"] = mean
        # Schwelle aus der Sommer-Regel des ersten Raums (Regel gilt je Raum, die Haus-Hysterese nimmt den Raumwert)
        thr, hyst = 16.0, 1.0
        for room in self.rooms.values():
            thr, hyst = room["rules"]["sommer"]["threshold"], room["rules"]["sommer"]["hysteresis"]
            break
        hr["summer"] = engine.summer_next(bool(hr.get("summer")), mean, thr, hyst)

    def _update_distance(self) -> None:
        h = self.house
        dist: float | None = None
        st = self._state(h.get("distance_entity"))
        if st is not None:
            v = _float(st)
            if v is not None:
                dist = v / 1000 if st.attributes.get("unit_of_measurement") == "m" else v
        else:
            zone = self._state(h.get("home_zone") or "zone.home")
            lat0 = zone.attributes.get(ATTR_LATITUDE) if zone else None
            lon0 = zone.attributes.get(ATTR_LONGITUDE) if zone else None
            dists = []
            for pid in h.get("persons", []):
                p = self._state(pid)
                if p is None or p.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    continue
                if p.state == "home":
                    dists.append(0.0)
                elif lat0 is not None and p.attributes.get(ATTR_LATITUDE) is not None:
                    dists.append(haversine_km(lat0, lon0, p.attributes[ATTR_LATITUDE], p.attributes[ATTR_LONGITUDE]))
            dist = min(dists) if dists else None
        hr = self.house_rt
        prev = hr.get("dist_prev")
        if dist is not None and prev is not None:
            if dist < prev - 0.05:
                hr["approaching"] = True
            elif dist > prev + 0.05:
                hr["approaching"] = False
        hr["dist_prev"] = dist
        self.distance = dist

    def _sunny(self) -> bool:
        w = self._state(self.house.get("weather_entity"))
        sun = self._state("sun.sun")
        return bool(w and w.state in ("sunny", "partlycloudy") and (sun is None or sun.state == "above_horizon"))

    def _open_seconds(self, now: datetime, eids: list[str]) -> float | None:
        vals = [(dt_util.utcnow() - self._open_since[e]).total_seconds() for e in eids if e in self._open_since]
        return max(vals) if vals else None

    def _fireplace(self, room: dict, rt: dict) -> bool:
        d = room["devices"]
        if rt.get("kamin_manual"):
            return True
        sw = self._state(d["fireplace_switch"])
        if sw is not None and sw.state == STATE_ON:
            return True
        v = _float(self._state(d["fireplace_sensor"]))
        return v is not None and v >= room["rules"]["kamin"]["threshold"]

    def _trv_infos(self, room: dict) -> list[TrvInfo]:
        infos = []
        for t in room["devices"]["thermostats"]:
            st = self._state(t["entity_id"])
            if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            a = st.attributes
            infos.append(
                TrvInfo(
                    t["entity_id"],
                    a.get("current_temperature"),
                    float(t.get("offset") or 0),
                    float(a.get(ATTR_MIN_TEMP, 5)),
                    float(a.get(ATTR_MAX_TEMP, 30)),
                    float(a.get(ATTR_TARGET_TEMP_STEP) or 0.5),
                )
            )
        return infos

    def _device_warnings(self, room: dict) -> list[str]:
        out = []
        d = room["devices"]
        eids = [t["entity_id"] for t in d["thermostats"]] + [e for e in (d["sensor"], d["ac"]) if e] + d["windows"] + d["doors"]
        for eid in eids:
            st = self._state(eid)
            if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                out.append(f"unavailable:{eid}")
        limit = room["rules"]["warn"]["battery"]
        if room["rules"]["warn"]["enabled"]:
            for t in d["thermostats"]:
                level = _float(self._state(t.get("battery")))
                if level is None:
                    st = self._state(t["entity_id"])
                    level = st.attributes.get("battery_level") if st else None
                if level is not None and float(level) < limit:
                    out.append(f"battery:{t['entity_id']}")
        return out if room["rules"]["warn"]["enabled"] else []

    # --- Takt ----------------------------------------------------------------------------------
    async def _async_tick(self, now: datetime) -> None:
        now = dt_util.as_local(now)
        dt_s = (now - self._last_tick).total_seconds() if self._last_tick else 0.0
        self._last_tick = now
        self._update_outdoor(now)
        self._update_distance()
        for rid in list(self.rooms):
            await self._async_evaluate(rid, now, dt_s)
        self._notify()
        self._save(30)

    async def _async_evaluate(self, rid: str, now: datetime, dt_s: float = 0.0) -> None:
        room = self.rooms[rid]
        rt = self.runtime.setdefault(rid, engine.new_runtime())
        d = room["devices"]
        sensor_val = _float(self._state(d["sensor"]))
        trvs = self._trv_infos(room)
        temp, failed = room_temperature(sensor_val, trvs)
        failed = failed and bool(d["sensor"])
        if not d["sensor"]:
            temp = room_temperature(None, trvs)[0]
        hum = _float(self._state(d["humidity"]))
        if hum is None and trvs:
            for t in d["thermostats"]:
                st = self._state(t["entity_id"])
                if st and st.attributes.get("current_humidity") is not None:
                    hum = float(st.attributes["current_humidity"])
                    break
        weg = room["rules"]["weg"]
        away = self.distance is not None and self.distance > weg["away_km"]
        preheat = bool(away and self.distance is not None and self.distance <= weg["preheat_km"] and self.house_rt.get("approaching"))
        inp = engine.Inputs(
            now=now,
            room_temp=temp,
            sensor_failed=failed,
            humidity=hum,
            window_open_s=self._open_seconds(now, d["windows"]),
            door_open_s=self._open_seconds(now, d["doors"]),
            fireplace=self._fireplace(room, rt),
            away=away,
            preheat=preheat,
            outdoor=self.outdoor,
            summer=bool(self.house_rt.get("summer")),
            sunny=self._sunny(),
            device_warnings=self._device_warnings(room),
        )
        dec = engine.decide(room, self.house, inp, rt)
        if dec.expire_manual and room["mode"] == "manual":
            room["mode"] = "auto"
            self._save(1)
        self.decisions[rid] = dec
        self._account(rid, rt, now, dt_s, dec, temp, inp, hum)
        update_rate(rt, now, temp, dec.heating, dec.learning_paused)
        self._issues(room, failed)
        self.status[rid] = {"temp": temp, "humidity": hum, "inputs": inp}
        await self._async_apply(room, dec, temp, failed, now)

    def _account(self, rid: str, rt: dict, now: datetime, dt_s: float, dec: engine.Decision, temp: float | None, inp: engine.Inputs, hum: float | None = None) -> None:
        day = now.date().isoformat()
        acc = rt.get("acc")
        if not acc or acc.get("day") != day:
            acc = rt["acc"] = {"day": day, "heat": 0.0, "ac": 0.0}
        if dec.heating:
            acc["heat"] += dt_s
        if dec.ac_mode in ("heat", "cool"):
            acc["ac"] += dt_s
        hist = rt.setdefault("hist", [])
        ts = now.timestamp()
        ac_on = dec.ac_mode in ("heat", "cool")
        win_open = inp.window_open_s is not None
        hum_v = None if hum is None else round(hum, 1)
        if not hist or ts - hist[-1][0] >= HIST_EVERY_S:
            hist.append([int(ts), temp, dec.target, int(dec.heating), int(ac_on), int(win_open), hum_v])
            del hist[:-HIST_KEEP]
        # 7 Tage in 30-Minuten-Schritten; Heizen, Klima und Fenster als Anteil 0..1 des Intervalls
        acc_l = rt.get("hacc")
        if not acc_l:
            acc_l = rt["hacc"] = {"since": ts, "heat": 0.0, "ac": 0.0, "win": 0.0}
        acc_l["heat"] += dt_s if dec.heating else 0.0
        acc_l["ac"] += dt_s if ac_on else 0.0
        acc_l["win"] += dt_s if win_open else 0.0
        span = ts - acc_l["since"]
        if span > 3 * LONG_EVERY_S:  # lange Pause (Neustart): Zähler verwerfen statt falsche Anteile zu speichern
            rt["hacc"] = {"since": ts, "heat": 0.0, "ac": 0.0, "win": 0.0}
        elif span >= LONG_EVERY_S:
            frac = lambda v: round(min(1.0, v / span), 2)  # noqa: E731
            long = rt.setdefault("hist_long", [])
            long.append([int(ts), temp, dec.target, frac(acc_l["heat"]), frac(acc_l["ac"]), frac(acc_l["win"]), hum_v])
            del long[:-LONG_KEEP]
            rt["hacc"] = {"since": ts, "heat": 0.0, "ac": 0.0, "win": 0.0}

    def _issues(self, room: dict, failed: bool) -> None:
        iid = f"{ISSUE_SENSOR_FAILED}_{room['id']}"
        if failed:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                iid,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_SENSOR_FAILED,
                translation_placeholders={"room": room["name"], "entity": room["devices"]["sensor"] or ""},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, iid)

    # --- Geräte schreiben ------------------------------------------------------------------------
    async def _async_apply(self, room: dict, dec: engine.Decision, temp: float | None, failed: bool, now: datetime) -> None:
        for info in self._trv_infos(room):
            st = self._state(info.entity_id)
            assert st is not None
            modes = st.attributes.get(ATTR_HVAC_MODES) or []
            want_mode = "heat" if "heat" in modes or not modes else ("auto" if "auto" in modes else modes[0])
            if st.state != want_mode and self.limiter.should_write((info.entity_id, "mode"), want_mode, now, actual=st.state):
                await self._call("climate", "set_hvac_mode", info.entity_id, {"hvac_mode": want_mode})
                self.limiter.commit((info.entity_id, "mode"), want_mode, now)
            desired = dec.rad_target
            if dec.valve == "open":
                desired = info.max_temp
            elif dec.valve == "close":
                desired = info.min_temp
            sp = desired if dec.valve else trv_setpoint(desired, temp, info, correct=not failed and temp is not None)
            actual = st.attributes.get("temperature")
            if self.limiter.should_write((info.entity_id, "temp"), sp, now, actual=actual):
                await self._call("climate", "set_temperature", info.entity_id, {"temperature": sp})
                self.limiter.commit((info.entity_id, "temp"), sp, now)
        ac = room["devices"]["ac"]
        st = self._state(ac)
        if ac and st is not None and st.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            modes = st.attributes.get(ATTR_HVAC_MODES) or []
            if dec.ac_mode != "off" and modes and dec.ac_mode not in modes:
                return
            if st.state != dec.ac_mode and self.limiter.should_write((ac, "mode"), dec.ac_mode, now, actual=st.state):
                await self._call("climate", "set_hvac_mode", ac, {"hvac_mode": dec.ac_mode})
                self.limiter.commit((ac, "mode"), dec.ac_mode, now)
            if dec.ac_mode != "off" and dec.ac_target is not None:
                tgt = round(dec.ac_target * 2) / 2
                if self.limiter.should_write((ac, "temp"), tgt, now, actual=st.attributes.get("temperature")):
                    await self._call("climate", "set_temperature", ac, {"temperature": tgt})
                    self.limiter.commit((ac, "temp"), tgt, now)

    async def _call(self, domain: str, service: str, entity_id: str, data: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call(domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=False)
        except Exception:  # noqa: BLE001 - Gerätefehler dürfen den Takt nicht stoppen
            _LOGGER.exception("%s.%s für %s fehlgeschlagen", domain, service, entity_id)

    # --- Befehle der Oberfläche / der Entitäten -------------------------------------------------
    async def _reevaluate(self, rid: str) -> None:
        now = dt_util.now()
        await self._async_evaluate(rid, now)
        self._notify()
        self._save(2)

    async def async_set_mode(self, rid: str, mode: str) -> None:
        room = self.rooms[rid]
        rt = self.runtime[rid]
        if mode == "manual" and not rt.get("override"):
            dec = self.decisions.get(rid)
            engine.set_override(room, rt, dec.target if dec else 20.0, dt_util.now())
        if mode != "manual":
            engine.clear_override(rt)
        engine.clear_level_override(rt)
        if mode == "off":
            engine.stop_boost(rt)
        room["mode"] = mode
        await self._reevaluate(rid)

    async def async_set_target(self, rid: str, target: float) -> None:
        room = self.rooms[rid]
        engine.set_override(room, self.runtime[rid], float(target), dt_util.now())
        if room["mode"] == "off":
            room["mode"] = "auto"
        await self._reevaluate(rid)

    async def async_boost(self, rid: str, on: bool) -> None:
        rt = self.runtime[rid]
        if on:
            if self.rooms[rid]["mode"] == "off":
                self.rooms[rid]["mode"] = "auto"
            engine.start_boost(rt, dt_util.now())
        else:
            engine.stop_boost(rt)
        await self._reevaluate(rid)

    async def async_set_kamin(self, rid: str, on: bool) -> None:
        self.runtime[rid]["kamin_manual"] = bool(on)
        await self._reevaluate(rid)

    async def async_set_source(self, rid: str, source: str) -> None:
        self.rooms[rid]["source"] = source
        self.runtime[rid]["source"] = None
        await self._reevaluate(rid)

    async def async_set_level(self, rid: str, level: str, until: str = "next", at: time | None = None) -> datetime:
        """Stufe bis zur nächsten Schaltung im aktiven Plan (``until="next"``) oder bis zur Uhrzeit ``at`` (``until="time"``)."""
        room = self._room(rid)
        if level not in HEAT_LEVELS:
            raise ModelError(f"Ungültige Stufe: {level}")
        end = self._level_end(room, dt_util.now(), until, at)
        self._apply_level(rid, level, end)
        await self._reevaluate(rid)
        return end

    @staticmethod
    def _level_end(room: dict[str, Any], now: datetime, until: str, at: time | None) -> datetime:
        if until == "time":
            if at is None:
                raise ModelError("Für until=time fehlt die Uhrzeit")
            end = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
            return end if end > now else end + timedelta(days=1)
        if until != "next":
            raise ModelError(f"Ungültiges until: {until}")
        return engine.switch_end(room, now)

    def _apply_level(self, rid: str, level: str, end: datetime) -> None:
        room = self.rooms[rid]
        engine.set_level_override(room, self.runtime[rid], level, end)
        if room["mode"] in ("off", "manual"):
            room["mode"] = "auto"  # die Stufe löst Aus und Handänderung ab

    async def async_clear_level(self, rid: str) -> None:
        self._room(rid)
        engine.clear_level_override(self.runtime[rid])
        await self._reevaluate(rid)

    def scene_rooms(self, scene: str, rooms: list[str] | None = None) -> list[str]:
        """Räume einer Szene: ausdrücklich genannte, sonst die Auswahl aus den Haus-Einstellungen, sonst alle."""
        if rooms is not None:
            for rid in rooms:
                self._room(rid)
            return list(dict.fromkeys(rooms))
        chosen = self.house.get(f"{scene}_rooms")
        return [rid for rid in self.rooms if chosen is None or rid in chosen]

    async def async_scene(self, scene: str, rooms: list[str] | None = None) -> dict[str, Any]:
        """Gute Nacht / Guten Morgen: Stufe bis zur nächsten Schaltung des jeweiligen Raums.

        Räume, die schon diese Stufe haben (``unchanged``), bleiben unverändert; Räume in Betriebsart Aus (``skipped``) auch.
        """
        level = SCENES[scene]
        now = dt_util.now()
        out: dict[str, Any] = {"scene": scene, "level": level, "rooms": [], "unchanged": [], "skipped": []}
        for rid in self.scene_rooms(scene, rooms):
            room = self.rooms[rid]
            if room["mode"] == "off":
                out["skipped"].append(rid)
                continue
            dec = self.decisions.get(rid)
            if (dec.level if dec else sched.resolve(room["schedule"], now).level) == level:
                out["unchanged"].append(rid)
                continue
            end = engine.switch_end(room, now)
            self._apply_level(rid, level, end)
            out["rooms"].append({"room_id": rid, "until": end.isoformat()})
        for item in out["rooms"]:
            await self._async_evaluate(item["room_id"], now)
        if out["rooms"]:
            self._notify()
            self._save(1)
        return out

    async def async_save_room(self, raw: dict[str, Any], template: str = "wohnraum") -> dict[str, Any]:
        rid = raw.get("id")
        current = self.rooms.get(rid) if rid else None
        is_new = current is None
        room = normalize_room({k: v for k, v in raw.items() if k != "id"}, current, template)
        if is_new:
            rid = room_id_for(room["name"], set(self.rooms))
            room["id"] = rid
            self.runtime[rid] = engine.new_runtime()
        old_sched = current and (current["schedule"], current["levels"])
        self.rooms[rid] = room
        self._resubscribe()
        if is_new or (current and current["name"] != room["name"]):
            self._sync_device_name(room)
        for cb in list(self._room_listeners):
            cb()
        if self.house.get("tado_mirror") and (is_new or old_sched != (room["schedule"], room["levels"])):
            await self.tado.push_plan(self.house, room)
        await self._reevaluate(rid)
        return room

    def _sync_device_name(self, room: dict) -> None:
        reg = dr.async_get(self.hass)
        dev = reg.async_get_device(identifiers={(DOMAIN, room["id"])})
        if dev:
            reg.async_update_device(dev.id, name=f"Aura {room['name']}")

    async def async_delete_room(self, rid: str) -> None:
        if rid not in self.rooms:
            return
        del self.rooms[rid]
        for key in ("room_order", "good_night_rooms", "good_morning_rooms"):
            if isinstance(self.house.get(key), list):
                self.house[key] = [x for x in self.house[key] if x != rid]
        self.runtime.pop(rid, None)
        self.decisions.pop(rid, None)
        self.status.pop(rid, None)
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_SENSOR_FAILED}_{rid}")
        ereg = er.async_get(self.hass)
        for ent in er.async_entries_for_config_entry(ereg, self.entry_id):
            if ent.unique_id.startswith(f"{rid}_"):
                ereg.async_remove(ent.entity_id)
        dreg = dr.async_get(self.hass)
        dev = dreg.async_get_device(identifiers={(DOMAIN, rid)})
        if dev:
            dreg.async_remove_device(dev.id)
        self._resubscribe()
        self._notify()
        self._save(1)

    async def async_save_house(self, raw: dict[str, Any]) -> dict[str, Any]:
        before = self.house.get("tado_mirror")
        self.house = normalize_house(raw, self.house)
        self._resubscribe()
        if self.heartbeat:
            self.heartbeat.reschedule()
        for cb in list(self._room_listeners):
            cb()
        if self.house["tado_mirror"] and not before:
            for room in self.rooms.values():
                await self.tado.push_plan(self.house, room)
        now = dt_util.now()
        self._update_outdoor(now)
        self._update_distance()
        for rid in list(self.rooms):
            await self._async_evaluate(rid, now)
        self._notify()
        self._save(1)
        return self.house

    async def async_save_permissions(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Rechte ändern (nur über ``aura_klima/save_permissions``, Administrator).  Teil-Updates je Stufe."""
        self.house["permissions"] = normalize_permissions(raw, self.house.get("permissions"))
        self._notify()
        self._save(1)
        return self.house["permissions"]

    async def async_copy_plan(self, source: str, targets: list[str]) -> None:
        """Wochenplan des aktiven Plans auf den aktiven Plan der Zielräume übertragen (Stufen bleiben je Raum)."""
        sched = copy.deepcopy(self.rooms[source]["schedule"])
        for rid in targets:
            if rid in self.rooms and rid != source:
                active_plan(self.rooms[rid])["schedule"] = copy.deepcopy(sched)
                sync_mirror(self.rooms[rid])
                if self.house.get("tado_mirror"):
                    await self.tado.push_plan(self.house, self.rooms[rid])
                await self._async_evaluate(rid, dt_util.now())
        self._notify()
        self._save(1)

    # --- Zeitpläne -------------------------------------------------------------------------------
    def _room(self, rid: str) -> dict[str, Any]:
        if rid not in self.rooms:
            raise KeyError(rid)
        return self.rooms[rid]

    async def _plans_changed(self, rid: str, before: tuple[Any, Any]) -> None:
        """Nach einer Planänderung: tado einmal bedienen (nur wenn sich der wirksame Plan änderte), neu regeln."""
        room = self.rooms[rid]
        if self.house.get("tado_mirror") and before != (room["schedule"], room["levels"]):
            await self.tado.push_plan(self.house, room)
        await self._reevaluate(rid)

    async def async_plan_create(
        self, rid: str, name: str | None = None, template: str | None = None, copy_from: str | None = None, activate: bool = False
    ) -> dict[str, Any]:
        """Neuer Plan: leer (Standard), aus ``template`` oder als Kopie von ``copy_from``."""
        room = self._room(rid)
        plan = new_plan(room, name, template, copy_from)  # prüft alles, bevor etwas geändert wird
        before = (room["schedule"], room["levels"])
        room["plans"].append(plan)
        if activate:
            room["active_plan"] = plan["id"]
            sync_mirror(room)
        await self._plans_changed(rid, before)
        return copy.deepcopy(plan)

    async def async_plan_update(
        self, rid: str, plan_id: str, name: str | None = None, levels: dict[str, Any] | None = None, schedule: list[dict] | None = None
    ) -> dict[str, Any]:
        room = self._room(rid)
        plan = find_plan(room, plan_id)
        new_name = clean_plan_name(name, room, plan["id"]) if name is not None else plan["name"]
        new_levels, new_schedule = normalize_plan_content(levels, schedule, plan)
        before = (room["schedule"], room["levels"])
        plan.update(name=new_name, levels=new_levels, schedule=new_schedule)
        sync_mirror(room)
        await self._plans_changed(rid, before)
        return copy.deepcopy(plan)

    async def async_plan_delete(self, rid: str, plan_id: str, replace_with: str | None = None) -> None:
        room = self._room(rid)
        plan = find_plan(room, plan_id)
        if len(room["plans"]) <= 1:
            raise ModelError("Der letzte Plan kann nicht gelöscht werden")
        before = (room["schedule"], room["levels"])
        if room["active_plan"] == plan["id"]:
            if not replace_with:
                raise ModelError("Der aktive Plan kann nur mit einem Ersatzplan gelöscht werden")
            repl = find_plan(room, replace_with)
            if repl["id"] == plan["id"]:
                raise ModelError("Der Ersatzplan muss ein anderer Plan sein")
            room["active_plan"] = repl["id"]
            engine.clear_level_override(self.runtime[rid])
        room["plans"].remove(plan)
        sync_mirror(room)
        await self._plans_changed(rid, before)

    async def async_plan_activate(self, rid: str, plan_ref: str) -> dict[str, Any]:
        """Plan (ID oder Name) aktivieren; wirkt sofort auf die Regelung."""
        room = self._room(rid)
        plan = plan_by_name_or_id(room, plan_ref)
        if room["active_plan"] != plan["id"]:
            before = (room["schedule"], room["levels"])
            room["active_plan"] = plan["id"]
            engine.clear_level_override(self.runtime[rid])  # Planwechsel beendet „bis zur nächsten Schaltung“
            sync_mirror(room)
            await self._plans_changed(rid, before)
        return copy.deepcopy(plan)

    # --- Anzeige ---------------------------------------------------------------------------------
    def link_label(self, entity_id: str) -> str:
        ent = er.async_get(self.hass).async_get(entity_id)
        if ent is None:
            return "Lokal"
        return LINKS.get(ent.platform, ent.platform.replace("_", " ").title())

    def room_status(self, rid: str) -> dict[str, Any]:
        room = self.rooms[rid]
        rt = self.runtime.get(rid, {})
        dec = self.decisions.get(rid)
        st = self.status.get(rid, {})
        acc = rt.get("acc") or {}
        today = dt_util.now().date().isoformat()
        wins = [w for w in rt.get("win_log", []) if w[0][:10] == today]
        win_min = round(sum((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() for a, b in wins) / 60)
        d = room["devices"]
        links = {e: self.link_label(e) for e in [t["entity_id"] for t in d["thermostats"]] + [x for x in (d["sensor"], d["humidity"], d["ac"], d["fireplace_sensor"], d["fireplace_switch"]) if x] + d["windows"] + d["doors"]}
        out: dict[str, Any] = {
            "temp": st.get("temp"),
            "humidity": st.get("humidity"),
            "links": links,
            "override": rt.get("override"),
            "boost_until": rt.get("boost_until"),
            "level_override": rt.get("level_override"),
            "kamin_manual": bool(rt.get("kamin_manual")),
            "rate": rt.get("rate"),
            "heat_minutes": round(acc.get("heat", 0) / 60) if acc.get("day") == today else 0,
            "ac_minutes": round(acc.get("ac", 0) / 60) if acc.get("day") == today else 0,
            "window_count": len(wins),
            "window_minutes": win_min,
        }
        if dec:
            out.update(
                state=dec.state,
                level=dec.level,
                target=dec.target,
                source_now=dec.source_now,
                reasons=dec.reasons,
                warnings=dec.warnings,
                until=dec.until.isoformat() if dec.until else None,
                next_at=dec.next_at.isoformat() if dec.next_at else None,
                next_level=dec.next_level,
                cooling=dec.cooling,
                ac_mode=dec.ac_mode,
                kamin=dec.state == "kamin",
                source_available=dec.source_available,
            )
        return out

    def snapshot(self) -> dict[str, Any]:
        rooms = []
        for rid, room in self.rooms.items():
            rooms.append({**copy.deepcopy(room), "status": self.room_status(rid)})
        return {
            "now": dt_util.now().isoformat(),
            "outdoor": self.outdoor,
            "summer": bool(self.house_rt.get("summer")),
            "house": copy.deepcopy(self.house),
            "rooms": rooms,
        }

    def history(self, rid: str, range_: str = "24h") -> dict[str, Any]:
        """Ringpuffer eines Raums.  ``series``: [Zeit, Ist, Soll, heizt, Klima, Fenster, Luftfeuchte]; bei ``7d`` sind
        heizt/Klima/Fenster Anteile 0..1 je 30-Minuten-Schritt.  ``windows``: Fenster-offen-Intervalle [von, bis] in Unix-Sekunden."""
        rt = self.runtime.get(rid, {})
        now = dt_util.now()
        span = 7 * 86400 if range_ == "7d" else 86400
        t0 = now.timestamp() - span
        series = [row for row in rt.get("hist_long" if range_ == "7d" else "hist", []) if row[0] >= t0]
        windows: list[list[int]] = []
        for a, b in rt.get("win_log", []):
            start, end = datetime.fromisoformat(a).timestamp(), datetime.fromisoformat(b).timestamp()
            if end >= t0:
                windows.append([int(max(start, t0)), int(end)])
        room = self.rooms[rid]
        for eid in room["devices"]["windows"]:  # gerade offene Fenster
            since = self._open_since.get(eid)
            if since:
                windows.append([int(max(since.timestamp(), t0)), int(now.timestamp())])
        windows.sort()
        stats = {k: v for k, v in self.room_status(rid).items() if k in ("heat_minutes", "ac_minutes", "window_count", "window_minutes", "humidity")}
        return {"range": "7d" if range_ == "7d" else "24h", "step": LONG_EVERY_S if range_ == "7d" else HIST_EVERY_S, "series": series, "windows": windows, **stats}
