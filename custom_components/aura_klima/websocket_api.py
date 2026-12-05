"""WebSocket-Befehle für die Oberfläche (``aura_klima/...``).

Lesen darf jeder angemeldete Nutzer, Schreiben nur Administratoren.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, HEAT_LEVELS, MODES, SCENES, SOURCES, WS_PREFIX
from .coordinator import AuraKlimaCoordinator
from .model import TEMPLATES, ModelError


def _coordinator(hass: HomeAssistant) -> AuraKlimaCoordinator | None:
    for data in hass.data.get(DOMAIN, {}).values():
        return data["coordinator"]
    return None


def _with_coord(func):
    """Löst den Koordinator auf oder antwortet mit einem Fehler."""

    async def wrapper(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        coord = _coordinator(hass)
        if coord is None:
            connection.send_error(msg["id"], "not_loaded", "Aura Klima ist nicht eingerichtet")
            return
        try:
            await func(hass, connection, msg, coord)
        except ModelError as err:
            connection.send_error(msg["id"], "invalid_format", str(err))
        except KeyError as err:
            connection.send_error(msg["id"], "not_found", f"Unbekannt: {err}")

    wrapper.__name__ = func.__name__
    return wrapper


@callback
def async_register(hass: HomeAssistant) -> None:
    for cmd in (ws_get, ws_subscribe, ws_save_room, ws_delete_room, ws_save_house, ws_room_action, ws_copy_plan, ws_history, ws_plan_create, ws_plan_update, ws_plan_delete, ws_plan_activate, ws_scene):
        websocket_api.async_register_command(hass, cmd)


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "get"})
@websocket_api.async_response
@_with_coord
async def ws_get(hass, connection, msg, coord) -> None:
    connection.send_result(msg["id"], coord.snapshot())


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "subscribe"})
@websocket_api.async_response
@_with_coord
async def ws_subscribe(hass, connection, msg, coord) -> None:
    msg_id = msg["id"]

    @callback
    def _push(snapshot: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, snapshot))

    connection.subscriptions[msg_id] = coord.async_subscribe(msg_id, _push)
    connection.send_result(msg_id)
    _push(coord.snapshot())


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "save_room", vol.Required("room"): dict, vol.Optional("template", default="wohnraum"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_save_room(hass, connection, msg, coord) -> None:
    room = await coord.async_save_room(msg["room"], msg["template"])
    connection.send_result(msg["id"], {"id": room["id"]})


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "delete_room", vol.Required("room_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_delete_room(hass, connection, msg, coord) -> None:
    await coord.async_delete_room(msg["room_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "save_house", vol.Required("house"): dict})
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_save_house(hass, connection, msg, coord) -> None:
    await coord.async_save_house(msg["house"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_PREFIX + "room_action",
        vol.Required("room_id"): str,
        vol.Required("action"): vol.In(("set_mode", "set_target", "boost", "kamin", "source", "level_until_next", "clear_level")),
        vol.Optional("value"): vol.Any(str, int, float, bool),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_room_action(hass, connection, msg, coord) -> None:
    rid, action, value = msg["room_id"], msg["action"], msg.get("value")
    if rid not in coord.rooms:
        raise KeyError(rid)
    if action == "set_mode":
        if value not in MODES:
            raise ModelError("Ungültige Betriebsart")
        await coord.async_set_mode(rid, value)
    elif action == "set_target":
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 7 <= value <= 30:
            raise ModelError("Ungültige Temperatur")
        await coord.async_set_target(rid, float(value))
    elif action == "boost":
        await coord.async_boost(rid, bool(value))
    elif action == "kamin":
        await coord.async_set_kamin(rid, bool(value))
    elif action == "source":
        if value not in SOURCES:
            raise ModelError("Ungültige Wärmequelle")
        await coord.async_set_source(rid, value)
    elif action == "level_until_next":  # Stufe bis zur nächsten Schaltung im aktiven Plan
        if value not in HEAT_LEVELS:
            raise ModelError("Ungültige Stufe")
        await coord.async_set_level(rid, value)
    elif action == "clear_level":  # „Aufheben“
        await coord.async_clear_level(rid)
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "copy_plan", vol.Required("room_id"): str, vol.Required("targets"): [str]}
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_copy_plan(hass, connection, msg, coord) -> None:
    if msg["room_id"] not in coord.rooms:
        raise KeyError(msg["room_id"])
    await coord.async_copy_plan(msg["room_id"], msg["targets"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "history", vol.Required("room_id"): str, vol.Optional("range", default="24h"): vol.In(("24h", "7d"))}
)
@websocket_api.async_response
@_with_coord
async def ws_history(hass, connection, msg, coord) -> None:
    if msg["room_id"] not in coord.rooms:
        raise KeyError(msg["room_id"])
    connection.send_result(msg["id"], coord.history(msg["room_id"], msg["range"]))


# --- Zeitpläne -------------------------------------------------------------------------------------
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_PREFIX + "plan_create",
        vol.Required("room_id"): str,
        vol.Optional("name"): str,
        vol.Optional("template"): vol.In(tuple(TEMPLATES)),
        vol.Optional("copy_from"): str,
        vol.Optional("activate", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_plan_create(hass, connection, msg, coord) -> None:
    """Neuer Plan: leer, aus ``template`` oder als Kopie von ``copy_from`` (Plan-ID desselben Raums)."""
    plan = await coord.async_plan_create(msg["room_id"], msg.get("name"), msg.get("template"), msg.get("copy_from"), msg["activate"])
    connection.send_result(msg["id"], {"plan_id": plan["id"], "name": plan["name"]})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_PREFIX + "plan_update",
        vol.Required("room_id"): str,
        vol.Required("plan_id"): str,
        vol.Optional("name"): str,
        vol.Optional("levels"): dict,
        vol.Optional("schedule"): list,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_plan_update(hass, connection, msg, coord) -> None:
    """Plan umbenennen und/oder Stufen und Wochenplan ändern (Stufen als Teil-Update)."""
    await coord.async_plan_update(msg["room_id"], msg["plan_id"], msg.get("name"), msg.get("levels"), msg.get("schedule"))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "plan_delete", vol.Required("room_id"): str, vol.Required("plan_id"): str, vol.Optional("replace_with"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_plan_delete(hass, connection, msg, coord) -> None:
    """Plan löschen.  Der letzte Plan nicht; der aktive nur mit ``replace_with`` (wird dann aktiviert)."""
    await coord.async_plan_delete(msg["room_id"], msg["plan_id"], msg.get("replace_with"))
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "plan_activate", vol.Required("room_id"): str, vol.Required("plan_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_plan_activate(hass, connection, msg, coord) -> None:
    await coord.async_plan_activate(msg["room_id"], msg["plan_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "scene", vol.Required("scene"): vol.In(tuple(SCENES)), vol.Optional("rooms"): [str]}
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_scene(hass, connection, msg, coord) -> None:
    """Gute Nacht / Guten Morgen für die gewählten Räume (``rooms``, sonst Auswahl der Haus-Einstellungen, sonst alle)."""
    connection.send_result(msg["id"], await coord.async_scene(msg["scene"], msg.get("rooms")))
