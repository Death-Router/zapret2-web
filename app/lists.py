"""Редактор hostlist/ipset файлов zapret2."""

from __future__ import annotations

import ipaddress
import os
import re
from datetime import datetime, timezone
from pathlib import Path

DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
LISTS_DIR = DATA_ROOT / "lists"
BACKUP_DIR = LISTS_DIR / ".backups"
TRASH_DIR = LISTS_DIR / ".trash"
MAX_LIST_BYTES = 5_000_000
MAX_ERRORS = 100

_NAME_RE = re.compile(r"^[^\x00/\\]{1,120}\.txt$", re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"^(?:\*\.)?[\w](?:[\w.-]*[\w])?$", re.UNICODE
)


class ListError(RuntimeError):
    """Ошибка работы со списком."""


class ListNotFound(ListError):
    """Файл списка не найден."""


class ListValidationError(ListError):
    """Список содержит некорректные строки."""

    def __init__(self, validation: dict) -> None:
        self.validation = validation
        errors = validation.get("errors", [])
        super().__init__(
            "Некорректные строки: "
            + "; ".join(
                f"{item['line']}: {item['reason']}" for item in errors[:5]
            )
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_name(name: str) -> str:
    value = (name or "").strip()
    if not value.lower().endswith(".txt"):
        value += ".txt"
    if not _NAME_RE.match(value) or value in (".txt",):
        raise ListError(f"Некорректное имя списка: {name!r}")
    return value


def list_path(name: str) -> Path:
    value = _safe_name(name)
    path = LISTS_DIR / value
    try:
        if path.resolve().parent != LISTS_DIR.resolve():
            raise ListError("Путь списка выходит за пределы каталога")
    except OSError:
        pass
    return path


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ListError(f"Не удалось записать {path.name}: {exc}") from exc


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ListNotFound(f"Список не найден: {path.name}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ListError(f"Не удалось прочитать {path.name}: {exc}") from exc


def _classify_line(line: str) -> tuple[str | None, str | None]:
    stripped = line.strip()
    if not stripped or stripped.startswith(("#", ";")):
        return "comment", None
    try:
        ipaddress.ip_network(stripped, strict=False)
        return "ip", None
    except ValueError:
        pass
    if _DOMAIN_RE.match(stripped):
        return "domain", None
    return "other", "не домен и не IP/CIDR"


def validate_content(content: str) -> dict:
    counts = {"lines": 0, "domains": 0, "ips": 0, "comments": 0, "blank": 0}
    errors: list[dict] = []
    for number, line in enumerate(content.splitlines(), 1):
        counts["lines"] += 1
        if not line.strip():
            counts["blank"] += 1
            continue
        kind, reason = _classify_line(line)
        if kind == "comment":
            counts["comments"] += 1
        elif kind == "ip":
            counts["ips"] += 1
        elif kind == "domain":
            counts["domains"] += 1
        else:
            if len(errors) < MAX_ERRORS:
                errors.append(
                    {
                        "line": number,
                        "text": line.strip()[:120],
                        "reason": reason or "некорректная строка",
                    }
                )
    return {
        "ok": not errors,
        "errors": errors,
        "error_count": len(errors),
        "counts": counts,
    }


def detect_type(name: str, content: str) -> str:
    domains = 0
    ips = 0
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        try:
            ipaddress.ip_network(stripped, strict=False)
            ips += 1
        except ValueError:
            if _DOMAIN_RE.match(stripped):
                domains += 1
        if ips >= 20 or domains >= 20:
            break
    if ips and not domains:
        return "ipset"
    if domains and not ips:
        return "hostlist"
    if ips and domains:
        return "mixed"
    if "ipset" in name.lower():
        return "ipset"
    return "empty"


def _line_count(content: str) -> int:
    if not content:
        return 0
    return content.count("\n") + (0 if content.endswith("\n") else 1)


def list_files() -> list[dict]:
    items: list[dict] = []
    if not LISTS_DIR.exists():
        return items
    for path in sorted(LISTS_DIR.glob("*.txt"), key=lambda p: p.name.lower()):
        try:
            stat = path.stat()
            if stat.st_size > MAX_LIST_BYTES:
                continue
            content = path.read_text(encoding="utf-8")
            items.append(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "lines": _line_count(content),
                    "type": detect_type(path.name, content),
                    "mtime": datetime.fromtimestamp(
                        stat.st_mtime
                    ).isoformat(timespec="seconds"),
                }
            )
        except (OSError, UnicodeDecodeError):
            continue
    return items


def read_list(name: str) -> dict:
    path = list_path(name)
    content = _read_text(path)
    stat = path.stat()
    return {
        "name": path.name,
        "content": content,
        "size": stat.st_size,
        "lines": _line_count(content),
        "type": detect_type(path.name, content),
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
            timespec="seconds"
        ),
        "validation": validate_content(content),
    }


def _backup(path: Path) -> str | None:
    if not path.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"{path.name}.{stamp}"
    counter = 1
    while target.exists():
        target = BACKUP_DIR / f"{path.name}.{stamp}-{counter}"
        counter += 1
    _atomic_write(target, path.read_bytes())
    backups = sorted(
        BACKUP_DIR.glob(f"{path.name}.*"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for old in backups[10:]:
        try:
            old.unlink()
        except OSError:
            pass
    return target.name


def save_list(name: str, content: str, force: bool = False) -> dict:
    if "\x00" in content:
        raise ListError("Список содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > MAX_LIST_BYTES:
        raise ListError("Список слишком большой (максимум 5 МБ)")
    path = list_path(name)
    original = _read_text(path) if path.exists() else None
    if original == content:
        return {**read_list(name), "changed": False, "backup": None}
    validation = validate_content(content)
    if not validation["ok"] and not force:
        raise ListValidationError(validation)
    backup = _backup(path) if path.exists() else None
    _atomic_write(path, data)
    return {
        **read_list(name),
        "changed": True,
        "backup": backup,
        "validation": validation,
    }


def create_list(name: str, content: str = "") -> dict:
    path = list_path(name)
    if path.exists():
        raise ListError(f"Список уже существует: {path.name}")
    validation = validate_content(content)
    if not validation["ok"]:
        raise ListValidationError(validation)
    _atomic_write(path, content.encode("utf-8"))
    return read_list(path.name)


def copy_list(name: str, new_name: str) -> dict:
    source = list_path(name)
    target = list_path(new_name)
    if not source.exists():
        raise ListNotFound(f"Список не найден: {name}")
    if target.exists():
        raise ListError(f"Список уже существует: {target.name}")
    _atomic_write(target, source.read_bytes())
    return read_list(target.name)


def delete_list(name: str) -> None:
    path = list_path(name)
    if not path.exists():
        raise ListNotFound(f"Список не найден: {name}")
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = TRASH_DIR / f"{stamp}-{path.name}"
    counter = 1
    while target.exists():
        target = TRASH_DIR / f"{stamp}-{counter}-{path.name}"
        counter += 1
    _atomic_write(target, path.read_bytes())
    path.unlink()
