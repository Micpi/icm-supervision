"""Intégration ICM Supervision 1.1 dans un vrai Home Assistant : emplacement NAS ICM, bascule, clé."""

import hashlib
from unittest.mock import patch

from homeassistant.components.backup import AddonInfo, AgentBackup, DOMAIN as BACKUP_DOMAIN
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.icm_supervision import backup_setup
from custom_components.icm_supervision.api import ConflictError, NotFoundError
from custom_components.icm_supervision.const import DOMAIN


class FakePlatform:
    """Plateforme en mémoire, avec la même interface que PlatformClient."""

    chunk_size = 1000

    def __init__(self, *args, **kwargs):
        self.files: dict[str, tuple[dict, bytes]] = {}
        self.uploads: dict[str, dict] = {}
        self.keys: list[str] = []
        self.reports: list[dict] = []
        self.fail_once_at: int | None = None
        self.backup_receive = True

    async def report(self, payload):
        self.reports.append(payload)
        fp = backup_setup.fingerprint(self.keys[-1]) if self.keys else None
        return {"commands": [], "backup_key_fp": fp, "ping_seconds": 30, "full_minutes": 5,
                "backup_receive": self.backup_receive}

    async def command_result(self, *args):
        return None

    async def send_backup_key(self, key):
        self.keys.append(key)
        return {"status": "ok"}

    async def upload_start(self, backup, size, filename):
        uid = f"u{len(self.uploads)}"
        self.uploads[uid] = {"meta": backup, "data": bytearray(), "size": size, "filename": filename}
        return {"upload_id": uid, "chunk_size": self.chunk_size}

    async def upload_chunk(self, uid, offset, chunk):
        up = self.uploads[uid]
        if self.fail_once_at is not None and offset == self.fail_once_at:
            self.fail_once_at = None
            up["data"] += chunk  # reçu, mais la réponse se perd
            from custom_components.icm_supervision.api import PlatformError
            raise PlatformError("coupure")
        if offset != len(up["data"]):
            raise ConflictError("position", len(up["data"]))
        up["data"] += chunk
        return len(up["data"])

    async def upload_finish(self, uid, sha256):
        up = self.uploads.pop(uid)
        assert hashlib.sha256(up["data"]).hexdigest() == sha256
        self.files[up["meta"]["backup_id"]] = (up["meta"], bytes(up["data"]))
        return {"status": "ok"}

    async def upload_abort(self, uid):
        self.uploads.pop(uid, None)

    async def list_backups(self):
        return [{**meta, "size": len(data)} for meta, data in self.files.values()]

    async def delete_backup(self, backup_id):
        if backup_id not in self.files:
            raise NotFoundError("absent")
        del self.files[backup_id]

    async def download_backup(self, backup_id):
        if backup_id not in self.files:
            raise NotFoundError("absent")
        data = self.files[backup_id][1]

        async def stream():
            for i in range(0, len(data), 300):
                yield data[i:i + 300]
        return stream()


def _backup(size: int, backup_id: str = "abc123") -> AgentBackup:
    return AgentBackup(addons=[AddonInfo(name="SSH", slug="ssh", version="1")], backup_id=backup_id,
                       date="2026-12-13T04:45:00+00:00", database_included=True, extra_metadata={},
                       folders=[], homeassistant_included=True, homeassistant_version="2026.10.4",
                       name="Automatic backup 2026.10.4", protected=True, size=size)


async def _setup(hass, fake, options=None, data_extra=None):
    assert await async_setup_component(hass, BACKUP_DOMAIN, {})
    entry = MockConfigEntry(domain=DOMAIN, title="Villa", unique_id="uuid",
                            data={"url": "https://p", "token": "t", "site": "villa", **(data_extra or {})},
                            options=options if options is not None else
                            {"remote_actions": True, "sensitive_actions": True, "watched_entities": []})
    entry.add_to_hass(hass)
    with patch("custom_components.icm_supervision.agent.PlatformClient", return_value=fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_agent_upload_list_download_delete(hass):
    fake = FakePlatform()
    entry = await _setup(hass, fake)
    manager = hass.data[BACKUP_DOMAIN]
    agent_id = f"{DOMAIN}.{entry.entry_id}"
    agent = manager.backup_agents[agent_id]
    assert agent.name == "NAS ICM"

    payload = bytes(range(256)) * 20  # 5120 octets : 6 morceaux de 1000
    fake.fail_once_at = 2000  # une réponse perdue : la reprise doit passer
    progress = []

    async def open_stream():
        async def gen():
            for i in range(0, len(payload), 700):
                yield payload[i:i + 700]
        return gen()

    with patch("custom_components.icm_supervision.backup.asyncio.sleep"):
        await agent.async_upload_backup(open_stream=open_stream, backup=_backup(len(payload)),
                                        on_progress=lambda bytes_uploaded, **kw: progress.append(bytes_uploaded))
    assert fake.files["abc123"][1] == payload
    assert progress[-1] == len(payload)

    listed = await agent.async_list_backups()
    assert [b.backup_id for b in listed] == ["abc123"] and listed[0].size == len(payload)
    assert (await agent.async_get_backup("abc123")).name == "Automatic backup 2026.10.4"
    data = b"".join([c async for c in await agent.async_download_backup("abc123")])
    assert data == payload
    await agent.async_delete_backup("abc123")
    assert await agent.async_list_backups() == []


async def test_auto_configuration_switches_from_synology_and_sends_key(hass):
    fake = FakePlatform()
    assert await async_setup_component(hass, BACKUP_DOMAIN, {})
    manager = hass.data[BACKUP_DOMAIN]
    manager.config.update(create_backup={"agent_ids": ["synology_dsm.abc", "backup.local"], "password": "OLD-KEY-1234"},
                          automatic_backups_configured=True)
    entry = await _setup(hass, fake)
    agents = manager.config.data.create_backup.agent_ids
    assert f"{DOMAIN}.{entry.entry_id}" in agents and "synology_dsm.abc" not in agents and "backup.local" in agents
    assert entry.data["backup_configured"] is True
    assert manager.config.data.create_backup.password == "OLD-KEY-1234"  # clé existante gardée

    # Premier rapport : la plateforme ne connaît pas la clé -> envoi.
    agent = entry.runtime_data
    await agent.send_full()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.keys == ["OLD-KEY-1234"]
    await agent.send_full()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.keys == ["OLD-KEY-1234"]  # empreinte connue : pas de nouvel envoi

    # L'utilisateur remet Synology : la bascule ne se refait pas.
    manager.config.update(create_backup={"agent_ids": ["synology_dsm.abc"]})
    with patch("custom_components.icm_supervision.agent.PlatformClient", return_value=fake):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert manager.config.data.create_backup.agent_ids == ["synology_dsm.abc"]


async def test_auto_configuration_enables_daily_encrypted_backups(hass):
    fake = FakePlatform()
    entry = await _setup(hass, fake)
    data = hass.data[BACKUP_DOMAIN].config.data
    assert data.automatic_backups_configured is True
    assert data.create_backup.agent_ids == [f"{DOMAIN}.{entry.entry_id}"]
    assert len(data.create_backup.password) == 34
    assert data.schedule.recurrence == "daily" and data.retention.copies == 3
    assert hass.data[BACKUP_DOMAIN].config.data.schedule.to_dict()["recurrence"] == "daily"


async def test_options_disable_agent_and_switch(hass):
    fake = FakePlatform()
    entry = await _setup(hass, fake, options={"backup_agent": False})
    assert f"{DOMAIN}.{entry.entry_id}" not in hass.data[BACKUP_DOMAIN].backup_agents
    assert "backup_configured" not in entry.data


async def test_unload_removes_agent(hass):
    fake = FakePlatform()
    entry = await _setup(hass, fake)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}" not in hass.data[BACKUP_DOMAIN].backup_agents


async def test_no_switch_while_platform_cannot_receive(hass):
    fake = FakePlatform()
    fake.backup_receive = False  # dossier du NAS encore en lecture seule
    assert await async_setup_component(hass, BACKUP_DOMAIN, {})
    manager = hass.data[BACKUP_DOMAIN]
    manager.config.update(create_backup={"agent_ids": ["synology_dsm.abc"], "password": "KEY-1"},
                          automatic_backups_configured=True)
    entry = await _setup(hass, fake)
    assert manager.config.data.create_backup.agent_ids == ["synology_dsm.abc"]
    assert "backup_configured" not in entry.data

    fake.backup_receive = True  # le NAS accepte maintenant les envois
    await entry.runtime_data.send_full()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert manager.config.data.create_backup.agent_ids == [f"{DOMAIN}.{entry.entry_id}"]
