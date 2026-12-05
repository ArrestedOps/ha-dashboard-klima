"""climate.aura_<raum>: Soll/Betriebsart/Boost eines Raums."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    PRESET_BOOST,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, FROST_TEMP, ST_COOL, ST_HEAT, ST_OFF
from .coordinator import AuraKlimaCoordinator
from .entity import AuraRoomEntity
from .model import active_plan

# Ab HA 2026.11 heißen die Temperatur-Eigenschaften der ClimateEntity ``native_*`` (die alten Namen warnen).
# hacs.json erlaubt noch 2026.1, wo es die neuen Namen nicht gibt: Der Zweig wird beim Import gewählt.
NATIVE_TEMPERATURE = hasattr(ClimateEntity, "native_current_temperature")

_MODE_TO_HVAC = {"auto": HVACMode.AUTO, "manual": HVACMode.HEAT, "off": HVACMode.OFF}
_HVAC_TO_MODE = {v: k for k, v in _MODE_TO_HVAC.items()}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coord: AuraKlimaCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    known: set[str] = set()

    def _sync() -> None:
        new = [AuraRoomClimate(coord, rid) for rid in coord.rooms if rid not in known]
        known.update(e.room_id for e in new)
        known.intersection_update(coord.rooms)
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coord.async_add_room_listener(_sync))


class AuraRoomClimate(AuraRoomEntity, ClimateEntity):
    _attr_name = None
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = [PRESET_BOOST]
    _attr_min_temp = FROST_TEMP
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: AuraKlimaCoordinator, room_id: str) -> None:
        super().__init__(coordinator, room_id, "climate")

    @property
    def _dec(self):
        return self.coordinator.decisions.get(self.room_id)

    @property
    def hvac_mode(self) -> HVACMode:
        return _MODE_TO_HVAC[self.room["mode"]]

    @property
    def hvac_action(self) -> HVACAction | None:
        dec = self._dec
        if dec is None:
            return None
        if dec.state == ST_OFF:
            return HVACAction.OFF
        if dec.state == ST_COOL:
            return HVACAction.COOLING
        return HVACAction.HEATING if dec.state == ST_HEAT else HVACAction.IDLE

    def _current(self) -> float | None:
        return self.coordinator.status.get(self.room_id, {}).get("temp")

    def _target(self) -> float | None:
        dec = self._dec
        return dec.target if dec else None

    if NATIVE_TEMPERATURE:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

        @property
        def native_current_temperature(self) -> float | None:
            return self._current()

        @property
        def native_target_temperature(self) -> float | None:
            return self._target()

    else:  # HA vor 2026.11
        _attr_temperature_unit = UnitOfTemperature.CELSIUS

        @property
        def current_temperature(self) -> float | None:
            return self._current()

        @property
        def target_temperature(self) -> float | None:
            return self._target()

    @property
    def preset_mode(self) -> str:
        return PRESET_BOOST if self.coordinator.runtime.get(self.room_id, {}).get("boost_until") else PRESET_NONE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.room_status(self.room_id)
        attrs = {k: st.get(k) for k in ("level", "state", "reasons", "warnings", "source_now", "next_at", "next_level", "until") if k in st}
        attrs["plan"] = active_plan(self.room)["name"]
        return attrs

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (t := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self.coordinator.async_set_target(self.room_id, t)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.async_set_mode(self.room_id, _HVAC_TO_MODE[hvac_mode])

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.coordinator.async_boost(self.room_id, preset_mode == PRESET_BOOST)

    async def async_turn_on(self) -> None:
        await self.coordinator.async_set_mode(self.room_id, "auto")

    async def async_turn_off(self) -> None:
        await self.coordinator.async_set_mode(self.room_id, "off")
