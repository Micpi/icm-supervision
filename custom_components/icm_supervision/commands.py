"""Exécution des actions demandées depuis la plateforme."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import maintenance
from .const import AI_ACTIONS, OPT_AI, OPT_REMOTE, OPT_SENSITIVE, RESTARTING_UPDATES, SENSITIVE_ACTIONS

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


def _int(params: dict, key: str, default: int) -> int:
    try:
        return int(params.get(key, default))
    except (TypeError, ValueError):
        return default


async def _ai(hass: HomeAssistant, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
    """Maintenance par IA : (ok, message, données)."""
    root = Path(hass.config.config_dir)
    if action == "logs.read":
        source = str(params.get("source") or "core")
        boot = params.get("boot")
        lines = await maintenance.read_logs(hass, source, _int(params, "lines", 200), str(params.get("slug") or ""),
                                            int(boot) if boot not in (None, "") else None)
        lines = maintenance.filter_logs(lines, str(params.get("contains") or ""))
        return True, f"{len(lines)} ligne(s) du journal {source}", {"source": source, "lignes": lines}
    if action == "states.read":
        data = maintenance.states(hass, str(params.get("filter") or "*"),
                                  max(1, min(maintenance.MAX_STATES, _int(params, "limit", 200))))
        return True, f"{data['total']} entité(s)", data
    if action == "files.list":
        data = await hass.async_add_executor_job(maintenance.list_dir, root, str(params.get("path") or ""))
        return True, f"{len(data['elements'])} élément(s)", data
    if action == "files.read":
        data = await hass.async_add_executor_job(maintenance.read_file, root, str(params.get("path") or ""))
        return True, f"{data['taille']} octets" + (" (secrets masqués)" if data["masque"] else ""), data
    if action in ("files.write", "files.restore"):
        rel = str(params.get("path") or "")
        if action == "files.write":
            path, old, copy = await hass.async_add_executor_job(
                maintenance.write_file, root, rel, str(params.get("content") or ""), str(params.get("sha256") or ""))
        else:
            path, old, copy = await hass.async_add_executor_job(
                maintenance.restore_file, root, rel, str(params.get("backup") or ""))
        if path.suffix.lower() in (".yaml", ".yml"):
            errors = await _check_config(hass)
            if errors:
                await hass.async_add_executor_job(maintenance.undo, root, path, old, copy)
                return False, f"Configuration invalide, fichier remis comme avant : {errors}", {"erreurs": errors}
        done = "Fichier restauré" if action == "files.restore" else ("Fichier modifié" if old is not None else "Fichier créé")
        note = " ; configuration valide" if path.suffix.lower() in (".yaml", ".yml") else ""
        return True, f"{done}{note}. Rechargez ou redémarrez pour l'appliquer.", {"copie": copy}
    if action == "service.call":
        data = params.get("data") if isinstance(params.get("data"), dict) else {}
        target = params.get("target") if isinstance(params.get("target"), dict) else {}
        out = await maintenance.call_service(hass, str(params.get("domain") or ""), str(params.get("service") or ""),
                                             data, target)
        return True, f"Service {out['service']} appelé", out
    return False, "Action inconnue", None


async def execute(hass: HomeAssistant, options: dict, action: str, params: dict[str, Any],
                  ack: Ack, refresh: Callable[[], Awaitable[None]]) -> tuple | None:
    """Exécute une action. Renvoie (ok, message) ou (ok, message, données), ou None si le
    résultat a déjà été envoyé."""
    if not options.get(OPT_REMOTE, False):
        return False, "Actions à distance désactivées dans ce Home Assistant"
    if action in SENSITIVE_ACTIONS and not options.get(OPT_SENSITIVE, True):
        return False, "Actions sensibles désactivées dans ce Home Assistant"
    if action in AI_ACTIONS:
        if not options.get(OPT_AI, False):
            return False, "Maintenance par IA désactivée dans ce Home Assistant (options de l'intégration)"
        try:
            return await _ai(hass, action, params)
        except maintenance.MaintenanceError as exc:
            return False, str(exc)
        except HomeAssistantError as exc:
            return False, str(exc) or exc.__class__.__name__
        except Exception as exc:  # noqa: BLE001 - le résultat doit toujours remonter
            _LOGGER.exception("Échec de l'action %s", action)
            return False, f"Erreur : {exc}"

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
