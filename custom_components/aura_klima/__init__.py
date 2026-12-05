"""Aura Klima – eigene Heizungs- und Klimasteuerung."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import CoreState, Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
import voluptuous as vol
from homeassistant.helpers import config_validation as cv

from . import websocket_api
from .const import DOMAIN, HEAT_LEVELS, SCENES
from .coordinator import AuraKlimaCoordinator
from .heartbeat import Heartbeat
from .model import ModelError

PLATFORMS = [Platform.BUTTON, Platform.CLIMATE, Platform.SENSOR]


SERVICE_SET_PLAN = "set_plan"


def _need_plan(data: dict) -> dict:
    if "plan_id" not in data and "plan" not in data:
        raise vol.Invalid("plan_id oder plan (Name) angeben")
    return data


SET_PLAN_SCHEMA = vol.All(
    vol.Schema({vol.Required("room_id"): str, vol.Exclusive("plan_id", "plan"): str, vol.Exclusive("plan", "plan"): str}),
    _need_plan,
)


async def _async_set_plan(call: ServiceCall) -> None:
    """``aura_klima.set_plan``: Zeitplan eines Raums per ID oder Name aktivieren."""
    hass = call.hass
    coord = next((d["coordinator"] for d in hass.data.get(DOMAIN, {}).values()), None)
    if coord is None:
        raise ServiceValidationError("Aura Klima ist nicht eingerichtet")
    try:
        await coord.async_plan_activate(call.data["room_id"], call.data.get("plan_id") or call.data["plan"])
    except KeyError as err:
        raise ServiceValidationError(f"Unbekannter Raum: {err.args[0]}") from err
    except ModelError as err:
        raise ServiceValidationError(str(err)) from err


SET_LEVEL_SCHEMA = vol.Schema(
    {
        vol.Required("room_id"): str,
        vol.Required("level"): vol.In(HEAT_LEVELS),
        vol.Optional("until", default="next"): vol.In(("next", "time")),
        vol.Optional("time"): cv.time,
    }
)
ROOM_SCHEMA = vol.Schema({vol.Required("room_id"): str})
SCENE_SCHEMA = vol.Schema({vol.Optional("rooms"): vol.All(cv.ensure_list, [str])})


def _coordinator(hass: HomeAssistant):
    coord = next((d["coordinator"] for d in hass.data.get(DOMAIN, {}).values()), None)
    if coord is None:
        raise ServiceValidationError("Aura Klima ist nicht eingerichtet")
    return coord


async def _guarded(coro):
    try:
        return await coro
    except KeyError as err:
        raise ServiceValidationError(f"Unbekannter Raum: {err.args[0]}") from err
    except ModelError as err:
        raise ServiceValidationError(str(err)) from err


async def _async_set_level(call: ServiceCall) -> None:
    """``aura_klima.set_level``: Stufe bis zur nächsten Schaltung (oder bis zur Uhrzeit ``time``)."""
    await _guarded(_coordinator(call.hass).async_set_level(call.data["room_id"], call.data["level"], call.data["until"], call.data.get("time")))


async def _async_clear_level(call: ServiceCall) -> None:
    await _guarded(_coordinator(call.hass).async_clear_level(call.data["room_id"]))


def _scene_service(scene: str):
    async def _handler(call: ServiceCall) -> None:
        await _guarded(_coordinator(call.hass).async_scene(scene, call.data.get("rooms")))

    return _handler


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    websocket_api.async_register(hass)
    hass.services.async_register(DOMAIN, SERVICE_SET_PLAN, _async_set_plan, schema=SET_PLAN_SCHEMA)
    hass.services.async_register(DOMAIN, "set_level", _async_set_level, schema=SET_LEVEL_SCHEMA)
    hass.services.async_register(DOMAIN, "clear_level", _async_clear_level, schema=ROOM_SCHEMA)
    for scene in SCENES:
        hass.services.async_register(DOMAIN, scene, _scene_service(scene), schema=SCENE_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coord = AuraKlimaCoordinator(hass, entry.entry_id)
    await coord.async_load()
    heartbeat = Heartbeat(hass, lambda: coord.house)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"coordinator": coord, "heartbeat": heartbeat}
    coord.heartbeat = heartbeat
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _start(_event: Event | None = None) -> None:
        await coord.async_start()
        heartbeat.reschedule()

    if hass.state is CoreState.running:
        await _start()
    else:
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _start))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        data["coordinator"].async_stop()
        data["heartbeat"].stop()
    return ok
