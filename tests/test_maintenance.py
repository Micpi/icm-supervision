"""Maintenance par IA (1.4.0) : garde-fous sur les fichiers, masquage, journaux, états, services."""

from pathlib import Path

from homeassistant.core import ServiceResponse, SupportsResponse

from custom_components.icm_supervision import commands, maintenance

OPTS = {"remote_actions": True, "ai_maintenance": True}


async def _run(hass, action, params, options=OPTS):
    async def ack(ok, message):
        raise AssertionError("pas d'accusé de réception pour la maintenance")

    async def refresh():
        return None

    return await commands.execute(hass, options, action, params, ack, refresh)


def test_mask_text():
    text = ("mqtt:\n  password: hunter2\n  username: bob\napi_key: !secret cle\n"
            "token: \"abc\"  # commentaire\nurl: https://bob:pass@exemple.test\nAuthorization: Bearer abcdefghijkl\n")
    out, masked = maintenance.mask_text(text)
    assert masked and "hunter2" not in out and "username: bob" in out and "!secret cle" in out
    assert "abc\"" not in out and "# commentaire" in out and "bob:pass" not in out and "abcdefghijkl" not in out
    assert maintenance.mask_text("mapping: 1\nping: 2\n") == ("mapping: 1\nping: 2\n", False)


async def test_option_required(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    ok, message = await _run(hass, "files.list", {}, {"remote_actions": True})
    assert not ok and "désactivée" in message


async def test_files_guardrails_write_and_restore(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    root = tmp_path
    (root / "secrets.yaml").write_text("mdp: x\n", encoding="utf-8")
    (root / ".storage").mkdir(exist_ok=True)
    (root / "configuration.yaml").write_text("homeassistant:\n  name: Villa\n", encoding="utf-8")
    (root / "mqtt.yaml").write_text("password: hunter2\n", encoding="utf-8")

    ok, _, data = await _run(hass, "files.list", {"path": ""})
    names = {e["nom"] for e in data["elements"]}
    assert ok and "configuration.yaml" in names and "secrets.yaml" not in names and ".storage" not in names

    for bad in ("secrets.yaml", "../etc/passwd", ".storage/auth", "home-assistant_v2.db"):
        ok, message = await _run(hass, "files.read", {"path": bad})
        assert not ok, bad

    ok, _, data = await _run(hass, "files.read", {"path": "mqtt.yaml"})
    assert ok and data["masque"] and "hunter2" not in data["contenu"]
    ok, message = await _run(hass, "files.write", {"path": "mqtt.yaml", "content": "password: autre\n",
                                                   "sha256": data["empreinte"]})
    assert not ok and "secrets en clair" in message

    ok, _, data = await _run(hass, "files.read", {"path": "configuration.yaml"})
    assert ok and not data["masque"]
    sha = data["empreinte"]
    ok, message = await _run(hass, "files.write", {"path": "configuration.yaml", "content": "x: 1\n", "sha256": "0" * 64})
    assert not ok and "a changé" in message
    new = "homeassistant:\n  name: Villa Ouest\n"
    result = await _run(hass, "files.write", {"path": "configuration.yaml", "content": new, "sha256": sha})
    assert result[0], result[1]
    assert (root / "configuration.yaml").read_text(encoding="utf-8") == new
    ok, _, data = await _run(hass, "files.read", {"path": "configuration.yaml"})
    assert len(data["copies"]) == 1

    # Configuration devenue invalide : le fichier est remis comme avant.
    ok, message, _ = await _run(hass, "files.write", {"path": "configuration.yaml", "content": "homeassistant: [\n",
                                                      "sha256": data["empreinte"]})
    assert not ok and "remis comme avant" in message
    assert (root / "configuration.yaml").read_text(encoding="utf-8") == new

    result = await _run(hass, "files.restore", {"path": "configuration.yaml", "backup": data["copies"][0]})
    assert result[0], result[1]
    assert "name: Villa\n" in (root / "configuration.yaml").read_text(encoding="utf-8")

    result = await _run(hass, "files.write", {"path": "nouveau.yaml", "content": "a: 1\n", "sha256": ""})
    assert result[0] and (root / "nouveau.yaml").exists()


async def test_states_services_and_logs(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    hass.states.async_set("sensor.congelateur", "-18", {"friendly_name": "Congélateur", "access_token": "abc"})
    hass.states.async_set("light.salon", "on")
    ok, _, data = await _run(hass, "states.read", {"filter": "sensor"})
    assert ok and data["total"] == 1 and data["entites"][0]["attributs"]["access_token"] == maintenance.MASK

    async def handler(call) -> ServiceResponse:
        return {"recu": call.data.get("valeur"), "password": "x"}

    hass.services.async_register("test", "echo", handler, supports_response=SupportsResponse.OPTIONAL)
    ok, _, data = await _run(hass, "service.call", {"domain": "test", "service": "echo", "data": {"valeur": 3}})
    assert ok and data["reponse"] == {"recu": 3, "password": maintenance.MASK}
    ok, message = await _run(hass, "service.call", {"domain": "test", "service": "absent"})
    assert not ok

    log = Path(hass.config.path("home-assistant.log"))
    log.write_text("INFO ok\nERROR zha: échec password=abc123\nWARNING autre\n", encoding="utf-8")
    ok, _, data = await _run(hass, "logs.read", {"source": "core", "lines": 50, "contains": "zha"})
    assert ok and len(data["lignes"]) == 1 and "abc123" not in data["lignes"][0]


async def test_supervisor_logs_fallback(hass):
    from unittest.mock import patch
    from homeassistant.components.hassio.const import DATA_COMPONENT

    calls = []

    class OldHassIO:
        async def send_command(self, path, **kwargs):
            calls.append((path, kwargs))
            return "ligne 1\nmot token=abcdef123 fin\n"

    class OldClient:  # client sans API de journaux
        homeassistant = object()
        addons = object()

    hass.config.components.add("hassio")
    hass.data[DATA_COMPONENT] = OldHassIO()
    with patch("homeassistant.components.hassio.get_supervisor_client", return_value=OldClient()):
        ok, _, data = await _run(hass, "logs.read", {"source": "addon", "slug": "core_mosquitto", "lines": 30})
        assert not (await _run(hass, "logs.read", {"source": "addon", "slug": "../x"}))[0]
    assert ok and calls[0][0] == "/addons/core_mosquitto/logs" and calls[0][1]["params"]["lines"] == 30
    assert data["lignes"][0] == "ligne 1" and "abcdef123" not in data["lignes"][1]
