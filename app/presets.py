"""Пресеты zapret2: конвертация, импорт папки, ассеты и метаданные."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from app.strategies import StrategyError, parse_strategy_options

BASE_DIR = Path(__file__).resolve().parent.parent
CONVERTER = (
    BASE_DIR
    / "tools"
    / "zapret-preset-import"
    / "tools"
    / "winws2-to-nfqws2.sh"
)
DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
PRESETS_DIR = DATA_ROOT / "presets"
MANAGED_DIR = DATA_ROOT / "managed"
STATE_FILE = MANAGED_DIR / "state.json"
TRASH_DIR = MANAGED_DIR / "trash"
HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))
INSTALL_DIR = Path(
    (os.getenv("ZAPRET_INSTALL_DIR") or "/opt/zapret2").strip()
)
INSTALL_ROOT = HOST_ROOT / INSTALL_DIR.as_posix().lstrip("/")

MAX_PRESET_BYTES = 2_000_000
MAX_IMPORT_BYTES = 100 * 1024 * 1024
MAX_IMPORT_FILES = 10_000
KINDS = ("lua", "bin", "lists")

_PORT_RE = re.compile(
    r"^#\s*NFQWS2_PORTS_(TCP|UDP)=(\S+)\s*$", re.MULTILINE
)
_REF_PATTERNS = [
    (re.compile(r'--lua-init=@(?:"([^"]+)"|(\S+))'), "lua"),
    (re.compile(r'--blob=[^:\s]+:@(?:"([^"]+)"|(\S+))'), "bin"),
    (re.compile(r'--wf-raw-part=@(?:"([^"]+)"|(\S+))'), "windivert"),
]
_LIST_OPT_RE = re.compile(
    r"(--(?:hostlist|hostlist-exclude|hostlist-auto|ipset|ipset-exclude))="
    r'(?:"([^"]+)"|([^\s"]+))'
)
_NAME_RE = re.compile(r"^[^\x00/\\]{1,120}$")


class PresetError(RuntimeError):
    """Ошибка работы с пресетом."""


class PresetNotFound(PresetError):
    """Пресет не найден."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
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
        raise PresetError(f"Не удалось записать {path}: {exc}") from exc


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


def _safe_name(name: str) -> str:
    value = (name or "").strip()
    if not value or not _NAME_RE.match(value) or value in (".", ".."):
        raise PresetError(f"Некорректное имя пресета: {name!r}")
    return value


def preset_path(name: str) -> Path:
    safe = _safe_name(name)
    path = PRESETS_DIR / f"{safe}.txt"
    try:
        if path.resolve().parent != PRESETS_DIR.resolve():
            raise PresetError("Путь пресета выходит за пределы каталога")
    except OSError:
        pass
    return path


def meta_path(name: str) -> Path:
    return PRESETS_DIR / f"{_safe_name(name)}.json"


def _read_meta(name: str) -> dict:
    try:
        return json.loads(meta_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(name: str, data: dict) -> None:
    try:
        _atomic_write_json(meta_path(name), data)
    except PresetError:
        pass


def get_active() -> str | None:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("active")
    except (OSError, ValueError):
        return None


def set_active(name: str) -> None:
    MANAGED_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        STATE_FILE, {"active": _safe_name(name), "updated_at": _now()}
    )


def clear_active() -> None:
    try:
        STATE_FILE.unlink()
    except OSError:
        pass


def _split_ref(raw: str, default_kind: str) -> tuple[str, str] | None:
    value = raw.strip().strip('"').replace("\\", "/")
    if not value or value.startswith("$") or "://" in value:
        return None
    value = value.lstrip("./")
    parts = [part for part in value.split("/") if part and part != "."]
    if not parts:
        return None
    lowered = [part.lower() for part in parts]

    for kind in ("lua", "bin", "lists", "windivert.filter"):
        if kind in lowered:
            index = len(lowered) - 1 - lowered[::-1].index(kind)
            rel = "/".join(parts[index + 1 :])
            if not rel:
                return None
            if kind == "windivert.filter":
                return "windivert", rel
            return kind, rel

    if default_kind == "windivert":
        return "windivert", value
    if default_kind in KINDS:
        if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
            return None
        if (
            default_kind == "lists"
            and "/" not in value
            and not lowered[-1].endswith((".txt", ".list", ".gz"))
        ):
            return None
        return default_kind, value
    return None


def asset_refs(text: str) -> list[dict]:
    seen: set[str] = set()
    refs: list[dict] = []

    def add(raw: str, default_kind: str, optional: bool = False) -> None:
        if raw in seen:
            return
        split = _split_ref(raw, default_kind)
        if split is None:
            return
        seen.add(raw)
        kind, rel = split
        refs.append(
            {
                "raw": raw,
                "kind": kind,
                "rel": rel,
                "optional": optional,
            }
        )

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for pattern, default_kind in _REF_PATTERNS:
            for match in pattern.finditer(stripped):
                value = match.group(1) or match.group(2)
                add(value.strip(), default_kind)
        for match in _LIST_OPT_RE.finditer(stripped):
            option = match.group(1)
            value = match.group(2) or match.group(3)
            add(value.strip(), "lists", option == "--hostlist-auto")
    return refs


def check_assets(text: str) -> list[str]:
    missing: list[str] = []
    for ref in asset_refs(text):
        if ref["kind"] == "windivert" or ref.get("optional"):
            continue
        target = DATA_ROOT / ref["kind"] / ref["rel"]
        if target.exists():
            continue
        raw_path = Path(ref["raw"])
        if raw_path.is_absolute() and raw_path.exists():
            continue
        missing.append(f"{ref['kind']}/{ref['rel']}")
    return missing


def asset_details(text: str) -> list[dict]:
    details: list[dict] = []
    for ref in asset_refs(text):
        target = DATA_ROOT / ref["kind"] / ref["rel"]
        details.append(
            {
                "kind": ref["kind"],
                "rel": ref["rel"],
                "path": str(target)
                if ref["kind"] != "windivert"
                else ref["raw"],
                "exists": ref["kind"] == "windivert" or target.exists(),
                "optional": bool(ref.get("optional")),
            }
        )
    return details


def _count_strategies(text: str) -> int:
    try:
        return len(parse_strategy_options(text).strategies)
    except StrategyError:
        return max(1, text.count("--new") + 1)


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
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise PresetError("Пресет пуст")
    if not CONVERTER.exists():
        raise PresetError("Конвертер пресетов не найден в образе")

    with tempfile.TemporaryDirectory(prefix="zapret-preset-") as tmp:
        source = Path(tmp) / "preset.txt"
        source.write_text(text, encoding="utf-8")
        try:
            proc = subprocess.run(
                [
                    "bash",
                    str(CONVERTER),
                    "-e",
                    str(DATA_ROOT),
                    str(source),
                    "active",
                ],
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


def list_presets() -> list[dict]:
    active = get_active()
    items: list[dict] = []
    if not PRESETS_DIR.exists():
        return items
    for path in sorted(PRESETS_DIR.glob("*.txt"), key=lambda p: p.name.lower()):
        name = path.stem
        try:
            text = path.read_text(encoding="utf-8")
            stat = path.stat()
            missing = check_assets(text)
            meta = _read_meta(name)
            items.append(
                {
                    "name": name,
                    "file": path.name,
                    "strategies": _count_strategies(text),
                    "assets_ok": not missing,
                    "missing": missing,
                    "mtime": datetime.fromtimestamp(
                        stat.st_mtime
                    ).isoformat(timespec="seconds"),
                    "size": stat.st_size,
                    "active": name == active,
                    "imported_at": meta.get("imported_at"),
                }
            )
        except (OSError, UnicodeDecodeError):
            continue
    return items


def read_preset(name: str) -> dict:
    path = preset_path(name)
    try:
        text = path.read_text(encoding="utf-8")
        stat = path.stat()
    except FileNotFoundError as exc:
        raise PresetNotFound(f"Пресет не найден: {name}") from exc
    return {
        "name": _safe_name(name),
        "content": text,
        "strategies": _count_strategies(text),
        "assets": asset_details(text),
        "missing": check_assets(text),
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
            timespec="seconds"
        ),
        "size": stat.st_size,
        "active": get_active() == name,
        "meta": _read_meta(name),
    }


def save_preset(name: str, content: str) -> dict:
    if "\x00" in content:
        raise PresetError("Пресет содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > MAX_PRESET_BYTES:
        raise PresetError("Пресет слишком большой")
    if not content.strip():
        raise PresetError("Пресет пуст")
    path = preset_path(name)
    _atomic_write_text(path, content)
    meta = _read_meta(name)
    meta.update({"updated_at": _now()})
    _write_meta(name, meta)
    return read_preset(name)


def delete_preset(name: str) -> None:
    path = preset_path(name)
    if not path.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    target = TRASH_DIR / f"{stamp}-{path.name}"
    counter = 1
    while target.exists():
        target = TRASH_DIR / f"{stamp}-{counter}-{path.name}"
        counter += 1
    _atomic_write_bytes(target, path.read_bytes())
    path.unlink()

    meta = meta_path(name)
    if meta.exists():
        try:
            meta_target = TRASH_DIR / f"{stamp}-{meta.name}"
            _atomic_write_bytes(meta_target, meta.read_bytes())
            meta.unlink()
        except OSError:
            pass
    if get_active() == name:
        clear_active()


def copy_preset(name: str, new_name: str) -> dict:
    source = preset_path(name)
    if not source.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")
    target = preset_path(new_name)
    if target.exists():
        raise PresetError(f"Пресет уже существует: {new_name}")
    text = source.read_text(encoding="utf-8")
    _atomic_write_text(target, text)
    meta = _read_meta(name)
    meta.update({"copied_from": name, "imported_at": _now()})
    _write_meta(new_name, meta)
    return read_preset(new_name)


def _relative_parts(name: str) -> list[str]:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in ("..", "") for part in path.parts):
        raise PresetError(f"Недопустимый путь: {name}")
    if path.parts and re.match(r"^[A-Za-z]:$", path.parts[0]):
        raise PresetError(
            "Путь содержит диск Windows (C:). Выберите папку, а не диск."
        )
    return list(path.parts)


def _decode_preset(data: bytes, rel: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PresetError(f"Пресет {rel} не в UTF-8") from exc


def _classify_files(
    files: dict[str, bytes],
) -> tuple[dict[str, dict], dict[tuple[str, ...], bytes]]:
    presets: dict[str, dict] = {}
    assets: dict[tuple[str, ...], bytes] = {}
    entries: list[tuple[list[str], list[str], bytes]] = []
    has_presets_dir = False

    for name, data in files.items():
        parts = _relative_parts(name)
        lowered = [part.lower() for part in parts]
        entries.append((parts, lowered, data))
        if "presets" in lowered:
            has_presets_dir = True

    for parts, lowered, data in entries:
        if "presets" in lowered:
            index = len(lowered) - 1 - lowered[::-1].index("presets")
            rel = "/".join(parts[index + 1 :])
            if rel.lower().endswith(".txt"):
                presets[rel] = {
                    "text": _decode_preset(data, rel),
                    "base": tuple(parts[:index]),
                }
            continue

        # lua/bin/lists — ассеты; сохраняем полный путь, чтобы найти
        # файл относительно каталога пресета.
        asset_kind = None
        for kind in KINDS:
            if kind in lowered:
                asset_kind = kind
                break
        if asset_kind is not None:
            assets[tuple(parts)] = data
            continue

        # Если выбран корень Zapret GUI, вне presets/ пресетов нет.
        if has_presets_dir:
            continue

        if parts and parts[-1].lower().endswith(".txt"):
            rel = "/".join(parts)
            presets[rel] = {
                "text": _decode_preset(data, rel),
                "base": (),
            }

    return presets, assets


def _find_asset(
    assets: dict[tuple[str, ...], bytes],
    kind: str,
    rel: str,
    base: tuple[str, ...] = (),
) -> bytes | None:
    rel_parts = PurePosixPath(rel).parts
    suffix = (kind, *rel_parts)
    exact = assets.get(tuple(base) + suffix)
    if exact is not None:
        return exact

    # Ассеты могли быть выбраны отдельной папкой: ищем по хвосту пути.
    matches = [
        data
        for parts, data in assets.items()
        if len(parts) >= len(suffix) and parts[-len(suffix) :] == suffix
    ]
    if len(matches) == 1:
        return matches[0]

    # Запасной вариант — уникальное имя файла внутри нужного каталога.
    basename = rel_parts[-1].lower() if rel_parts else ""
    if not basename:
        return None
    matches = [
        data
        for parts, data in assets.items()
        if parts
        and parts[-1].lower() == basename
        and kind in (part.lower() for part in parts)
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _install_asset(kind: str, rel: str) -> Path | None:
    for root in (INSTALL_ROOT, INSTALL_DIR):
        path = root / kind / rel
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _unique_name(name: str, used: set[str]) -> str:
    candidate = name
    counter = 2
    while candidate in used:
        candidate = f"{name}-{counter}"
        counter += 1
    return candidate


def _import_one(
    name: str,
    text: str,
    assets: dict[tuple[str, ...], bytes],
    overwrite: bool,
    source: str,
    base: tuple[str, ...] = (),
    validator: Callable[[str, str], None] | None = None,
) -> dict:
    path = preset_path(name)
    if path.exists() and not overwrite:
        raise PresetError("Пресет уже существует (включите перезапись)")

    refs = asset_refs(text)
    missing: list[str] = []
    used: set[str] = set()
    written: set[str] = set()
    slug = _safe_name(name)
    rewritten = text

    for ref in refs:
        if ref["kind"] == "windivert":
            continue

        kind = ref["kind"]
        rel = ref["rel"]
        target = DATA_ROOT / kind / rel
        source_data = _find_asset(assets, kind, rel, base)

        if source_data is None:
            if target.exists():
                pass
            else:
                install_source = _install_asset(kind, rel)
                if install_source is not None:
                    try:
                        source_data = install_source.read_bytes()
                    except OSError as exc:
                        raise PresetError(
                            f"Не удалось прочитать {install_source}: {exc}"
                        ) from exc
                elif ref.get("optional"):
                    _atomic_write_bytes(target, b"")
                    written.add(str(target))
                else:
                    missing.append(f"{kind}/{rel}")
                    continue

        if source_data is not None:
            if target.exists():
                try:
                    same = _sha256(target.read_bytes()) == _sha256(source_data)
                except OSError:
                    same = False
                if not same:
                    target = (
                        DATA_ROOT
                        / kind
                        / "_presets"
                        / slug
                        / rel
                    )
                    _atomic_write_bytes(target, source_data)
                    written.add(str(target))
            else:
                _atomic_write_bytes(target, source_data)
                written.add(str(target))

        used.add(str(target))
        final_text = str(target)
        if ref["raw"] != final_text:
            rewritten = rewritten.replace(ref["raw"], final_text)

    if missing:
        raise PresetError(
            "Не хватает файлов: " + ", ".join(sorted(set(missing))[:20])
        )

    if validator is not None:
        validator(name, rewritten)

    _atomic_write_text(path, rewritten)
    _write_meta(
        name,
        {
            "name": name,
            "source": source,
            "imported_at": _now(),
            "assets_used": sorted(used),
            "assets_written": sorted(written),
            "missing": [],
            "strategies": _count_strategies(rewritten),
        },
    )
    return {
        "name": name,
        "assets_used": sorted(used),
        "assets_written": sorted(written),
        "strategies": _count_strategies(rewritten),
    }


def import_tree(
    files: dict[str, bytes],
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
) -> dict:
    if not files:
        raise PresetError("Не передано ни одного файла")
    if len(files) > MAX_IMPORT_FILES:
        raise PresetError("Слишком много файлов")
    if sum(len(data) for data in files.values()) > MAX_IMPORT_BYTES:
        raise PresetError("Слишком большой объём файлов")

    presets, assets = _classify_files(files)
    if not presets:
        raise PresetError(
            "Не найдено пресетов (*.txt). Выберите папку с пресетами."
        )

    imported: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    used: set[str] = set()
    written: set[str] = set()
    names: set[str] = set()

    for rel, entry in sorted(presets.items(), key=lambda item: item[0].lower()):
        text = entry["text"]
        base_path = entry["base"]
        stem = PurePosixPath(rel).stem.strip() or "preset"
        try:
            name = _unique_name(_safe_name(stem), names)
            names.add(name)
            result = _import_one(
                name,
                text,
                assets,
                overwrite,
                rel,
                base_path,
                validator,
            )
            used.update(result.pop("assets_used", []))
            written.update(result.pop("assets_written", []))
            imported.append(result)
        except PresetError as exc:
            message = str(exc)
            if "уже существует" in message:
                skipped.append({"preset": stem, "reason": message})
            else:
                errors.append({"preset": stem, "error": message})

    return {
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
        "assets_used": len(used),
        "assets_copied": len(written),
    }
