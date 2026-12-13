"""Réglage automatique des sauvegardes de Home Assistant vers le NAS ICM.

Fait une seule fois par installation (option « Envoyer les sauvegardes au NAS ICM ») :

- l'emplacement « NAS ICM » est ajouté aux sauvegardes automatiques et l'ancien envoi par
  l'intégration Synology DSM est retiré (pas de doublon dans le dossier du NAS) ;
- si les sauvegardes automatiques n'ont jamais été réglées, elles le sont : chaque jour, avec
  une clé de chiffrement générée ici et 3 copies conservées.

La clé de chiffrement est transmise au coffre de la plateforme (option « Transmettre la clé de
chiffrement ») : seule son empreinte circule dans les rapports, la clé n'est envoyée que si
la plateforme ne la connaît pas encore.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import string
from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_BACKUP_CONFIGURED, DOMAIN, OPT_AUTO_CONFIG, OPT_BACKUP_AGENT, OPT_SEND_KEY

_LOGGER = logging.getLogger(__name__)
SYNOLOGY_PREFIX = "synology_dsm."
DEFAULT_COPIES = 3


def _manager(hass: HomeAssistant) -> Any | None:
    manager = hass.data.get("backup")
    return manager if hasattr(manager, "config") else None


def backup_password(hass: HomeAssistant) -> str | None:
    manager = _manager(hass)
    try:
        return manager.config.data.create_backup.password if manager else None
    except AttributeError:
        return None


def fingerprint(key: str) -> str:
    return hashlib.sha256(key.strip().encode("utf-8")).hexdigest()[:16]


def new_password() -> str:
    """Clé au format de Home Assistant : 7 groupes de 4 caractères."""
    alphabet = string.ascii_uppercase + string.digits
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(7))


def agent_id(entry) -> str:
    return f"{DOMAIN}.{entry.entry_id}"


def plan(agent_ids: list[str], own: str) -> list[str]:
    """Emplacements des sauvegardes automatiques après la bascule vers le NAS ICM."""
    result = [a for a in agent_ids if not a.startswith(SYNOLOGY_PREFIX)]
    if own not in result:
        result.append(own)
    return result


async def async_configure(hass: HomeAssistant, entry) -> str | None:
    """Bascule les sauvegardes automatiques vers le NAS ICM. Renvoie un résumé, ou None."""
    opts = entry.options
    if not (opts.get(OPT_BACKUP_AGENT, True) and opts.get(OPT_AUTO_CONFIG, True)):
        return None
    if entry.data.get(CONF_BACKUP_CONFIGURED):
        return None
    manager = _manager(hass)
    if manager is None:
        return None
    own = agent_id(entry)
    for _ in range(60):  # l'emplacement est déclaré juste après le chargement de l'intégration
        if own in getattr(manager, "backup_agents", {}):
            break
        await asyncio.sleep(1)
    else:
        _LOGGER.warning("Emplacement NAS ICM non déclaré à Home Assistant : réglage automatique reporté")
        return None

    data = manager.config.data
    current = list(data.create_backup.agent_ids)
    changes: dict[str, Any] = {}
    agents = plan(current, own)
    summary = []
    if agents != current:
        changes["create_backup"] = {"agent_ids": agents}
        removed = [a for a in current if a.startswith(SYNOLOGY_PREFIX)]
        summary.append("NAS ICM ajouté" + (" et Synology DSM retiré" if removed else ""))
    if not getattr(data, "automatic_backups_configured", True) or not data.create_backup.password:
        changes.setdefault("create_backup", {"agent_ids": agents})
        changes["create_backup"].update({"password": data.create_backup.password or new_password(),
                                         "include_database": True, "include_all_addons": True})
        try:
            from homeassistant.components.backup.config import ScheduleRecurrence
            daily: Any = ScheduleRecurrence.DAILY  # Home Assistant compare avec « is »
        except ImportError:  # pragma: no cover
            daily = "daily"
        changes["schedule"] = {"recurrence": daily, "time": None, "days": []}
        changes["retention"] = {"copies": DEFAULT_COPIES, "days": None}
        if hasattr(data, "automatic_backups_configured"):
            changes["automatic_backups_configured"] = True
        summary.append("sauvegardes automatiques quotidiennes chiffrées activées")
    if changes:
        manager.config.update(**changes)
        _LOGGER.info("Sauvegardes réglées pour le NAS ICM : %s", ", ".join(summary))
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_BACKUP_CONFIGURED: True})
    return ", ".join(summary) or None


async def async_sync_key(hass: HomeAssistant, entry, client, known_fp: str | None) -> bool:
    """Transmet la clé de chiffrement si la plateforme ne la connaît pas. Renvoie True si envoyée."""
    if not entry.options.get(OPT_SEND_KEY, True):
        return False
    key = backup_password(hass)
    if not key or fingerprint(key) == known_fp:
        return False
    await client.send_backup_key(key)
    _LOGGER.info("Clé de chiffrement des sauvegardes transmise au coffre de la plateforme")
    return True
