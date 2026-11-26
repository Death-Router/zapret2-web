"""Бэкапы и восстановление конфига, пресетов, списков и данных."""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from app.config_store import ConfigError, ConfigStore
from app.fsutil import atomic_write_bytes
from app.lists import ListError, save_list
from app.presets import PresetError, preset_path, save_preset

HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))
CONFIG_PATH = Path(
    os.getenv("ZAPRET_CONFIG_PATH", "/host/opt/zapret2/config")
)
CONFIG_DIR = CONFIG_PATH.parent
DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
PRESET_TRASH = DATA_ROOT / "managed" / "trash"
LIST_BACKUP = DATA_ROOT / "lists" / ".backups"
LIST_TRASH = DATA_ROOT / "lists" / ".trash"
BACKUP_ROOT = Path(
    os.getenv(
        "ZAPRET_BACKUP_ROOT", str(HOST_ROOT / "var" / "backups" / "zapret2")
    )
)

_TS = r"\d{8}-\d{6}"
_PRESET_TRASH_RE = re.compile(
    rf"^({_TS})(?:-\d+)?-(?:([a-z0-9][a-z0-9-]{{0,40}})@)?(.+)\.txt$"
)
_LIST_BACKUP_RE = re.compile(rf"^(.+?\.txt)\.({_TS}(?:-\d+)?)$")
_LIST_TRASH_RE = re.compile(rf"^({_TS})(?:-\d+)?-(.+\.txt)$")
_CONFIG_BAK_RE = re.compile(r"^config\.bak\..+")
_DATA_RE = re.compile(rf"^data-{_TS}(?:-\d+)?\.tar\.gz$")
_CONFIG_ARCHIVE_RE = re.compile(rf"^config-{_TS}(?:-\d+)?$")
MAX_ARCHIVE_MEMBERS = 20_000
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024


class BackupError(RuntimeError):
    """Ошибка работы с бэкапом."""


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _safe_child(directory: Path, filename: str) -> Path:
    value = (filename or "").strip()
    if not value or Path(value).name != value:
        raise BackupError(f"Некорректное имя файла: {filename!r}")
    path = directory / value
    try:
        if path.resolve().parent != directory.resolve():
            raise BackupError("Путь выходит за пределы каталога")
    except (OSError, RuntimeError) as exc:
        raise BackupError(f"Не удалось проверить путь: {exc}") from exc
    return path


def _entry(path: Path, **extra) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "size": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
            timespec="seconds"
        ),
        **extra,
    }


def list_backups() -> dict:
    config: list[dict] = []
    if CONFIG_DIR.exists():
        for path in CONFIG_DIR.glob("config.bak.*"):
            if path.is_file():
                try:
                    config.append(_entry(path))
                except OSError:
                    continue

    preset_trash: list[dict] = []
    if PRESET_TRASH.exists():
        for path in PRESET_TRASH.glob("*.txt"):
            match = _PRESET_TRASH_RE.match(path.name)
            if not match:
                continue
            target_set = match.group(2) or ""
            target_name = match.group(3)
            try:
                preset_trash.append(
                    _entry(
                        path,
                        target=(
                            f"{target_set}/{target_name}"
                            if target_set
                            else target_name
                        ),
                        set=target_set or None,
                    )
                )
            except OSError:
                continue

    list_backups: list[dict] = []
    if LIST_BACKUP.exists():
        for path in LIST_BACKUP.iterdir():
            match = _LIST_BACKUP_RE.match(path.name)
            if not match or not path.is_file():
                continue
            try:
                list_backups.append(
                    _entry(path, target=match.group(1))
                )
            except OSError:
                continue

    list_trash: list[dict] = []
    if LIST_TRASH.exists():
        for path in LIST_TRASH.iterdir():
            match = _LIST_TRASH_RE.match(path.name)
            if not match or not path.is_file():
                continue
            try:
                list_trash.append(
                    _entry(path, target=match.group(2))
                )
            except OSError:
                continue

    data: list[dict] = []
    config_archives: list[dict] = []
    if BACKUP_ROOT.exists():
        for path in BACKUP_ROOT.iterdir():
            if not path.is_file():
                continue
            try:
                if _DATA_RE.match(path.name):
                    data.append(_entry(path))
                elif _CONFIG_ARCHIVE_RE.match(path.name):
                    config_archives.append(_entry(path))
            except OSError:
                continue

    def by_mtime(items: list[dict]) -> list[dict]:
        return sorted(items, key=lambda item: item["mtime"], reverse=True)

    return {
        "config": by_mtime(config),
        "preset_trash": by_mtime(preset_trash),
        "list_backups": by_mtime(list_backups),
        "list_trash": by_mtime(list_trash),
        "data": by_mtime(data),
        "config_archives": by_mtime(config_archives),
        "backup_root": str(BACKUP_ROOT).replace(str(HOST_ROOT), "", 1)
        or str(BACKUP_ROOT),
    }


def create_config_backup(store: ConfigStore | None = None) -> dict:
    try:
        target_store = store or ConfigStore(str(CONFIG_PATH))
        name = target_store.backup()
    except (ConfigError, OSError) as exc:
        raise BackupError(str(exc)) from exc
    path = target_store.path.parent / name
    return _entry(path)


def read_config_backup(name: str) -> str:
    if not _CONFIG_BAK_RE.match(name or ""):
        raise BackupError(f"Некорректное имя бэкапа: {name!r}")
    path = _safe_child(CONFIG_DIR, name)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise BackupError(f"Бэкап не найден: {name}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise BackupError(f"Не удалось прочитать {name}: {exc}") from exc


def read_config_archive(name: str) -> str:
    if not _CONFIG_ARCHIVE_RE.match(name or ""):
        raise BackupError(f"Некорректное имя архива конфига: {name!r}")
    path = _safe_child(BACKUP_ROOT, name)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise BackupError(f"Архив не найден: {name}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise BackupError(f"Не удалось прочитать {name}: {exc}") from exc


def restore_preset(filename: str) -> dict:
    path = _safe_child(PRESET_TRASH, filename)
    match = _PRESET_TRASH_RE.match(path.name)
    if not match:
        raise BackupError(f"Некорректное имя файла корзины: {filename!r}")
    target_set = match.group(2) or "local"
    target = match.group(3)
    if preset_path(target, target_set).exists():
        raise BackupError(f"Пресет уже существует: {target}")
    try:
        content = path.read_text(encoding="utf-8")
        save_preset(target, content, target_set)
    except (OSError, UnicodeDecodeError, PresetError) as exc:
        raise BackupError(str(exc)) from exc
    return {"restored": f"{target_set}/{target}"}


def restore_list(kind: str, filename: str) -> dict:
    if kind == "backup":
        directory = LIST_BACKUP
        pattern = _LIST_BACKUP_RE
        target_group = 1
    elif kind == "trash":
        directory = LIST_TRASH
        pattern = _LIST_TRASH_RE
        target_group = 2
    else:
        raise BackupError(f"Неизвестный тип списка: {kind!r}")

    path = _safe_child(directory, filename)
    match = pattern.match(path.name)
    if not match:
        raise BackupError(f"Некорректное имя файла: {filename!r}")
    target = match.group(target_group)
    try:
        content = path.read_text(encoding="utf-8")
        save_list(target, content, force=True)
    except (OSError, UnicodeDecodeError, ListError) as exc:
        raise BackupError(str(exc)) from exc
    return {"restored": target}


def _data_archive_filter(
    tarinfo: tarfile.TarInfo,
) -> tarfile.TarInfo | None:
    parts = PurePosixPath(tarinfo.name.replace("\\", "/")).parts
    if parts == ("zapret2", "managed", "auth.json"):
        return None
    return tarinfo


def create_data_archive() -> dict:
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = _now()
    suffix = ""
    counter = 1
    while (
        (BACKUP_ROOT / f"data-{stamp}{suffix}.tar.gz").exists()
        or (BACKUP_ROOT / f"config-{stamp}{suffix}").exists()
    ):
        suffix = f"-{counter}"
        counter += 1
    data_name = f"data-{stamp}{suffix}.tar.gz"
    data_path = BACKUP_ROOT / data_name
    config_name = f"config-{stamp}{suffix}"
    config_path = BACKUP_ROOT / config_name
    try:
        fd = os.open(
            data_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(fd, "wb") as raw_handle:
            with tarfile.open(fileobj=raw_handle, mode="w:gz") as archive:
                archive.add(
                    DATA_ROOT,
                    arcname="zapret2",
                    filter=_data_archive_filter,
                )
        os.chmod(data_path, 0o600)
        atomic_write_bytes(config_path, CONFIG_PATH.read_bytes(), mode=0o600)
    except (OSError, tarfile.TarError) as exc:
        data_path.unlink(missing_ok=True)
        config_path.unlink(missing_ok=True)
        raise BackupError(f"Не удалось создать архив: {exc}") from exc
    return {
        "data": data_name,
        "config": config_name,
        "size": data_path.stat().st_size,
    }


def _data_archive_path(filename: str) -> Path:
    if not _DATA_RE.match(filename or ""):
        raise BackupError(f"Некорректное имя архива: {filename!r}")
    path = _safe_child(BACKUP_ROOT, filename)
    if not path.exists():
        raise BackupError(f"Архив не найден: {filename}")
    return path


def extract_data_archive(filename: str) -> Path:
    path = _data_archive_path(filename)
    target = Path(tempfile.mkdtemp(prefix="zapret2-restore-"))
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise BackupError("Слишком много файлов в архиве")
            total_bytes = 0
            for member in members:
                name = member.name
                if name.startswith("/") or ".." in Path(name).parts:
                    raise BackupError(
                        f"Некорректный путь в архиве: {name}"
                    )
                if not (member.isfile() or member.isdir()):
                    raise BackupError(
                        f"Специальный файл в архиве: {name}"
                    )
                if member.isfile():
                    total_bytes += max(0, member.size)
                    if total_bytes > MAX_ARCHIVE_BYTES:
                        raise BackupError("Распакованный архив слишком большой")
            archive.extractall(target, members=members, filter="data")
        if not (target / "zapret2").is_dir():
            raise BackupError("В архиве нет каталога zapret2")
        return target
    except BackupError:
        shutil.rmtree(target, ignore_errors=True)
        raise
    except (OSError, tarfile.TarError) as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise BackupError(f"Не удалось распаковать архив: {exc}") from exc


def replace_data_root(extracted: Path) -> None:
    source = extracted / "zapret2"
    if not source.is_dir():
        raise BackupError("В архиве нет каталога zapret2")
    auth_file = DATA_ROOT / "managed" / "auth.json"
    preserved_auth: bytes | None = None
    try:
        if auth_file.is_file():
            preserved_auth = auth_file.read_bytes()
        for child in DATA_ROOT.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(source, DATA_ROOT, dirs_exist_ok=True)
        if auth_file.is_file():
            auth_file.unlink()
        for root, _directories, files in os.walk(DATA_ROOT):
            os.chmod(root, 0o755)
            for filename in files:
                try:
                    os.chmod(os.path.join(root, filename), 0o644)
                except OSError:
                    pass
        if preserved_auth is not None:
            atomic_write_bytes(auth_file, preserved_auth, mode=0o600)
    except OSError as exc:
        raise BackupError(f"Не удалось восстановить данные: {exc}") from exc
