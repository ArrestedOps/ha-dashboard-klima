"""Sensoren je Raum: Soll, aktive Stufe, Status."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, STATUS_CODES
from .coordinator import AuraKlimaCoordinator
from .entity import AuraRoomEntity

LEVEL_OPTIONS = ["nacht", "eco", "komfort", "kuehl", "frost", "boost", "manuell"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coord: AuraKlimaCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    known: set[str] = set()

    def _sync() -> None:
        new_ids = [rid for rid in coord.rooms if rid not in known]
        ents: list[AuraRoomEntity] = []
        for rid in new_ids:
            ents += [AuraSollSensor(coord, rid), AuraLevelSensor(coord, rid), AuraStatusSensor(coord, rid)]
        known.update(new_ids)
        known.intersection_update(coord.rooms)
        if ents:
            async_add_entities(ents)

    _sync()
    entry.async_on_unload(coord.async_add_room_listener(_sync))


class AuraSollSensor(AuraRoomEntity, SensorEntity):
    _attr_translation_key = "target"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: AuraKlimaCoordinator, room_id: str) -> None:
        super().__init__(coordinator, room_id, "target")

    @property
    def native_value(self) -> float | None:
        dec = self.coordinator.decisions.get(self.room_id)
        return dec.target if dec else None


class AuraLevelSensor(AuraRoomEntity, SensorEntity):
    _attr_translation_key = "level"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = LEVEL_OPTIONS

    def __init__(self, coordinator: AuraKlimaCoordinator, room_id: str) -> None:
        super().__init__(coordinator, room_id, "level")

    @property
    def native_value(self) -> str | None:
        dec = self.coordinator.decisions.get(self.room_id)
        return dec.level if dec else None


class AuraStatusSensor(AuraRoomEntity, SensorEntity):
    _attr_translation_key = "state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(STATUS_CODES)

    def __init__(self, coordinator: AuraKlimaCoordinator, room_id: str) -> None:
        super().__init__(coordinator, room_id, "state")

    @property
    def native_value(self) -> str | None:
        dec = self.coordinator.decisions.get(self.room_id)
        return dec.state if dec else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        dec = self.coordinator.decisions.get(self.room_id)
        if not dec:
            return {}
        return {"reasons": dec.reasons, "warnings": dec.warnings, "source": dec.source_now, "ac_mode": dec.ac_mode}
