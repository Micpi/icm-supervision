"""Client HTTP de la plateforme ICM Supervision (le site contacte la plateforme)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

TIMEOUT = aiohttp.ClientTimeout(total=30)
# Un morceau de sauvegarde (32 Mo) peut prendre plusieurs minutes sur une petite connexion.
TRANSFER_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600)


class PlatformError(Exception):
    """Plateforme injoignable ou réponse inattendue."""


class AuthError(PlatformError):
    """Clé ou jeton refusé : il faut réinscrire ce Home Assistant."""


class NotFoundError(PlatformError):
    """Sauvegarde ou envoi inconnu de la plateforme."""


class ConflictError(PlatformError):
    """Position d'envoi inattendue : la plateforme indique où reprendre."""

    def __init__(self, message: str, received: int | None) -> None:
        super().__init__(message)
        self.received = received


class PlatformClient:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str | None = None,
                 cf_client_id: str | None = None, cf_client_secret: str | None = None) -> None:
        self._session = session
        self._url = url.rstrip("/")
        self._token = token
        self._cf = {}
        if cf_client_id and cf_client_secret:
            # Jeton de service Cloudflare Access (facultatif).
            self._cf = {"CF-Access-Client-Id": cf_client_id, "CF-Access-Client-Secret": cf_client_secret}

    def _headers(self, auth: bool = True) -> dict[str, str]:
        headers = {"User-Agent": "icm-supervision-ha", **self._cf}
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _request(self, method: str, path: str, *, json: dict[str, Any] | None = None,
                       data: bytes | None = None, params: dict[str, Any] | None = None, auth: bool = True,
                       timeout: aiohttp.ClientTimeout = TIMEOUT) -> dict[str, Any]:
        try:
            async with self._session.request(method, f"{self._url}{path}", json=json, data=data, params=params,
                                             headers=self._headers(auth), timeout=timeout,
                                             allow_redirects=False) as resp:
                await _raise_for_status(resp)
                body = await resp.json(content_type=None)
                if not isinstance(body, dict):
                    raise PlatformError("Réponse inattendue de la plateforme")
                return body
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise PlatformError(str(exc) or exc.__class__.__name__) from exc

    async def _post(self, path: str, payload: dict[str, Any], auth: bool = True) -> dict[str, Any]:
        return await self._request("POST", path, json=payload, auth=auth)

    async def register(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/api/agent/register", payload, auth=False)

    async def report(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/api/agent/report", payload)

    async def command_result(self, command_id: int, ok: bool, message: str, data: Any = None) -> None:
        body: dict[str, Any] = {"ok": ok, "message": message[:1900]}
        if data is not None:
            body["data"] = data  # maintenance par IA : journaux, contenu de fichier, états…
        await self._post(f"/api/agent/commands/{int(command_id)}", body)

    async def send_backup_key(self, key: str) -> dict[str, Any]:
        return await self._post("/api/agent/backup-key", {"key": key})

    # --- Sauvegardes confiées à la plateforme (emplacement « NAS ICM ») ---

    async def upload_start(self, backup: dict[str, Any], size: int, filename: str) -> dict[str, Any]:
        return await self._request("POST", "/api/agent/backups/uploads",
                                   json={"backup": backup, "size": size, "filename": filename},
                                   timeout=TRANSFER_TIMEOUT)

    async def upload_chunk(self, upload_id: str, offset: int, chunk: bytes) -> int:
        result = await self._request("PUT", f"/api/agent/backups/uploads/{upload_id}", data=chunk,
                                     params={"offset": offset}, timeout=TRANSFER_TIMEOUT)
        return int(result["received"])

    async def upload_finish(self, upload_id: str, sha256: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/agent/backups/uploads/{upload_id}/finish",
                                   json={"sha256": sha256}, timeout=TRANSFER_TIMEOUT)

    async def upload_abort(self, upload_id: str) -> None:
        await self._request("DELETE", f"/api/agent/backups/uploads/{upload_id}")

    async def list_backups(self) -> list[dict[str, Any]]:
        result = await self._request("GET", "/api/agent/backups")
        return [b for b in result.get("backups") or [] if isinstance(b, dict)]

    async def delete_backup(self, backup_id: str) -> None:
        await self._request("DELETE", f"/api/agent/backups/{backup_id}")

    async def download_backup(self, backup_id: str) -> AsyncIterator[bytes]:
        """Flux de la sauvegarde ; la connexion reste ouverte jusqu'à la fin de la lecture."""
        try:
            resp = await self._session.get(f"{self._url}/api/agent/backups/{backup_id}", headers=self._headers(),
                                           timeout=TRANSFER_TIMEOUT, allow_redirects=False)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PlatformError(str(exc) or exc.__class__.__name__) from exc
        try:
            await _raise_for_status(resp)
        except PlatformError:
            resp.release()
            raise

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for block in resp.content.iter_chunked(1024 * 1024):
                    yield block
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise PlatformError(str(exc) or exc.__class__.__name__) from exc
            finally:
                resp.release()

        return stream()


async def _raise_for_status(resp: aiohttp.ClientResponse) -> None:
    if resp.status in (401, 403):
        raise AuthError(await _detail(resp) or f"HTTP {resp.status}")
    if resp.status in (301, 302, 303, 307, 308):
        # Typiquement : Cloudflare Access redirige vers sa page de connexion.
        raise PlatformError("Redirection (protection Cloudflare Access sur /api/agent ?)")
    if resp.status == 404:
        raise NotFoundError(await _detail(resp) or "Introuvable")
    if resp.status == 409:
        try:
            data = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError):
            data = {}
        received = data.get("received") if isinstance(data, dict) else None
        raise ConflictError(str((data or {}).get("detail") or "Conflit"),
                            int(received) if isinstance(received, int) else None)
    if resp.status >= 400:
        raise PlatformError(await _detail(resp) or f"HTTP {resp.status}")


async def _detail(resp: aiohttp.ClientResponse) -> str:
    try:
        data = await resp.json(content_type=None)
        return str(data.get("detail", ""))[:300] if isinstance(data, dict) else ""
    except (aiohttp.ClientError, ValueError):
        return ""
