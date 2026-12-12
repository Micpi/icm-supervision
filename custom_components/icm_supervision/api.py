"""Client HTTP de la plateforme ICM Supervision (le site contacte la plateforme)."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

TIMEOUT = aiohttp.ClientTimeout(total=30)


class PlatformError(Exception):
    """Plateforme injoignable ou réponse inattendue."""


class AuthError(PlatformError):
    """Clé ou jeton refusé : il faut réinscrire ce Home Assistant."""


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

    async def _post(self, path: str, payload: dict[str, Any], auth: bool = True) -> dict[str, Any]:
        headers = {"User-Agent": "icm-supervision-ha", **self._cf}
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with self._session.post(f"{self._url}{path}", json=payload, headers=headers,
                                          timeout=TIMEOUT, allow_redirects=False) as resp:
                if resp.status in (401, 403):
                    detail = await _detail(resp)
                    raise AuthError(detail or f"HTTP {resp.status}")
                if resp.status in (301, 302, 303, 307, 308):
                    # Typiquement : Cloudflare Access redirige vers sa page de connexion.
                    raise PlatformError("Redirection (protection Cloudflare Access sur /api/agent ?)")
                if resp.status >= 400:
                    raise PlatformError(await _detail(resp) or f"HTTP {resp.status}")
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    raise PlatformError("Réponse inattendue de la plateforme")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise PlatformError(str(exc) or exc.__class__.__name__) from exc

    async def register(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/api/agent/register", payload, auth=False)

    async def report(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/api/agent/report", payload)

    async def command_result(self, command_id: int, ok: bool, message: str) -> None:
        await self._post(f"/api/agent/commands/{int(command_id)}", {"ok": ok, "message": message[:1900]})


async def _detail(resp: aiohttp.ClientResponse) -> str:
    try:
        data = await resp.json(content_type=None)
        return str(data.get("detail", ""))[:300] if isinstance(data, dict) else ""
    except (aiohttp.ClientError, ValueError):
        return ""
