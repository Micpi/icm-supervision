"""Dernier contact avec la plateforme."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import IcmConfigEntry
from .entity import IcmEntity


async def async_setup_entry(hass: HomeAssistant, entry: IcmConfigEntry, add: AddEntitiesCallback) -> None:
    add([IcmLastContact(entry.runtime_data, "last_contact")])


class IcmLastContact(IcmEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> datetime | None:
        return self.agent.last_contact
