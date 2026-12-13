"""Exécution des actions demandées depuis la plateforme."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import OPT_REMOTE, OPT_SENSITIVE, RESTARTING_UPDATES, SENSITIVE_ACTIONS

UPDATE_FEATURE_BACKUP = 8  # UpdateEntityFeature.BACKUP

_LOGGER = logging.getLogger(__name__)

# (ok, message) ; « ack » envoie le résultat avant une action qui coupe Home Assistant.
Ack = Callable[[bool, str], Awaitable[None]]


class Refused(Exception):
    pass


async def _check_config(hass: HomeAssistant) -> str | None:
    """Renvoie les erreurs de configuration, ou None si elle est valide."""
    from homeassistant.helpers.check_config import async_check_ha_config_file
    result = await async_check_ha_config_file(hass)
    if result.errors:
        return "; ".join(str(e.message) for e in result.errors)[:1500]
    return None


async def _backup(hass: HomeAssistant) -> str:
    if hass.services.has_service("backup", "create_automatic"):
        # Sauvegarde avec les réglages automatiques : mêmes emplacements (dont le NAS).
        await hass.services.async_call("backup", "create_automatic", blocking=True)
        return "Sauvegarde créée et envoyée aux emplacements configurés"
    if hass.services.has_service("hassio", "backup_full"):
        await hass.services.async_call("hassio", "backup_full", {"name": "ICM Supervision"}, blocking=True)
        return "Sauvegarde complète créée"
    if hass.services.has_service("backup", "create"):
        await hass.services.async_call("backup", "create", blocking=True)
        return "Sauvegarde créée"
    raise Refused("Aucun service de sauvegarde disponible sur ce Home Assistant")


async def execute(hass: HomeAssistant, options: dict, action: str, params: dict[str, Any],
                  ack: Ack, refresh: Callable[[], Awaitable[None]]) -> tuple[bool, str] | None:
    """Exécute une action. Renvoie (ok, message), ou None si le résultat a déjà été envoyé."""
    if not options.get(OPT_REMOTE, False):
        return False, "Actions à distance désactivées dans ce Home Assistant"
    if action in SENSITIVE_ACTIONS and not options.get(OPT_SENSITIVE, True):
        return False, "Actions sensibles désactivées dans ce Home Assistant"

    try:
        if action == "agent.refresh":
            await refresh()
            return True, "Informations envoyées"

        if action == "backup.create":
            return True, await _backup(hass)

        if action == "config.check":
            errors = await _check_config(hass)
            return (False, f"Configuration invalide : {errors}") if errors else (True, "Configuration valide")

        if action == "config.reload":
            errors = await _check_config(hass)
            if errors:
                return False, f"Rechargement annulé, configuration invalide : {errors}"
            if hass.services.has_service("homeassistant", "reload_all"):
                await hass.services.async_call("homeassistant", "reload_all", blocking=True)
            else:
                await hass.services.async_call("homeassistant", "reload_core_config", blocking=True)
            await refresh()
            return True, "Configuration YAML rechargée"

        if action == "integration.reload":
            entry_id = str(params.get("entry_id", ""))
            if hass.config_entries.async_get_entry(entry_id) is None:
                return False, "Intégration introuvable"
            ok = await hass.config_entries.async_reload(entry_id)
            await refresh()
            return (True, "Rechargée") if ok else (False, "Toujours en erreur après rechargement")

        if action in ("addon.start", "addon.stop", "addon.restart"):
            service = {"addon.start": "addon_start", "addon.stop": "addon_stop",
                       "addon.restart": "addon_restart"}[action]
            await hass.services.async_call("hassio", service, {"addon": str(params.get("slug", ""))},
                                           blocking=True)
            await refresh()
            return True, "Fait"

        if action == "update.install":
            entity_id = str(params.get("entity_id", ""))
            if not entity_id.startswith("update.") or hass.states.get(entity_id) is None:
                return False, "Mise à jour introuvable"
            data = {"entity_id": entity_id}
            if params.get("backup"):
                state = hass.states.get(entity_id)
                features = int(state.attributes.get("supported_features") or 0) if state else 0
                if features & UPDATE_FEATURE_BACKUP:
                    data["backup"] = True  # sauvegarde intégrée à la mise à jour
                else:
                    # Mise à jour sans sauvegarde intégrée (HACS, intégrations…) : sauvegarde complète avant.
                    await _backup(hass)
            if entity_id in RESTARTING_UPDATES:
                await ack(True, "Installation lancée ; Home Assistant va redémarrer")
                await hass.services.async_call("update", "install", data, blocking=False)
                return None
            await hass.services.async_call("update", "install", data, blocking=True)
            await refresh()
            return True, "Mise à jour installée"

        if action == "ha.restart":
            errors = await _check_config(hass)
            if errors:
                return False, f"Redémarrage annulé, configuration invalide : {errors}"
            await ack(True, "Configuration valide ; redémarrage lancé")
            await hass.services.async_call("homeassistant", "restart", blocking=False)
            return None

        if action == "host.reboot":
            if not hass.services.has_service("hassio", "host_reboot"):
                return False, "Redémarrage de la machine impossible (pas de Superviseur)"
            await ack(True, "Redémarrage de la machine lancé")
            await hass.services.async_call("hassio", "host_reboot", blocking=False)
            return None

        return False, f"Action inconnue de cette version de l'intégration : {action}"
    except Refused as exc:
        return False, str(exc)
    except HomeAssistantError as exc:
        return False, str(exc) or exc.__class__.__name__
    except Exception as exc:  # noqa: BLE001 - le résultat doit toujours remonter
        _LOGGER.exception("Échec de l'action %s", action)
        return False, f"Erreur : {exc}"
