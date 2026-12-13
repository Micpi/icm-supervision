"""Installation : adresse de la plateforme + clé d'installation + nom du site."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import instance_id
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector, EntitySelector, EntitySelectorConfig, TextSelector, TextSelectorConfig, TextSelectorType,
)

from .api import AuthError, PlatformClient, PlatformError
from .const import (
    CONF_CF_ID, CONF_CF_SECRET, CONF_KEY, CONF_NAME, CONF_SITE, CONF_TOKEN, CONF_URL, DEFAULT_URL, DOMAIN,
    OPT_AI, OPT_AUTO_CONFIG, OPT_BACKUP_AGENT, OPT_REMOTE, OPT_SEND_KEY, OPT_SENSITIVE, OPT_WATCHED, VERSION,
)

DEFAULT_OPTIONS = {OPT_REMOTE: False, OPT_SENSITIVE: True, OPT_AI: False, OPT_WATCHED: [], OPT_BACKUP_AGENT: True,
                   OPT_AUTO_CONFIG: True, OPT_SEND_KEY: True}

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


class IcmSupervisionFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._result: dict[str, Any] = {}

    async def _register(self, user_input: dict[str, Any], name: str) -> dict[str, Any]:
        client = PlatformClient(async_get_clientsession(self.hass), user_input[CONF_URL], None,
                                user_input.get(CONF_CF_ID), user_input.get(CONF_CF_SECRET))
        return await client.register({
            "key": user_input[CONF_KEY].strip(), "name": name,
            "ha_uuid": await instance_id.async_get(self.hass), "agent_version": VERSION,
            "ha_url": self.hass.config.external_url,
        })

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            user_input[CONF_URL] = user_input[CONF_URL].strip().rstrip("/")
            await self.async_set_unique_id(await instance_id.async_get(self.hass))
            self._abort_if_unique_id_configured()
            try:
                result = await self._register(user_input, user_input[CONF_NAME].strip())
            except AuthError as exc:
                errors["base"] = "invalid_key"
                placeholders["error"] = str(exc)
            except PlatformError as exc:
                errors["base"] = "cannot_connect"
                placeholders["error"] = str(exc)
            else:
                self._result = result
                self._data = {
                    CONF_URL: user_input[CONF_URL], CONF_TOKEN: result["token"], CONF_SITE: result["site"],
                    CONF_CF_ID: user_input.get(CONF_CF_ID) or None,
                    CONF_CF_SECRET: user_input.get(CONF_CF_SECRET) or None,
                }
                return await self.async_step_finish()

        defaults = user_input or {}
        schema = vol.Schema({
            vol.Required(CONF_URL, default=defaults.get(CONF_URL, DEFAULT_URL)): URL,
            vol.Required(CONF_KEY, default=defaults.get(CONF_KEY, "")): str,
            vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, self.hass.config.location_name)): str,
            vol.Optional(CONF_CF_ID, default=defaults.get(CONF_CF_ID, "")): str,
            vol.Optional(CONF_CF_SECRET, default=defaults.get(CONF_CF_SECRET, "")): PASSWORD,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors,
                                    description_placeholders=placeholders)

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Rappelle le dossier où envoyer les sauvegardes avant de terminer."""
        if user_input is not None:
            return self.async_create_entry(title=self._result.get("name") or self._data[CONF_SITE], data=self._data,
                                           options=dict(DEFAULT_OPTIONS))
        return self.async_show_form(step_id="finish", data_schema=vol.Schema({}), description_placeholders={
            "site": self._result.get("name") or self._data[CONF_SITE],
            "folder": self._result.get("backup_folder") or self._data[CONF_SITE],
        })

    async def async_step_reauth(self, _entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            data = {**entry.data, CONF_KEY: user_input[CONF_KEY]}
            try:
                result = await self._register(data, entry.title)
            except AuthError as exc:
                errors["base"] = "invalid_key"
                placeholders["error"] = str(exc)
            except PlatformError as exc:
                errors["base"] = "cannot_connect"
                placeholders["error"] = str(exc)
            else:
                new = {k: v for k, v in entry.data.items() if k != CONF_KEY}
                new.update({CONF_TOKEN: result["token"], CONF_SITE: result["site"]})
                return self.async_update_reload_and_abort(entry, data=new)
        return self.async_show_form(step_id="reauth_confirm", errors=errors, description_placeholders=placeholders,
                                    data_schema=vol.Schema({vol.Required(CONF_KEY): str}))

    @staticmethod
    @callback
    def async_get_options_flow(_entry: ConfigEntry) -> OptionsFlow:
        return IcmSupervisionOptions()


class IcmSupervisionOptions(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        schema = vol.Schema({
            vol.Required(OPT_REMOTE, default=opts.get(OPT_REMOTE, False)): BooleanSelector(),
            vol.Required(OPT_SENSITIVE, default=opts.get(OPT_SENSITIVE, True)): BooleanSelector(),
            vol.Required(OPT_AI, default=opts.get(OPT_AI, False)): BooleanSelector(),
            vol.Optional(OPT_WATCHED, default=opts.get(OPT_WATCHED, [])): EntitySelector(
                EntitySelectorConfig(multiple=True)),
            vol.Required(OPT_BACKUP_AGENT, default=opts.get(OPT_BACKUP_AGENT, True)): BooleanSelector(),
            vol.Required(OPT_AUTO_CONFIG, default=opts.get(OPT_AUTO_CONFIG, True)): BooleanSelector(),
            vol.Required(OPT_SEND_KEY, default=opts.get(OPT_SEND_KEY, True)): BooleanSelector(),
        })
        return self.async_show_form(step_id="init", data_schema=schema)
