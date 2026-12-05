"""Knöpfe „Gute Nacht“ und „Guten Morgen“ (für Automationen und Sprachassistenten)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SCENES
from .coordinator import AuraKlimaCoordinator

HOUSE_DEVICE = "_house"  # führender Unterstrich: kann nie eine Raum-ID sein


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coord: AuraKlimaCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities(AuraSceneButton(coord, scene) for scene in SCENES)


class AuraSceneButton(ButtonEntity):
    """Wirkt wie der Knopf der Oberfläche: Räume aus den Haus-Einstellungen, Stufe bis zur nächsten Schaltung."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: AuraKlimaCoordinator, scene: str) -> None:
        self.coordinator = coordinator
        self._scene = scene
        self._attr_translation_key = scene
        self._attr_unique_id = f"_{scene}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, HOUSE_DEVICE)}, name="Aura Klima", manufacturer="Aura", model="Haus")

    async def async_press(self) -> None:
        await self.coordinator.async_scene(self._scene)
