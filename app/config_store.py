"""Чтение и безопасная запись конфига zapret2 (через смонтированный /host)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from app.fsutil import atomic_write_bytes

MAX_BYTES = 1_000_000
KEEP_BACKUPS = 10


class ConfigError(RuntimeError):
    """Ошибка чтения/записи конфига."""


class ConfigNotFound(ConfigError):
    """Файл конфига не найден."""


class ConfigStore:
    def __init__(
        self,
        path: str,
        max_bytes: int = MAX_BYTES,
        keep_backups: int = KEEP_BACKUPS,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.keep_backups = keep_backups
        self._lock = threading.RLock()

    @property
    def display_path(self) -> str:
        text = str(self.path)
        if text.startswith("/host/"):
            return text[len("/host") :]
        return text

    def read(self) -> dict:
        with self._lock:
            return self._read_locked()

    def _read_locked(self) -> dict:
        try:
            stat = self.path.stat()
        except FileNotFoundError as exc:
            raise ConfigNotFound(
                f"Файл не найден: {self.display_path}"
            ) from exc
        if stat.st_size > self.max_bytes:
            raise ConfigError("Файл слишком большой для редактирования")
        try:
            content = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"Не удалось прочитать файл: {exc}") from exc
        return {
            "path": self.display_path,
            "content": content,
            "size": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
                timespec="seconds"
            ),
        }

    def write(self, content: str) -> dict:
        if "\x00" in content:
            raise ConfigError("Конфиг содержит нулевые байты")
        data = content.encode("utf-8")
        if len(data) > self.max_bytes:
            raise ConfigError("Слишком большой объём для записи")

        with self._lock:
            if not self.path.exists():
                raise ConfigNotFound(
                    f"Файл не найден: {self.display_path}"
                )
            self._check_syntax(data)
            self.backup_locked()
            self._replace_locked(data)
            self._prune_locked()
            return self._read_locked()

    def backup(self) -> str:
        with self._lock:
            if not self.path.exists():
                raise ConfigNotFound(
                    f"Файл не найден: {self.display_path}"
                )
            return self.backup_locked()

    def backup_locked(self) -> str:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"{self.path.name}.bak.{stamp}")
        counter = 1
        while target.exists():
            target = self.path.with_name(
                f"{self.path.name}.bak.{stamp}-{counter}"
            )
            counter += 1
        try:
            with open(self.path, "rb") as src, open(target, "wb") as dst:
                while chunk := src.read(65536):
                    dst.write(chunk)
            os.chmod(target, 0o600)
        except OSError as exc:
            raise ConfigError(
                f"Не удалось создать резервную копию: {exc}"
            ) from exc
        return target.name

    def _replace_locked(self, data: bytes) -> None:
        try:
            atomic_write_bytes(self.path, data, mode=0o600)
        except OSError as exc:
            raise ConfigError(f"Не удалось записать конфиг: {exc}") from exc

    def _prune_locked(self) -> None:
        items: list[tuple[float, Path]] = []
        for path in self.path.parent.glob(f"{self.path.name}.bak.*"):
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
        items.sort(key=lambda pair: pair[0], reverse=True)
        for _mtime, old in items[self.keep_backups :]:
            try:
                old.unlink()
            except OSError:
                pass

    def _check_syntax(self, data: bytes) -> None:
        try:
            handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
                "wb", prefix="zapret-config-", suffix=".sh", delete=False
            )
        except OSError as exc:
            raise ConfigError(f"Не удалось создать временный файл: {exc}") from exc

        tmp_name = handle.name
        try:
            with handle:
                handle.write(data)
            proc = subprocess.run(
                ["sh", "-n", tmp_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ConfigError(
                "Нет sh для проверки синтаксиса конфига; запись отменена"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ConfigError(
                "Проверка синтаксиса не завершилась вовремя"
            ) from exc
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "").strip()
            raise ConfigError(
                "Синтаксис конфига некорректен:\n" + (message or "sh -n")
            )
