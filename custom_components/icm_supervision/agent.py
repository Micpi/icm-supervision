"""Agent : contacte la plateforme, envoie les rapports, exécute les actions."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import backup_setup, collector
from .api import AuthError, PlatformClient, PlatformError
from .commands import execute
from .const import (
    CONF_BACKUP_CONFIGURED, CONF_CF_ID, CONF_CF_SECRET, CONF_TOKEN, CONF_URL, DEFAULT_FULL_MINUTES,
    DEFAULT_PING_SECONDS, DOMAIN,
    SIGNAL_STATE,
)

_LOGGER = logging.getLogger(__name__)


class Agent:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.client = PlatformClient(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN],
                                     entry.data.get(CONF_CF_ID), entry.data.get(CONF_CF_SECRET))
        self.connected: bool | None = None
        self.last_contact: datetime | None = None
        self.last_full: datetime | None = None
        self.last_error: str | None = None
        self.last_payload: dict[str, Any] | None = None
        self.ping_seconds = DEFAULT_PING_SECONDS
        self.full_minutes = DEFAULT_FULL_MINUTES
        self._unsub_ping = None
        self._seen_commands: set[int] = set()
        self._stopped = False
        self._auth_failed = False
        self._key_sync_at: datetime | None = None
        self.options_at_start: dict[str, Any] = {}
        self._backup_setup_running = False

    @property
    def options(self) -> dict:
        return dict(self.entry.options)

    # --- Cycle de vie -----------------------------------------------------

    async def async_start(self) -> None:
        self._schedule()
        self.entry.async_create_background_task(self.hass, self.send_full(), f"{DOMAIN}_first_report")

    @callback
    def _schedule(self) -> None:
        if self._unsub_ping:
            self._unsub_ping()
        self._unsub_ping = async_track_time_interval(
            self.hass, self._tick, timedelta(seconds=self.ping_seconds), name=f"{DOMAIN} contact")

    async def async_stop(self) -> None:
        self._stopped = True
        if self._unsub_ping:
            self._unsub_ping()
            self._unsub_ping = None

    async def _tick(self, _now: datetime) -> None:
        if self._stopped or self._auth_failed:
            return
        due = self.last_full is None or dt_util.utcnow() - self.last_full >= timedelta(minutes=self.full_minutes)
        if due:
            await self.send_full()
        else:
            await self._send(collector.ping_payload())

    # --- Envois -----------------------------------------------------------

    async def send_full(self) -> None:
        try:
            payload = await collector.collect_full(self.hass, self.options,
                                                   self.hass.data.get(f"{DOMAIN}_started_at"))
        except Exception:  # noqa: BLE001 - un rapport raté ne doit pas tuer l'agent
            _LOGGER.exception("Collecte des informations impossible")
            payload = collector.ping_payload()
        else:
            self.last_payload = payload
            self.last_full = dt_util.utcnow()
        await self._send(payload)

    async def _send(self, payload: dict[str, Any]) -> None:
        try:
            response = await self.client.report(payload)
        except AuthError as exc:
            self._fail(f"Inscription refusée par la plateforme : {exc}")
            self._auth_failed = True
            self.entry.async_start_reauth(self.hass)
            return
        except PlatformError as exc:
            if self.connected is not False:
                _LOGGER.warning("Plateforme ICM Supervision injoignable : %s", exc)
            self._fail(str(exc))
            return
        if self.connected is False:
            _LOGGER.info("Plateforme ICM Supervision de nouveau joignable")
        self.connected, self.last_error, self.last_contact = True, None, dt_util.utcnow()
        self._apply_config(response)
        self._sync_key(response)
        self._configure_backups(response)
        self._notify()
        for command in response.get("commands") or []:
            self._start_command(command)

    @callback
    def _configure_backups(self, response: dict) -> None:
        """Bascule vers le NAS ICM, une fois, dès que la plateforme confirme qu'elle peut recevoir."""
        if not response.get("backup_receive") or self._backup_setup_running:
            return
        if self.entry.data.get(CONF_BACKUP_CONFIGURED):
            return
        self._backup_setup_running = True

        async def _run() -> None:
            try:
                await backup_setup.async_configure(self.hass, self.entry)
            except Exception:  # noqa: BLE001 - le réglage sera retenté au rapport suivant
                _LOGGER.exception("Réglage automatique des sauvegardes impossible")
            finally:
                self._backup_setup_running = False

        self.entry.async_create_background_task(self.hass, _run(), f"{DOMAIN}_backup_setup")

    @callback
    def _sync_key(self, response: dict) -> None:
        """Clé de chiffrement inconnue de la plateforme : envoi (au plus une tentative par rapport complet)."""
        if "backup_key_fp" not in response:
            return  # plateforme plus ancienne que la 3.1
        password = backup_setup.backup_password(self.hass)
        if not password or backup_setup.fingerprint(password) == response.get("backup_key_fp"):
            return
        now = dt_util.utcnow()
        if self._key_sync_at and now - self._key_sync_at < timedelta(minutes=self.full_minutes):
            return
        self._key_sync_at = now

        async def _run() -> None:
            try:
                await backup_setup.async_sync_key(self.hass, self.entry, self.client, response.get("backup_key_fp"))
            except PlatformError as exc:
                _LOGGER.warning("Clé de chiffrement non transmise : %s", exc)

        self.entry.async_create_background_task(self.hass, _run(), f"{DOMAIN}_backup_key")

    def _fail(self, message: str) -> None:
        self.connected, self.last_error = False, message
        self._notify()

    def _apply_config(self, response: dict) -> None:
        ping = int(response.get("ping_seconds") or self.ping_seconds)
        self.full_minutes = max(1, int(response.get("full_minutes") or self.full_minutes))
        ping = min(max(ping, 10), 600)
        if ping != self.ping_seconds:
            self.ping_seconds = ping
            self._schedule()

    @callback
    def _notify(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_STATE.format(self.entry.entry_id))

    # --- Actions ----------------------------------------------------------

    @callback
    def _start_command(self, command: dict) -> None:
        try:
            command_id = int(command["id"])
        except (KeyError, TypeError, ValueError):
            return
        if command_id in self._seen_commands:
            return
        self._seen_commands.add(command_id)
        self.entry.async_create_background_task(
            self.hass, self._run_command(command_id, str(command.get("action", "")), command.get("params") or {}),
            f"{DOMAIN}_command_{command_id}")

    async def _run_command(self, command_id: int, action: str, params: dict) -> None:
        _LOGGER.info("Action demandée par la plateforme : %s %s", action, params)
        acked = False

        async def ack(ok: bool, message: str) -> None:
            nonlocal acked
            acked = True
            await self._result(command_id, ok, message)

        result = await execute(self.hass, self.options, action, params, ack, self.send_full)
        if result is not None and not acked:
            await self._result(command_id, *result)

    async def _result(self, command_id: int, ok: bool, message: str, data: Any = None) -> None:
        try:
            await self.client.command_result(command_id, ok, message, data)
        except PlatformError as exc:
            _LOGGER.warning("Résultat de l'action %s non transmis : %s", command_id, exc)
