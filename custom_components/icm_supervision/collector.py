"""Collecte de l'état du Home Assistant pour la plateforme.

Les fonctions « summarize_* » sont pures (données simples en entrée) : elles se testent
sans Home Assistant. « collect_full » rassemble tout à partir de l'instance réelle.
Chaque bloc est indépendant : si une source manque (pas de Superviseur, pas de module
de sauvegarde, API interne modifiée), le bloc vaut None et le reste du rapport part.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

import aiohttp

from .const import MAX_BATTERIES, MAX_LOGS, MAX_UNAVAILABLE, VERSION

_LOGGER = logging.getLogger(__name__)

ERROR_STATES = {"setup_error", "setup_retry", "migration_error", "failed_unload"}
UPDATE_FEATURE_BACKUP = 8
BACKUP_SENSOR_KEYS = {
    "backup_manager_state": "manager_state",
    "last_attempted_automatic_backup": "last_attempted",
    "last_successful_automatic_backup": "last_successful",
    "next_scheduled_automatic_backup": "next_scheduled",
}
SYSTEMMONITOR_KEYS = {"processor_use": "cpu_percent", "memory_use_percent": "memory_percent",
                      "processor_temperature": "temperature"}


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value else None


def _float(value: Any) -> float | None:
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


# --- Fonctions pures ------------------------------------------------------

def summarize_states(states: Iterable[Any], platform_of: Callable[[str], str | None],
                     watched: Iterable[str] = ()) -> dict[str, Any]:
    """Entités indisponibles, piles, mises à jour, automatisations, entités suivies."""
    watched = set(watched)
    total = 0
    unavailable: list[dict] = []
    batteries: list[dict] = []
    updates: list[dict] = []
    autom = {"total": 0, "off": 0, "unavailable": []}
    watched_out: list[dict] = []

    for st in states:
        total += 1
        entity_id = st.entity_id
        domain = entity_id.split(".", 1)[0]
        attrs = st.attributes or {}
        name = attrs.get("friendly_name") or entity_id

        if entity_id in watched:
            watched_out.append({"entity_id": entity_id, "name": name, "state": st.state,
                                "unit": attrs.get("unit_of_measurement"), "last_changed": _iso(st.last_changed)})

        if st.state == "unavailable":
            unavailable.append({"entity_id": entity_id, "name": name, "integration": platform_of(entity_id),
                                "since": _iso(st.last_changed)})

        if attrs.get("device_class") == "battery":
            if domain == "sensor" and attrs.get("unit_of_measurement") == "%":
                level = _float(st.state)
                if level is not None:
                    batteries.append({"entity_id": entity_id, "name": name, "level": level, "low": False})
            elif domain == "binary_sensor" and st.state == "on":
                batteries.append({"entity_id": entity_id, "name": name, "level": None, "low": True})

        if domain == "update" and st.state == "on":
            features = int(attrs.get("supported_features") or 0)
            updates.append({
                "entity_id": entity_id, "title": attrs.get("title") or name,
                "installed": attrs.get("installed_version"), "latest": attrs.get("latest_version"),
                "in_progress": bool(attrs.get("in_progress")), "release_url": attrs.get("release_url"),
                "supports_backup": bool(features & UPDATE_FEATURE_BACKUP),
            })

        if domain == "automation":
            autom["total"] += 1
            if st.state == "off":
                autom["off"] += 1
            elif st.state == "unavailable":
                autom["unavailable"].append({"entity_id": entity_id, "name": name})

    unavailable.sort(key=lambda u: u["since"] or "", reverse=True)
    batteries.sort(key=lambda b: (not b["low"], b["level"] if b["level"] is not None else 0))
    return {
        "entities": {"total": total, "unavailable": len(unavailable),
                     "unavailable_list": unavailable[:MAX_UNAVAILABLE]},
        "batteries": batteries[:MAX_BATTERIES],
        "updates": updates,
        "automations": autom,
        "watched": sorted(watched_out, key=lambda w: w["entity_id"]),
    }


def summarize_entries(entries: Iterable[Any]) -> dict[str, Any]:
    """Intégrations configurées et celles qui ne démarrent pas."""
    total, errors = 0, []
    for entry in entries:
        if getattr(entry, "disabled_by", None):
            continue
        total += 1
        state = getattr(entry.state, "value", str(entry.state))
        if state in ERROR_STATES:
            errors.append({"entry_id": entry.entry_id, "domain": entry.domain, "title": entry.title,
                           "state": state, "reason": getattr(entry, "reason", None)})
    return {"total": total, "errors": errors}


def summarize_logs(records: Iterable[dict]) -> list[dict]:
    """Erreurs récentes de system_log (format de LogEntry.to_dict())."""
    out = []
    for r in records:
        level = str(r.get("level", "")).upper()
        if level not in ("ERROR", "CRITICAL"):
            continue
        message = r.get("message")
        if isinstance(message, list):
            message = message[-1] if message else ""
        ts = r.get("timestamp")
        out.append({"level": level, "name": r.get("name"), "message": str(message)[:300],
                    "count": r.get("count", 1),
                    "last": datetime.fromtimestamp(ts).astimezone().isoformat() if isinstance(ts, (int, float)) else None})
    out.sort(key=lambda r: r["last"] or "", reverse=True)
    return out[:MAX_LOGS]


# --- Superviseur (Home Assistant OS / Supervised) -------------------------

async def _supervisor(session: aiohttp.ClientSession, path: str) -> dict | None:
    host, token = os.environ.get("SUPERVISOR"), os.environ.get("SUPERVISOR_TOKEN")
    if not host or not token:
        return None
    try:
        async with session.get(f"http://{host}/{path}", headers={"Authorization": f"Bearer {token}"},
                               timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            return data.get("data") if isinstance(data, dict) else None
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None


async def collect_supervisor(session: aiohttp.ClientSession) -> dict[str, Any]:
    sup = await _supervisor(session, "supervisor/info")
    if sup is None:
        return {"supervisor": None, "os": None, "host": None, "core_stats": None, "addons": None}
    resolution = await _supervisor(session, "resolution/info") or {}
    os_info = await _supervisor(session, "os/info")
    host = await _supervisor(session, "host/info") or {}
    stats = await _supervisor(session, "core/stats") or {}
    addons = (await _supervisor(session, "addons") or {}).get("addons") or []
    return {
        "supervisor": {"version": sup.get("version"), "version_latest": sup.get("version_latest"),
                       "channel": sup.get("channel"), "healthy": sup.get("healthy"),
                       "supported": sup.get("supported"),
                       "unhealthy": resolution.get("unhealthy") or [],
                       "unsupported": resolution.get("unsupported") or []},
        "os": {"version": os_info.get("version"), "version_latest": os_info.get("version_latest"),
               "update_available": os_info.get("update_available"), "board": os_info.get("board")}
              if os_info else None,
        "host": {"hostname": host.get("hostname"), "operating_system": host.get("operating_system"),
                 "kernel": host.get("kernel"), "disk_total": host.get("disk_total"),
                 "disk_used": host.get("disk_used"), "disk_free": host.get("disk_free")},
        "core_stats": stats,
        "addons": [{"slug": a.get("slug"), "name": a.get("name"), "version": a.get("version"),
                    "version_latest": a.get("version_latest"), "update_available": a.get("update_available"),
                    "state": a.get("state")} for a in addons],
    }


# --- Collecte complète ----------------------------------------------------

async def collect_full(hass, options: dict, started_at: str | None) -> dict[str, Any]:
    from homeassistant.const import __version__ as ha_version
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import instance_id
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .const import OPT_REMOTE, OPT_SENSITIVE, OPT_WATCHED

    ent_reg = er.async_get(hass)

    def platform_of(entity_id: str) -> str | None:
        entry = ent_reg.async_get(entity_id)
        return entry.platform if entry else None

    payload: dict[str, Any] = {
        "kind": "full",
        "agent": {"version": VERSION, "remote_actions": options.get(OPT_REMOTE, True),
                  "sensitive_actions": options.get(OPT_SENSITIVE, True)},
    }

    installation_type = None
    try:
        from homeassistant.helpers.system_info import async_get_system_info
        installation_type = (await async_get_system_info(hass)).get("installation_type")
    except Exception:  # noqa: BLE001 - information facultative
        _LOGGER.debug("Type d'installation indisponible", exc_info=True)

    payload["ha"] = {
        "version": ha_version, "uuid": await instance_id.async_get(hass),
        "location_name": hass.config.location_name, "time_zone": hass.config.time_zone,
        "language": hass.config.language, "country": hass.config.country,
        "installation_type": installation_type, "started_at": started_at,
        "external_url": hass.config.external_url, "internal_url": hass.config.internal_url,
        "safe_mode": bool(getattr(hass.config, "safe_mode", False)),
        "recovery_mode": bool(getattr(hass.config, "recovery_mode", False)),
    }

    payload.update(summarize_states(hass.states.async_all(), platform_of, options.get(OPT_WATCHED) or []))
    payload["integrations"] = summarize_entries(hass.config_entries.async_entries())

    # Réparations actives (non ignorées).
    try:
        from homeassistant.helpers import issue_registry as ir
        payload["repairs"] = [
            {"domain": i.domain, "issue_id": i.issue_id, "severity": getattr(i.severity, "value", i.severity),
             "translation_key": i.translation_key, "learn_more_url": i.learn_more_url,
             "is_fixable": i.is_fixable}
            for i in ir.async_get(hass).issues.values() if i.active and not i.dismissed_version
        ]
    except Exception:  # noqa: BLE001
        payload["repairs"] = []

    # Superviseur, OS, machine, modules.
    sup = await collect_supervisor(async_get_clientsession(hass))
    core_stats = sup.pop("core_stats") or {}
    payload.update(sup)

    # Ressources : capteurs « Moniteur système » s'ils existent, sinon chiffres du Superviseur.
    stats: dict[str, Any] = {"cpu_percent": _float(core_stats.get("cpu_percent")),
                             "memory_percent": _float(core_stats.get("memory_percent")),
                             "temperature": None, "disk_percent": None}
    for entry in ent_reg.entities.values():
        if entry.platform == "systemmonitor" and entry.translation_key in SYSTEMMONITOR_KEYS:
            state = hass.states.get(entry.entity_id)
            value = _float(state.state) if state else None
            if value is not None:
                stats[SYSTEMMONITOR_KEYS[entry.translation_key]] = value
    host = payload.get("host") or {}
    if host.get("disk_total"):
        stats["disk_percent"] = _float(float(host.get("disk_used") or 0) / float(host["disk_total"]) * 100)
    payload["stats"] = stats

    # Sauvegardes vues par Home Assistant.
    backups: dict[str, Any] = {v: None for v in BACKUP_SENSOR_KEYS.values()}
    backups["agents"] = None
    for entry in ent_reg.entities.values():
        if entry.platform == "backup" and entry.translation_key in BACKUP_SENSOR_KEYS:
            state = hass.states.get(entry.entity_id)
            if state and state.state not in ("unknown", "unavailable"):
                backups[BACKUP_SENSOR_KEYS[entry.translation_key]] = state.state
    try:
        manager = hass.data.get("backup")
        backups["agents"] = list(manager.config.data.create_backup.agent_ids)
    except Exception:  # noqa: BLE001 - API interne, absente selon les versions
        _LOGGER.debug("Emplacements de sauvegarde indisponibles", exc_info=True)
    payload["backups"] = backups

    # Erreurs récentes du journal.
    try:
        handler = hass.data.get("system_log")
        payload["logs"] = summarize_logs(handler.records.to_list()) if handler else []
    except Exception:  # noqa: BLE001
        payload["logs"] = []

    return payload


def ping_payload() -> dict[str, Any]:
    from homeassistant.const import __version__ as ha_version
    return {"kind": "ping", "agent": {"version": VERSION}, "ha": {"version": ha_version}}
