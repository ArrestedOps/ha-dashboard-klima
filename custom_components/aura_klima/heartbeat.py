"""Heartbeat: periodischer HTTP-Ping an einen externen Dienst (healthchecks.io-kompatibel)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

import aiohttp
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

_LOGGER = logging.getLogger(__name__)


class Heartbeat:
    """Ruft ``house["heartbeat_url"]`` im eingestellten Takt per GET auf."""

    def __init__(self, hass: HomeAssistant, get_house: Callable[[], dict]) -> None:
        self.hass = hass
        self._get_house = get_house
        self._unsub: CALLBACK_TYPE | None = None
        self._minutes: int | None = None
        self.last_ok: bool | None = None

    def reschedule(self) -> None:
        """Nach Änderung der Haus-Einstellungen aufrufen."""
        house = self._get_house()
        minutes = int(house.get("heartbeat_minutes") or 5)
        if self._unsub and self._minutes == minutes:
            return
        self.stop()
        self._minutes = minutes
        self._unsub = async_track_time_interval(self.hass, self._ping, timedelta(minutes=minutes))

    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def _ping(self, _now: datetime | None = None) -> bool:
        url = self._get_house().get("heartbeat_url")
        if not url:
            return False
        try:
            session = async_get_clientsession(self.hass)
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                self.last_ok = resp.status < 400
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("Heartbeat fehlgeschlagen: %s", err)
            self.last_ok = False
        return bool(self.last_ok)
