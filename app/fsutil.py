"""Общие файловые операции: атомарная запись через временный файл."""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Записать файл так, чтобы читатель видел либо старое, либо новое содержимое.

    При ошибке временный файл удаляется, исходный путь не меняется.
    Ошибки ОС пробрасываются как OSError; обёртку в доменное исключение делает вызывающий код.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
