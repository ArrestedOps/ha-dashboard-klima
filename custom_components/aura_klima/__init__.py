"""Aura Klima – eigene Heizungs- und Klimasteuerung."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import CoreState, Event, HomeAssistant

from . import websocket_api
from .const import DOMAIN
from .coordinator import AuraKlimaCoordinator
from .heartbeat import Heartbeat

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    websocket_api.async_register(hass)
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
