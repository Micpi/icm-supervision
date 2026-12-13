"""Emplacement de sauvegarde « NAS ICM » : les sauvegardes partent vers la plateforme ICM.

Home Assistant confie chaque sauvegarde à cet emplacement comme à n'importe quel autre (Synology,
Google Drive…). L'envoi passe par l'adresse de la plateforme, déjà joignable par l'intégration,
en morceaux de 32 Mo (limite Cloudflare de 100 Mo par requête), avec reprise et contrôle SHA-256.
La liste, la restauration et la rotation se font depuis Home Assistant comme d'habitude.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from time import monotonic
from typing import Any

from homeassistant.components.backup import AgentBackup, BackupAgent, BackupAgentError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .api import ConflictError, NotFoundError, PlatformError
from .const import DATA_BACKUP_LISTENERS, DOMAIN, OPT_BACKUP_AGENT

try:  # Home Assistant 2025.3 et plus récent
    from homeassistant.components.backup import BackupNotFound
except ImportError:  # pragma: no cover - versions plus anciennes
    BackupNotFound = None  # type: ignore[assignment,misc]

try:
    from homeassistant.components.backup import suggested_filename
except ImportError:  # pragma: no cover
    suggested_filename = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)
AGENT_NAME = "NAS ICM"
CHUNK_DEFAULT = 32 * 1024 * 1024
RETRIES = 5
LIST_CACHE_SECONDS = 60


async def async_get_backup_agents(hass: HomeAssistant, **_kwargs: Any) -> list[BackupAgent]:
    return [IcmBackupAgent(hass, entry) for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED and entry.options.get(OPT_BACKUP_AGENT, True)]


@callback
def async_register_backup_agents_listener(hass: HomeAssistant, *, listener: Callable[[], None],
                                          **_kwargs: Any) -> Callable[[], None]:
    hass.data.setdefault(DATA_BACKUP_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        listeners = hass.data.get(DATA_BACKUP_LISTENERS, [])
        if listener in listeners:
            listeners.remove(listener)
        if not listeners:
            hass.data.pop(DATA_BACKUP_LISTENERS, None)

    return remove_listener


@callback
def async_notify_backup_listeners(hass: HomeAssistant) -> None:
    for listener in list(hass.data.get(DATA_BACKUP_LISTENERS, [])):
        listener()


def _not_found(backup_id: str) -> Exception:
    if BackupNotFound is not None:
        return BackupNotFound(f"Sauvegarde {backup_id} introuvable sur le NAS")
    return BackupAgentError(f"Sauvegarde {backup_id} introuvable sur le NAS")


def filename_for(backup: AgentBackup) -> str:
    if suggested_filename is not None:
        return suggested_filename(backup)
    return f"{backup.backup_id}.tar"


class IcmBackupAgent(BackupAgent):
    """Sauvegardes de ce Home Assistant gardées sur le NAS de la plateforme ICM."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry) -> None:
        super().__init__()
        self.hass = hass
        self.entry = entry
        self.name = AGENT_NAME
        self.unique_id = entry.entry_id
        self._cache: list[AgentBackup] | None = None
        self._cache_at = 0.0

    @property
    def _client(self):
        return self.entry.runtime_data.client

    def _forget(self) -> None:
        self._cache = None

    # --- Envoi ------------------------------------------------------------

    async def async_upload_backup(self, *, open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
                                  backup: AgentBackup, **kwargs: Any) -> None:
        on_progress = kwargs.get("on_progress")
        try:
            start = await self._client.upload_start(backup.as_dict(), backup.size, filename_for(backup))
        except PlatformError as exc:
            raise BackupAgentError(f"Envoi vers le NAS impossible : {exc}") from exc
        if start.get("done"):
            return  # déjà reçue par la plateforme
        upload_id = str(start["upload_id"])
        chunk_size = int(start.get("chunk_size") or CHUNK_DEFAULT)
        digest = hashlib.sha256()
        offset = 0
        buffer = bytearray()
        try:
            stream = await open_stream()
            async for block in stream:
                digest.update(block)
                buffer += block
                while len(buffer) >= chunk_size:
                    offset = await self._send(upload_id, offset, bytes(buffer[:chunk_size]))
                    del buffer[:chunk_size]
                    if on_progress:
                        on_progress(bytes_uploaded=offset)
            if buffer:
                offset = await self._send(upload_id, offset, bytes(buffer))
                if on_progress:
                    on_progress(bytes_uploaded=offset)
            await self._client.upload_finish(upload_id, digest.hexdigest())
        except (PlatformError, OSError) as exc:
            try:
                await self._client.upload_abort(upload_id)
            except PlatformError:
                pass
            raise BackupAgentError(f"Envoi vers le NAS interrompu : {exc}") from exc
        finally:
            self._forget()

    async def _send(self, upload_id: str, offset: int, chunk: bytes) -> int:
        """Envoie un morceau, avec nouvelles tentatives ; renvoie la nouvelle position."""
        expected = offset + len(chunk)
        delay = 5
        for attempt in range(1, RETRIES + 1):
            try:
                received = await self._client.upload_chunk(upload_id, offset, chunk)
            except ConflictError as exc:
                if exc.received == expected:
                    return expected  # reçu lors d'une tentative précédente
                raise
            except NotFoundError:
                raise
            except PlatformError as exc:
                if attempt == RETRIES:
                    raise
                _LOGGER.warning("Morceau à %s non envoyé (%s), nouvel essai dans %s s", offset, exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            if received != expected:
                raise PlatformError(f"Position inattendue après envoi ({received} au lieu de {expected})")
            return received
        raise PlatformError("Envoi impossible")  # pragma: no cover

    # --- Liste, lecture, suppression -------------------------------------

    async def async_list_backups(self, **_kwargs: Any) -> list[AgentBackup]:
        if self._cache is not None and monotonic() - self._cache_at < LIST_CACHE_SECONDS:
            return self._cache
        try:
            items = await self._client.list_backups()
        except PlatformError as exc:
            raise BackupAgentError(f"Liste des sauvegardes du NAS indisponible : {exc}") from exc
        backups = []
        for item in items:
            try:
                backups.append(AgentBackup.from_dict(item))
            except (KeyError, TypeError, ValueError):
                _LOGGER.debug("Métadonnées ignorées : %s", item.get("backup_id"))
        self._cache, self._cache_at = backups, monotonic()
        return backups

    async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup | None:
        for backup in await self.async_list_backups(**kwargs):
            if backup.backup_id == backup_id:
                return backup
        if BackupNotFound is not None:
            raise _not_found(backup_id)
        return None

    async def async_download_backup(self, backup_id: str, **_kwargs: Any) -> AsyncIterator[bytes]:
        try:
            return await self._client.download_backup(backup_id)
        except NotFoundError as exc:
            raise _not_found(backup_id) from exc
        except PlatformError as exc:
            raise BackupAgentError(f"Lecture de la sauvegarde sur le NAS impossible : {exc}") from exc

    async def async_delete_backup(self, backup_id: str, **_kwargs: Any) -> None:
        try:
            await self._client.delete_backup(backup_id)
        except NotFoundError as exc:
            raise _not_found(backup_id) from exc
        except PlatformError as exc:
            raise BackupAgentError(f"Suppression sur le NAS impossible : {exc}") from exc
        finally:
            self._forget()
