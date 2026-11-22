"""Конвертация виндовых пресетов winws2 в опции nfqws2."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from app.strategies import StrategyError, parse_strategy_options

BASE_DIR = Path(__file__).resolve().parent.parent
CONVERTER = (
    BASE_DIR
    / "tools"
    / "zapret-preset-import"
    / "tools"
    / "winws2-to-nfqws2.sh"
)
DATA_ROOT = os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2")
MAX_PRESET_BYTES = 2_000_000

_PORT_RE = re.compile(
    r"^#\s*NFQWS2_PORTS_(TCP|UDP)=(\S+)\s*$", re.MULTILINE
)


class PresetError(RuntimeError):
    """Не удалось сконвертировать пресет."""


def _safe_filename(filename: str) -> str:
    parts = re.split(r"[\\/]", filename or "preset.txt")
    name = parts[-1].strip() or "preset.txt"
    return name[:120]


def _extract_ports(report: str) -> dict:
    ports = {"tcp": "", "udp": ""}
    for protocol, value in _PORT_RE.findall(report):
        ports[protocol.lower()] = value
    return ports


def convert_preset(data: bytes, filename: str) -> dict:
    if len(data) > MAX_PRESET_BYTES:
        raise PresetError("Файл пресета слишком большой (максимум 2 МБ)")
    if b"\x00" in data:
        raise PresetError("Файл содержит нулевые байты")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PresetError("Пресет должен быть в кодировке UTF-8") from exc

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise PresetError("Пресет пуст")
    if not CONVERTER.exists():
        raise PresetError("Конвертер пресетов не найден в образе")

    with tempfile.TemporaryDirectory(prefix="zapret-preset-") as tmp:
        source = Path(tmp) / "preset.txt"
        source.write_text(text, encoding="utf-8")
        try:
            proc = subprocess.run(
                ["bash", str(CONVERTER), "-e", DATA_ROOT, str(source), "active"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PresetError(
                "Конвертация не завершилась за 60 секунд"
            ) from exc
        except OSError as exc:
            raise PresetError(
                f"Не удалось запустить конвертер: {exc}"
            ) from exc

        if proc.returncode != 0:
            message = ((proc.stderr or "") + (proc.stdout or "")).strip()
            raise PresetError(
                message[-4000:]
                or f"Конвертер завершился с кодом {proc.returncode}"
            )

        try:
            strategy_set = parse_strategy_options(proc.stdout)
        except StrategyError as exc:
            raise PresetError(
                f"Не удалось разобрать результат конвертера: {exc}"
            ) from exc

        if not strategy_set.strategies:
            raise PresetError("В пресете не найдено ни одной стратегии")

        report = proc.stderr or ""
        return {
            "filename": _safe_filename(filename),
            "global_lines": strategy_set.global_lines,
            "strategies": [
                {"name": item.name, "lines": item.lines}
                for item in strategy_set.strategies
            ],
            "ports": _extract_ports(report),
            "report": report[-12000:],
        }
