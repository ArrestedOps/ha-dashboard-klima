"""Gemeinsame Basis der Raum-Entitäten."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import AuraKlimaCoordinator


class AuraRoomEntity(Entity):
    """Eine Entität eines Raums; Gerät „Aura <Raum>“."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: AuraKlimaCoordinator, room_id: str, key: str) -> None:
        self.coordinator = coordinator
        self.room_id = room_id
        self._attr_unique_id = f"{room_id}_{key}"

    @property
    def room(self) -> dict[str, Any]:
        return self.coordinator.rooms[self.room_id]

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.room_id)},
            name=f"Aura {self.room['name']}",
            manufacturer="Aura",
            model="Raumregelung",
        )

    @property
    def available(self) -> bool:
        return self.room_id in self.coordinator.rooms

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.coordinator.async_add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        if self.room_id in self.coordinator.rooms:
            self.async_write_ha_state()
