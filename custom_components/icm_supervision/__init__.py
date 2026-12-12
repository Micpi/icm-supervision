"""ICM Supervision : supervision de ce Home Assistant par la plateforme ICM.

Le Home Assistant contacte la plateforme toutes les 30 secondes (aucun port à ouvrir),
envoie un rapport complet toutes les 5 minutes et exécute les actions demandées.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .agent import Agent
from .const import DOMAIN

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type IcmConfigEntry = ConfigEntry[Agent]


async def async_setup(hass: HomeAssistant, _config: ConfigType) -> bool:
    # Chargée au démarrage de Home Assistant : sert d'heure de démarrage.
    hass.data.setdefault(f"{DOMAIN}_started_at", dt_util.utcnow().isoformat())
    return True


async def async_setup_entry(hass: HomeAssistant, entry: IcmConfigEntry) -> bool:
    agent = Agent(hass, entry)
    entry.runtime_data = agent
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await agent.async_start()
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    return True


async def _options_updated(hass: HomeAssistant, entry: IcmConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: IcmConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
