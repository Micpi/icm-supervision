"""Constantes de l'intégration ICM Supervision."""

from __future__ import annotations

DOMAIN = "icm_supervision"
VERSION = "1.0.0"

CONF_URL = "url"
CONF_KEY = "key"
CONF_NAME = "name"
CONF_TOKEN = "token"
CONF_SITE = "site"
CONF_CF_ID = "cf_client_id"
CONF_CF_SECRET = "cf_client_secret"

OPT_REMOTE = "remote_actions"
OPT_SENSITIVE = "sensitive_actions"
OPT_WATCHED = "watched_entities"

DEFAULT_URL = "https://monitoring-ha.icmsolution.fr"
DEFAULT_PING_SECONDS = 30
DEFAULT_FULL_MINUTES = 5

SIGNAL_STATE = f"{DOMAIN}_state_{{}}"

# Limites pour garder un rapport léger.
MAX_UNAVAILABLE = 100
MAX_BATTERIES = 300
MAX_LOGS = 20

# Actions qui coupent Home Assistant : le résultat est envoyé avant de les lancer.
SENSITIVE_ACTIONS = {"addon.restart", "addon.stop", "update.install", "ha.restart", "host.reboot"}
RESTARTING_UPDATES = {
    "update.home_assistant_core_update",
    "update.home_assistant_operating_system_update",
    "update.home_assistant_supervisor_update",
}
