"""Base des entités : un appareil « ICM Supervision » par inscription."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .agent import Agent
from .const import CONF_URL, DOMAIN, SIGNAL_STATE, VERSION


class IcmEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, agent: Agent, key: str) -> None:
        self.agent = agent
        self._attr_unique_id = f"{agent.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, agent.entry.entry_id)}, name="ICM Supervision", manufacturer="ICM",
            model="Agent de supervision", sw_version=VERSION, entry_type=DeviceEntryType.SERVICE,
            configuration_url=agent.entry.data[CONF_URL],
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_STATE.format(self.agent.entry.entry_id), self.async_write_ha_state))
