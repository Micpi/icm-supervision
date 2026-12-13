"""Collecte de l'état du Home Assistant pour la plateforme.

Les fonctions « summarize_* » sont pures (données simples en entrée) : elles se testent
sans Home Assistant. « collect_full » rassemble tout à partir de l'instance réelle.
Chaque bloc est indépendant : si une source manque (pas de Superviseur, pas de module
de sauvegarde, API interne modifiée), le bloc vaut None et le reste du rapport part.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any


from .const import MAX_BATTERIES, MAX_DEVICES, MAX_LOGS, MAX_UNAVAILABLE, VERSION

_LOGGER = logging.getLogger(__name__)

ERROR_STATES = {"setup_error", "setup_retry", "migration_error", "failed_unload"}
UPDATE_FEATURE_BACKUP = 8
BACKUP_SENSOR_KEYS = {
    "backup_manager_state": "manager_state",
    "last_attempted_automatic_backup": "last_attempted",
    "last_successful_automatic_backup": "last_successful",
    "next_scheduled_automatic_backup": "next_scheduled",
}
# Intégrations de matériel local : leurs appareils passent en tête de l'inventaire.
HARDWARE_DOMAINS = {"hassio", "zha", "zwave_js", "deconz", "matter", "thread", "otbr", "mqtt", "hue",
                    "homeassistant_sky_connect", "homeassistant_yellow", "homeassistant_green",
                    "homeassistant_hardware", "esphome", "shelly", "knx", "modbus", "usb"}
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


def summarize_config(entries: Iterable[Any], states: Iterable[Any]) -> dict[str, Any]:
    """Liste de la configuration, pour suivre ce qui est ajouté, retiré ou modifié."""
    integrations = sorted(
        ({"domain": e.domain, "title": str(e.title or e.domain)[:120]}
         for e in entries if not getattr(e, "disabled_by", None)),
        key=lambda i: (i["domain"], i["title"]))
    automations = sorted(
        ({"id": s.entity_id, "name": str(s.attributes.get("friendly_name") or s.entity_id)[:120]}
         for s in states if s.entity_id.startswith("automation.")),
        key=lambda a: a["id"])
    return {"integrations": integrations[:500], "automations": automations[:1000]}


def summarize_devices(devices: Iterable[Any], domain_of: Callable[[Any], str | None]) -> list[dict[str, Any]]:
    """Matériel : appareils physiques (pas les services), passerelles et clés d'abord."""
    out = []
    for d in devices:
        if getattr(d, "disabled_by", None) or str(getattr(d, "entry_type", None) or "").endswith("service"):
            continue
        if getattr(d, "via_device_id", None):
            continue  # appareil derrière une passerelle : la passerelle suffit
        if not (d.manufacturer or d.model):
            continue
        domain = domain_of(d)
        out.append({
            "name": str(d.name_by_user or d.name or d.model or "")[:120], "domain": domain,
            "manufacturer": d.manufacturer, "model": d.model,
            "serial": getattr(d, "serial_number", None), "sw": d.sw_version, "hw": d.hw_version,
        })
    out.sort(key=lambda x: (x["domain"] not in HARDWARE_DOMAINS, x["domain"] or "", x["name"]))
    return out[:MAX_DEVICES]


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

def _plain(obj: Any) -> Any:
    """Modèle aiohasupervisor (ou dict) -> données simples, énumérations en texte."""
    if obj is None:
        return None
    if hasattr(obj, "to_dict"):
        obj = obj.to_dict()
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_plain(v) for v in obj]
    return getattr(obj, "value", obj)


async def _supervisor_data(hass) -> dict[str, Any]:
    """Interroge le Superviseur par le client de Home Assistant (jamais par SUPERVISOR_TOKEN).

    Home Assistant 2024.11 et plus : client « aiohasupervisor » de l'intégration hassio.
    Plus ancien : données déjà lues par l'intégration hassio.
    """
    try:
        from homeassistant.components import hassio
    except ImportError:
        return {}
    out: dict[str, Any] = {}
    client = None
    try:
        client = hassio.get_supervisor_client(hass)
    except Exception:  # noqa: BLE001 - pas de Superviseur, ou Home Assistant trop ancien
        _LOGGER.debug("Client Superviseur indisponible", exc_info=True)
    if client is not None:
        calls = {"supervisor": client.supervisor.info, "resolution": client.resolution.info,
                 "os": client.os.info, "host": client.host.info, "core_stats": client.homeassistant.stats,
                 "addons": client.addons.list}
        for key, call in calls.items():
            try:
                out[key] = _plain(await call())
            except Exception:  # noqa: BLE001 - chaque bloc est facultatif
                _LOGGER.debug("Superviseur : %s indisponible", key, exc_info=True)
        return out
    getters = {"supervisor": "get_supervisor_info", "os": "get_os_info", "host": "get_host_info",
               "core_stats": "get_core_stats", "addons": "get_addons_info"}
    for key, name in getters.items():
        try:
            out[key] = _plain(getattr(hassio, name)(hass))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Superviseur : %s indisponible", key, exc_info=True)
    if isinstance(out.get("addons"), dict):  # ancien format : {slug: infos}
        out["addons"] = [{"slug": slug, **(info or {})} for slug, info in out["addons"].items()]
    return out


def summarize_supervisor(data: dict[str, Any]) -> dict[str, Any]:
    """Mise en forme des réponses du Superviseur (fonction pure)."""
    sup = data.get("supervisor")
    if not sup:
        return {"supervisor": None, "os": None, "host": None, "core_stats": None, "addons": None}
    resolution = data.get("resolution") or {}
    os_info = data.get("os")
    host = data.get("host") or {}
    stats = data.get("core_stats") or {}
    addons = data.get("addons") or []
    if isinstance(addons, dict):
        addons = addons.get("addons") or []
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


# --- Accès distant et certificat -----------------------------------------

CERT_CHECK_SECONDS = 6 * 3600
_cert_cache: dict[str, tuple[float, dict]] = {}


def read_certificate(host: str, port: int = 443) -> dict[str, Any]:
    """Date d'expiration du certificat présenté par host:port (même expiré ou non reconnu)."""
    import socket
    import ssl

    from cryptography import x509

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # on lit la date même si le certificat est expiré
    with socket.create_connection((host, port), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            der = tls.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)
    expires = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
    return {"cert_expires": expires.isoformat() if expires.tzinfo else expires.isoformat() + "+00:00"}


async def collect_remote(hass) -> dict[str, Any]:
    """Adresse externe, certificat (lu toutes les 6 h) et état de Home Assistant Cloud."""
    import time
    from urllib.parse import urlparse

    out: dict[str, Any] = {"external_url": hass.config.external_url, "cert_host": None,
                           "cert_expires": None, "cert_error": None, "cloud": None}
    url = urlparse(hass.config.external_url or "")
    if url.scheme == "https" and url.hostname:
        host, port = url.hostname, url.port or 443
        out["cert_host"] = host
        key = f"{host}:{port}"
        cached = _cert_cache.get(key)
        if cached and time.monotonic() - cached[0] < CERT_CHECK_SECONDS:
            out.update(cached[1])
        else:
            try:
                result = await hass.async_add_executor_job(read_certificate, host, port)
            except Exception as exc:  # noqa: BLE001 - réseau, DNS, pare-feu…
                result = {"cert_error": str(exc)[:200] or exc.__class__.__name__}
            _cert_cache[key] = (time.monotonic(), result)
            out.update(result)
    if "cloud" in hass.config.components:
        try:
            from homeassistant.components import cloud as ha_cloud
            data = hass.data.get("cloud")
            prefs = getattr(getattr(data, "client", None), "prefs", None)
            remote = getattr(data, "remote", None)
            out["cloud"] = {
                "logged_in": bool(ha_cloud.async_is_logged_in(hass)),
                "remote_enabled": bool(getattr(prefs, "remote_enabled", False)),
                "remote_connected": getattr(remote, "is_connected", None),
            }
        except Exception:  # noqa: BLE001 - API interne, variable selon les versions
            _LOGGER.debug("État de Home Assistant Cloud indisponible", exc_info=True)
    return out


# --- Collecte complète ----------------------------------------------------

async def collect_full(hass, options: dict, started_at: str | None) -> dict[str, Any]:
    from homeassistant.const import __version__ as ha_version
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import instance_id

    from .const import OPT_AI, OPT_REMOTE, OPT_SENSITIVE, OPT_WATCHED

    ent_reg = er.async_get(hass)

    def platform_of(entity_id: str) -> str | None:
        entry = ent_reg.async_get(entity_id)
        return entry.platform if entry else None

    payload: dict[str, Any] = {
        "kind": "full",
        "agent": {"version": VERSION, "remote_actions": options.get(OPT_REMOTE, False),
                  "sensitive_actions": options.get(OPT_SENSITIVE, True),
                  "ai_maintenance": bool(options.get(OPT_REMOTE, False) and options.get(OPT_AI, False))},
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
        # Position arrondie (environ 100 m) pour la carte des sites.
        "latitude": round(hass.config.latitude, 3) if hass.config.latitude is not None else None,
        "longitude": round(hass.config.longitude, 3) if hass.config.longitude is not None else None,
        "safe_mode": bool(getattr(hass.config, "safe_mode", False)),
        "recovery_mode": bool(getattr(hass.config, "recovery_mode", False)),
    }

    payload.update(summarize_states(hass.states.async_all(), platform_of, options.get(OPT_WATCHED) or []))
    payload["integrations"] = summarize_entries(hass.config_entries.async_entries())
    try:
        payload["config"] = summarize_config(hass.config_entries.async_entries(), hass.states.async_all())
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Liste de configuration indisponible", exc_info=True)
        payload["config"] = None
    try:
        from homeassistant.helpers import device_registry as dr
        entries = {e.entry_id: e.domain for e in hass.config_entries.async_entries()}

        def domain_of(device) -> str | None:
            primary = getattr(device, "primary_config_entry", None)
            if primary in entries:
                return entries[primary]
            return next((entries[i] for i in device.config_entries if i in entries), None)

        payload["devices"] = summarize_devices(dr.async_get(hass).devices.values(), domain_of)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Inventaire du matériel indisponible", exc_info=True)
        payload["devices"] = None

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
    sup = summarize_supervisor(await _supervisor_data(hass))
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

    # Accès distant et certificat.
    try:
        payload["remote"] = await collect_remote(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Accès distant non analysé", exc_info=True)
        payload["remote"] = None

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
