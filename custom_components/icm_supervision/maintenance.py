"""Maintenance à distance (option « Maintenance par IA ») : journaux, états, fichiers, services.

Garde-fous appliqués ici, quel que soit ce que demande la plateforme :
- fichiers limités au dossier de configuration ; jamais secrets.yaml, .storage, .cloud, clés,
  bases de données ni fichiers cachés sensibles ;
- mots de passe et jetons masqués dans les journaux, les fichiers et les états ;
- écriture : empreinte du fichier lu exigée (pas d'écrasement d'une modification faite entre-temps),
  copie de l'ancienne version dans .icm_backups/, vérification de la configuration et retour à
  l'ancienne version si elle n'est plus valide ; refus si le fichier contient des secrets en clair.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from homeassistant.core import HomeAssistant

BACKUP_DIR = ".icm_backups"
MAX_FILE = 512 * 1024
MAX_DATA = 600_000
MAX_LIST = 500
MAX_LINES = 2000
MAX_STATES = 500
KEEP_BACKUPS = 20
MASK = "«masqué»"

BLOCKED_NAMES = ("secrets.yaml", "secrets.yml", ".storage", ".cloud", ".ssh", ".git", "SERVICE_ACCOUNT.json",
                 "google_assistant_service_account.json")
BLOCKED_PATTERNS = ("*.db", "*.db-wal", "*.db-shm", "*.sqlite", "*.pem", "*.key", "*.crt", "*.p12", "*.pfx",
                    "id_rsa*", "id_ed25519*", "*.tar", "*.tar.gz", ".env", "*.env", "secrets*.yaml")

_SENSITIVE_KEY = r"[\w-]*(?:password|passwd|pwd|token|api[_-]?key|apikey|secret|private[_-]?key|access[_-]?key|" \
                 r"client[_-]?secret|auth[_-]?key)[\w-]*"
_YAML_SECRET = re.compile(rf"(?im)^(\s*-?\s*[\"']?{_SENSITIVE_KEY}[\"']?\s*:\s*)(?!!secret\b|!env_var\b)(?=\S)([^#\n]*?)(\s*(?:#.*)?)$")
_JSON_SECRET = re.compile(rf"(?i)(\"{_SENSITIVE_KEY}\"\s*:\s*)\"[^\"]*\"")
_INLINE = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + MASK),
    (re.compile(rf"(?i)({_SENSITIVE_KEY}=)[^&\s\"']+"), r"\1" + MASK),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), MASK),
    (re.compile(r"(?i)(://[^:/\s@]+:)[^@\s/]+(@)"), r"\1" + MASK + r"\2"),
]
_SENSITIVE_ATTR = re.compile(rf"(?i)^{_SENSITIVE_KEY}$|^entity_picture$|^access_token$")


class MaintenanceError(Exception):
    """Refus lisible renvoyé à la plateforme."""


# --- Masquage ---------------------------------------------------------------------------

def mask_text(text: str) -> tuple[str, bool]:
    """Masque les secrets en clair ; renvoie (texte, quelque chose a-t-il été masqué)."""
    out = _YAML_SECRET.sub(lambda m: m.group(1) + MASK + m.group(3) if m.group(2).strip() else m.group(0), text)
    out = _JSON_SECRET.sub(lambda m: m.group(1) + f'"{MASK}"', out)
    for pattern, repl in _INLINE:
        out = pattern.sub(repl, out)
    return out, out != text


def mask_value(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_ATTR.search(key):
        return MASK
    if isinstance(value, dict):
        return {k: mask_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_value(v) for v in value]
    if isinstance(value, str):
        return mask_text(value)[0]
    return value


# --- Chemins ----------------------------------------------------------------------------

def blocked(parts: tuple[str, ...]) -> bool:
    for part in parts:
        if part in BLOCKED_NAMES or any(fnmatch.fnmatch(part.lower(), p) for p in BLOCKED_PATTERNS):
            return True
    return False


def safe_path(root: Path, relative: str, *, must_exist: bool = True) -> Path:
    """Chemin relatif au dossier de configuration, vérifié (pas de sortie, pas de fichier protégé)."""
    rel = PurePosixPath(str(relative or "").replace("\\", "/").strip().lstrip("/"))
    if ".." in rel.parts:
        raise MaintenanceError("Chemin refusé.")
    if blocked(rel.parts):
        raise MaintenanceError("Fichier protégé : jamais transmis (secrets, clés, base de données).")
    root = root.resolve()
    path = (root / str(rel)).resolve() if str(rel) not in (".", "") else root
    if path != root and root not in path.parents:
        raise MaintenanceError("Chemin hors du dossier de configuration.")
    if path != root and blocked(path.relative_to(root).parts):
        raise MaintenanceError("Fichier protégé : jamais transmis (secrets, clés, base de données).")
    if must_exist and not path.exists():
        raise MaintenanceError(f"Introuvable : {rel}")
    return path


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- Fichiers (exécuté dans un fil séparé : accès disque) -----------------------------------

def list_dir(root: Path, relative: str) -> dict:
    path = safe_path(root, relative)
    if not path.is_dir():
        raise MaintenanceError("Ce n'est pas un dossier.")
    entries = []
    for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if blocked((child.name,)):
            continue
        try:
            st = child.stat()
        except OSError:
            continue
        entries.append({"nom": child.name, "type": "dossier" if child.is_dir() else "fichier",
                        "taille": None if child.is_dir() else st.st_size,
                        "modifie": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
        if len(entries) >= MAX_LIST:
            break
    rel = str(path.relative_to(root.resolve())) if path != root.resolve() else ""
    return {"dossier": rel.replace("\\", "/"), "elements": entries, "tronque": len(entries) >= MAX_LIST}


def read_file(root: Path, relative: str) -> dict:
    path = safe_path(root, relative)
    if not path.is_file():
        raise MaintenanceError("Ce n'est pas un fichier.")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE:
        raise MaintenanceError(f"Fichier trop gros ({len(raw)} octets, {MAX_FILE} au plus).")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MaintenanceError("Fichier binaire : lecture refusée.") from None
    shown, masked = mask_text(text)
    return {"chemin": relative, "empreinte": sha256(raw), "taille": len(raw), "masque": masked,
            "contenu": shown, "copies": backups_of(root, path)}


def backups_of(root: Path, path: Path) -> list[str]:
    folder = root.resolve() / BACKUP_DIR / path.relative_to(root.resolve()).parent
    if not folder.is_dir():
        return []
    return sorted((p.name for p in folder.glob(path.name + ".*") if p.is_file()), reverse=True)[:KEEP_BACKUPS]


def _keep_copy(root: Path, path: Path) -> str:
    rel = path.relative_to(root.resolve())
    folder = root.resolve() / BACKUP_DIR / rel.parent
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{path.name}.{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    (folder / name).write_bytes(path.read_bytes())
    for old in sorted(folder.glob(path.name + ".*"), reverse=True)[KEEP_BACKUPS:]:
        old.unlink(missing_ok=True)
    return name


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.icm-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_file(root: Path, relative: str, content: str, expected: str) -> tuple[Path, bytes | None, str | None]:
    """Écrit un fichier ; renvoie (chemin, ancien contenu ou None si nouveau, nom de la copie)."""
    if MASK in content:
        raise MaintenanceError("Le contenu contient « «masqué» » : relisez le fichier, les secrets ne se modifient pas ici.")
    data = content.encode("utf-8")
    if len(data) > MAX_FILE:
        raise MaintenanceError("Contenu trop gros.")
    path = safe_path(root, relative, must_exist=False)
    if path.exists():
        if not path.is_file():
            raise MaintenanceError("Ce n'est pas un fichier.")
        old = path.read_bytes()
        if expected != sha256(old):
            raise MaintenanceError("Le fichier a changé depuis sa lecture : relisez-le avant de le modifier.")
        if mask_text(old.decode("utf-8", errors="replace"))[1]:
            raise MaintenanceError("Ce fichier contient des secrets en clair : déplacez-les d'abord dans "
                                   "secrets.yaml (« !secret »). Modification refusée.")
        copy = _keep_copy(root, path)
        _atomic_write(path, data)
        return path, old, copy
    if expected:
        raise MaintenanceError("Le fichier n'existe plus.")
    if not path.parent.is_dir():
        raise MaintenanceError("Dossier parent introuvable.")
    _atomic_write(path, data)
    return path, None, None


def restore_file(root: Path, relative: str, copy: str) -> tuple[Path, bytes, str]:
    path = safe_path(root, relative)
    if copy not in backups_of(root, path):
        raise MaintenanceError("Copie inconnue pour ce fichier (voir « copies » à la lecture).")
    source = root.resolve() / BACKUP_DIR / path.relative_to(root.resolve()).parent / copy
    old = path.read_bytes()
    keep = _keep_copy(root, path)
    _atomic_write(path, source.read_bytes())
    return path, old, keep


def undo(root: Path, path: Path, old: bytes | None, copy: str | None) -> None:
    """Remet le fichier comme avant (et retire la copie devenue inutile)."""
    if old is None:
        path.unlink(missing_ok=True)
    else:
        _atomic_write(path, old)
    if copy:
        (root.resolve() / BACKUP_DIR / path.relative_to(root.resolve()).parent / copy).unlink(missing_ok=True)


# --- États --------------------------------------------------------------------------------

def states(hass: HomeAssistant, pattern: str, limit: int) -> dict:
    pattern = (pattern or "*").strip()
    if "*" not in pattern and "." not in pattern:
        pattern = pattern + ".*"  # un domaine seul : lumières, capteurs…
    found = [s for s in hass.states.async_all() if fnmatch.fnmatch(s.entity_id, pattern)
             or fnmatch.fnmatch(str(s.attributes.get("friendly_name", "")).lower(), pattern.lower())]
    found.sort(key=lambda s: s.entity_id)
    out = [{"entity_id": s.entity_id, "etat": s.state, "change": s.last_changed.isoformat(timespec="seconds"),
            "attributs": mask_value(dict(s.attributes))} for s in found[:limit]]
    return {"filtre": pattern, "total": len(found), "entites": out}


# --- Journaux -----------------------------------------------------------------------------

async def _collect(result: Any, limit: int) -> list[str]:
    if isinstance(result, (bytes, bytearray)):
        result = result.decode("utf-8", errors="replace")
    if isinstance(result, str):
        return result.splitlines()[-limit:]
    lines: list[str] = []
    async for line in result:  # itérateur de lignes du client du Superviseur
        lines.append(line.decode("utf-8", errors="replace") if isinstance(line, (bytes, bytearray)) else str(line))
    return [line.rstrip("\n") for line in lines][-limit:]


async def read_logs(hass: HomeAssistant, source: str, lines: int, slug: str = "", boot: int | None = None) -> list[str]:
    """Dernières lignes d'un journal, par le client du Superviseur (ou le fichier home-assistant.log)."""
    lines = max(10, min(MAX_LINES, lines))
    if source not in ("core", "supervisor", "host", "addon"):
        raise MaintenanceError("Source inconnue : core, supervisor, host ou addon.")
    if source == "addon" and not re.fullmatch(r"[a-z0-9_]+", slug or ""):
        raise MaintenanceError("Indiquez le module (slug).")
    if "hassio" in hass.config.components:
        return await _supervisor_logs(hass, source, lines, slug, boot)
    if source != "core":
        raise MaintenanceError("Pas de Superviseur sur cette installation : seul le journal de Home Assistant est lisible.")
    log_file = Path(hass.config.path("home-assistant.log"))
    if not log_file.is_file():
        raise MaintenanceError("Journal de Home Assistant introuvable.")

    def _tail() -> list[str]:
        with log_file.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 2_000_000))
            return fh.read().decode("utf-8", errors="replace").splitlines()[-lines:]
    return await hass.async_add_executor_job(_tail)


async def _supervisor_logs(hass: HomeAssistant, source: str, lines: int, slug: str, boot: int | None) -> list[str]:
    from homeassistant.components import hassio
    client = hassio.get_supervisor_client(hass)
    owner = {"core": getattr(client, "homeassistant", None), "supervisor": getattr(client, "supervisor", None),
             "host": getattr(client, "host", None)}.get(source, getattr(client, "addons", None))
    method = getattr(owner, "addon_logs" if source == "addon" else "logs", None)
    if method is not None:  # client récent du Superviseur
        from aiohasupervisor.models.host import LogsOptions
        kwargs: dict[str, Any] = {"read_timeout": 20}
        if boot is not None:
            kwargs["boot"] = boot
        args = (slug,) if source == "addon" else ()
        return await _collect(await method(*args, LogsOptions(lines=lines, no_colors=True), **kwargs), lines)
    # Client plus ancien : même requête, par le lien de Home Assistant avec le Superviseur.
    from homeassistant.components.hassio.const import DATA_COMPONENT
    path = {"core": "/core/logs", "supervisor": "/supervisor/logs", "host": "/host/logs",
            "addon": f"/addons/{slug}/logs"}[source]
    if boot is not None:
        path += f"/boots/{int(boot)}"
    text = await hass.data[DATA_COMPONENT].send_command(path, method="get", timeout=30, return_text=True,
                                                         params={"lines": lines, "no_colors": ""})
    return await _collect(text, lines)


def filter_logs(lines: list[str], contains: str) -> list[str]:
    if contains:
        needle = contains.lower()
        lines = [line for line in lines if needle in line.lower()]
    text, _ = mask_text("\n".join(lines))
    out = text.splitlines()
    while out and len("\n".join(out)) > MAX_DATA:
        out = out[len(out) // 10 or 1:]
    return out


# --- Services -------------------------------------------------------------------------------

async def call_service(hass: HomeAssistant, domain: str, service: str, data: dict, target: dict) -> dict:
    if not hass.services.has_service(domain, service):
        raise MaintenanceError(f"Service inconnu : {domain}.{service}")
    payload = {**(data or {}), **(target or {})}
    want_response = False
    try:
        from homeassistant.core import SupportsResponse
        want_response = hass.services.supports_response(domain, service) != SupportsResponse.NONE
    except Exception:  # noqa: BLE001 - version ancienne
        want_response = False
    response = await hass.services.async_call(domain, service, payload, blocking=True,
                                              return_response=want_response)
    out: dict[str, Any] = {"service": f"{domain}.{service}", "fait": True}
    if response is not None:
        text = json.dumps(mask_value(response), ensure_ascii=False, default=str)
        out["reponse"] = json.loads(text) if len(text) <= MAX_DATA else text[:MAX_DATA]
    return out
