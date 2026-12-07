"""WebSocket-Befehle für die Oberfläche (``aura_klima/...``).

Lesen darf jeder angemeldete Nutzer.  Schreiben richtet sich nach den Rechten im Haus (``house.permissions``):
**Bedienen** (``operate``: ``room_action``, ``plan_activate``, ``scene``, Haus-Plan über ``save_house``) und
**Einrichten** (``configure``: ``save_room``, ``delete_room``, ``copy_plan``, ``plan_*``, ``save_house``).  Je Stufe
„alle“, „nur Admins“ oder „ausgewählte Benutzer“; Admins dürfen immer.  Die Rechte selbst ändern nur Admins
(``save_permissions``, ``list_users``).
"""

from __future__ import annotations

from functools import wraps
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, HEAT_LEVELS, MODES, SCENES, SOURCES, WS_PREFIX
from .coordinator import AuraKlimaCoordinator
from .model import TEMPLATES, ModelError, default_permissions, has_permission


# Texte für „unauthorized“ (die Oberfläche zeigt sie freundlich an)
_DENIED = {
    "operate": "Du darfst Temperatur und Modus hier nicht ändern. Ein Administrator kann das in den Aura-Klima-Einstellungen erlauben.",
    "configure": "Du darfst Zeitpläne und Räume hier nicht bearbeiten. Ein Administrator kann das in den Aura-Klima-Einstellungen erlauben.",
}
# ``save_house`` mit nur diesen Feldern ist Bedienen (Haus-Plan Normal/Urlaub), alles andere Einrichten
_HOUSE_OPERATE_KEYS = {"plan", "vacation_until"}


def _coordinator(hass: HomeAssistant) -> AuraKlimaCoordinator | None:
    for data in hass.data.get(DOMAIN, {}).values():
        return data["coordinator"]
    return None


def _perms(hass: HomeAssistant) -> dict[str, Any]:
    coord = _coordinator(hass)
    return (coord.house.get("permissions") if coord else None) or default_permissions()


def _check(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any], level: str) -> bool:
    """Darf diese Verbindung die Stufe ``operate``/``configure``?  Sonst Fehler ``unauthorized`` senden und ``False`` liefern."""
    user = connection.user
    if user is not None and has_permission(_perms(hass), level, user.id, bool(user.is_admin)):
        return True
    connection.send_error(msg["id"], "unauthorized", _DENIED[level])
    return False


def _me(hass: HomeAssistant, connection: websocket_api.ActiveConnection) -> dict[str, Any]:
    user, perms = connection.user, _perms(hass)
    uid, admin = (user.id, bool(user.is_admin)) if user is not None else (None, False)
    return {
        "id": uid,
        "is_admin": admin,
        "can_operate": has_permission(perms, "operate", uid, admin),
        "can_configure": has_permission(perms, "configure", uid, admin),
    }


def _personal(hass: HomeAssistant, connection: websocket_api.ActiveConnection, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Snapshot für eine Verbindung: dazu ``me``; Nicht-Admins sehen in den Rechten keine Benutzerlisten."""
    out = {**snapshot, "me": _me(hass, connection)}
    if not out["me"]["is_admin"]:
        perms = snapshot["house"].get("permissions") or default_permissions()
        out["house"] = {**snapshot["house"], "permissions": {level: {"mode": rule["mode"]} for level, rule in perms.items()}}
    return out


def _needs(level: str):
    """Ersetzt ``require_admin``: der Befehl läuft nur, wenn die Rechte der Stufe es erlauben."""

    def decorator(func):
        @wraps(func)
        def wrapper(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
            if _check(hass, connection, msg, level):
                func(hass, connection, msg)

        return wrapper

    return decorator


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
    for cmd in (ws_get, ws_subscribe, ws_save_room, ws_delete_room, ws_save_house, ws_room_action, ws_copy_plan, ws_history, ws_plan_create, ws_plan_update, ws_plan_delete, ws_plan_activate, ws_scene, ws_save_permissions, ws_list_users):
        websocket_api.async_register_command(hass, cmd)


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "get"})
@websocket_api.async_response
@_with_coord
async def ws_get(hass, connection, msg, coord) -> None:
    connection.send_result(msg["id"], _personal(hass, connection, coord.snapshot()))


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "subscribe"})
@websocket_api.async_response
@_with_coord
async def ws_subscribe(hass, connection, msg, coord) -> None:
    msg_id = msg["id"]

    @callback
    def _push(snapshot: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, _personal(hass, connection, snapshot)))

    connection.subscriptions[msg_id] = coord.async_subscribe(msg_id, _push)
    connection.send_result(msg_id)
    _push(coord.snapshot())


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "save_room", vol.Required("room"): dict, vol.Optional("template", default="wohnraum"): str}
)
@_needs("configure")
@websocket_api.async_response
@_with_coord
async def ws_save_room(hass, connection, msg, coord) -> None:
    room = await coord.async_save_room(msg["room"], msg["template"])
    connection.send_result(msg["id"], {"id": room["id"]})


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "delete_room", vol.Required("room_id"): str})
@_needs("configure")
@websocket_api.async_response
@_with_coord
async def ws_delete_room(hass, connection, msg, coord) -> None:
    await coord.async_delete_room(msg["room_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "save_house", vol.Required("house"): dict})
@websocket_api.async_response
@_with_coord
async def ws_save_house(hass, connection, msg, coord) -> None:
    """Haus-Einstellungen.  Nur ``plan``/``vacation_until`` (Haus-Plan Normal/Urlaub) ist Bedienen, alles andere Einrichten.
    Rechte (``permissions``) ändert dieser Befehl nie, dafür gibt es ``save_permissions``."""
    if not _check(hass, connection, msg, "operate" if set(msg["house"]) <= _HOUSE_OPERATE_KEYS else "configure"):
        return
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
@_needs("operate")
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
@_needs("configure")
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
@_needs("configure")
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
@_needs("configure")
@websocket_api.async_response
@_with_coord
async def ws_plan_update(hass, connection, msg, coord) -> None:
    """Plan umbenennen und/oder Stufen und Wochenplan ändern (Stufen als Teil-Update)."""
    await coord.async_plan_update(msg["room_id"], msg["plan_id"], msg.get("name"), msg.get("levels"), msg.get("schedule"))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "plan_delete", vol.Required("room_id"): str, vol.Required("plan_id"): str, vol.Optional("replace_with"): str}
)
@_needs("configure")
@websocket_api.async_response
@_with_coord
async def ws_plan_delete(hass, connection, msg, coord) -> None:
    """Plan löschen.  Der letzte Plan nicht; der aktive nur mit ``replace_with`` (wird dann aktiviert)."""
    await coord.async_plan_delete(msg["room_id"], msg["plan_id"], msg.get("replace_with"))
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "plan_activate", vol.Required("room_id"): str, vol.Required("plan_id"): str})
@_needs("operate")
@websocket_api.async_response
@_with_coord
async def ws_plan_activate(hass, connection, msg, coord) -> None:
    await coord.async_plan_activate(msg["room_id"], msg["plan_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS_PREFIX + "scene", vol.Required("scene"): vol.In(tuple(SCENES)), vol.Optional("rooms"): [str]}
)
@_needs("operate")
@websocket_api.async_response
@_with_coord
async def ws_scene(hass, connection, msg, coord) -> None:
    """Gute Nacht / Guten Morgen für die gewählten Räume (``rooms``, sonst Auswahl der Haus-Einstellungen, sonst alle)."""
    connection.send_result(msg["id"], await coord.async_scene(msg["scene"], msg.get("rooms")))


# --- Rechte (nur Administratoren) --------------------------------------------------------------------------
@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "save_permissions", vol.Required("permissions"): dict})
@websocket_api.require_admin
@websocket_api.async_response
@_with_coord
async def ws_save_permissions(hass, connection, msg, coord) -> None:
    """Rechte setzen: ``{operate: {mode, users?}, configure: {mode, users?}}`` (eine Stufe genügt); Antwort: der neue Stand."""
    connection.send_result(msg["id"], await coord.async_save_permissions(msg["permissions"]))


@websocket_api.websocket_command({vol.Required("type"): WS_PREFIX + "list_users"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_list_users(hass, connection, msg) -> None:
    """Aktive Benutzer ohne Systembenutzer, für die Auswahl „Ausgewählte Benutzer“."""
    users = [u for u in await hass.auth.async_get_users() if u.is_active and not u.system_generated]
    users.sort(key=lambda u: (u.name or "").casefold())
    connection.send_result(msg["id"], [{"id": u.id, "name": u.name, "is_admin": bool(u.is_admin)} for u in users])
