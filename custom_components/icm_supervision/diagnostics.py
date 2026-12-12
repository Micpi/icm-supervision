"""Diagnostic téléchargeable depuis Home Assistant : le dernier rapport envoyé."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import IcmConfigEntry
from .const import CONF_CF_SECRET, CONF_TOKEN

TO_REDACT = {CONF_TOKEN, CONF_CF_SECRET, "uuid"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: IcmConfigEntry) -> dict[str, Any]:
    agent = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "connected": agent.connected, "last_error": agent.last_error,
        "last_contact": agent.last_contact.isoformat() if agent.last_contact else None,
        "ping_seconds": agent.ping_seconds, "full_minutes": agent.full_minutes,
        "last_report": async_redact_data(agent.last_payload or {}, TO_REDACT),
    }
