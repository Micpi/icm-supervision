"""Connexion à la plateforme."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import IcmConfigEntry
from .entity import IcmEntity


async def async_setup_entry(hass: HomeAssistant, entry: IcmConfigEntry, add: AddEntitiesCallback) -> None:
    add([IcmConnected(entry.runtime_data, "connected")])


class IcmConnected(IcmEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        return self.agent.connected

    @property
    def extra_state_attributes(self) -> dict:
        return {"last_error": self.agent.last_error}
