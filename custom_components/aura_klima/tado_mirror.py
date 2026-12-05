"""tado-Spiegel (optional, Standard: aus).

Schnittstelle
-------------
``TadoMirror.push_plan(house, room)`` überträgt den Wochenplan eines Raums **einmal bei einer
Planänderung** in die tado-Cloud, damit tado bei einem HA-Ausfall denselben Plan weiterfährt.

Benötigt wird eine Aktion der Tado-CE-Integration, die einen Wochenplan für ein Thermostat/eine
Zone schreibt.  Nach unserem Kenntnisstand bietet Tado CE (Stand 12/2026) **keine** solche Aktion;
deshalb ist dieses Modul ein Stub: Der Dienstname steht in ``house["tado_service"]``
(Standard ``tado_ce.set_schedule``).  Ist der Dienst nicht registriert, wird nichts gesendet
und einmal eine Warnung geschrieben.  Erwartetes Datenformat des Dienstes::

    entity_id: climate.<tado-thermostat>
    schedule:
      - days: [0, 1, 2, 3, 4]      # 0 = Montag
        blocks:
          - {start: "06:00", end: "08:30", temperature: 21.0}

Zeiten sind lokale Uhrzeiten; Blöcke über Mitternacht werden an 24:00 geteilt.  Der Modus
„Handänderung bis nächster Block“ muss in tado selbst eingestellt werden.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build_payload(room: dict[str, Any]) -> list[dict[str, Any]]:
    """Plan als tado-Wochenplan (Temperaturen statt Stufen, Mitternacht geteilt)."""
    from .schedule import day_timeline

    out = []
    for group in room["schedule"]:
        blocks = [
            {"start": _hhmm(s), "end": _hhmm(e) if e < 1440 else "24:00", "temperature": room["levels"][lv if lv != "kuehl" else "eco"]}
            for s, e, lv, _cont, _i in day_timeline(group["blocks"])
        ]
        out.append({"days": group["days"], "blocks": blocks})
    return out


class TadoMirror:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._warned = False
        self.sent: list[tuple[str, list[dict[str, Any]]]] = []

    def supported(self, house: dict[str, Any]) -> bool:
        domain, _, service = house.get("tado_service", "tado_ce.set_schedule").partition(".")
        return self.hass.services.has_service(domain, service)

    async def push_plan(self, house: dict[str, Any], room: dict[str, Any]) -> bool:
        """Sendet den Plan an alle tado-Thermostate des Raums.  Gibt ``False`` zurück, wenn nichts ging."""
        if not house.get("tado_mirror"):
            return False
        if not self.supported(house):
            if not self._warned:
                _LOGGER.warning("tado-Spiegel aktiv, aber der Dienst %s existiert nicht – Plan wird nicht übertragen", house.get("tado_service"))
                self._warned = True
            return False
        domain, _, service = house["tado_service"].partition(".")
        payload = build_payload(room)
        for trv in room["devices"]["thermostats"]:
            if not trv.get("tado"):
                continue
            await self.hass.services.async_call(domain, service, {"entity_id": trv["entity_id"], "schedule": payload}, blocking=False)
            self.sent.append((trv["entity_id"], payload))
        return True
