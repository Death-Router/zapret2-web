"""Пресеты zapret2: конвертация, импорт ZIP, ассеты и метаданные."""

from __future__ import annotations

import functools
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from app.fsutil import atomic_write_bytes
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

MAX_PRESET_BYTES = 2_000_000
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_ZIP_FILES = 10_000
MAX_PRESET_NAME_LEN = 120
RESERVED_NAMES = frozenset({"sources"})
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
_NAME_RE = re.compile(rf"^[^\x00/\\]{{1,{MAX_PRESET_NAME_LEN}}}$")
_SET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")

LOCAL_SET = "local"
SET_TITLES: dict[str, str] = {
    LOCAL_SET: "Локальные",
    "zapretgui": "Zapret2 GUI",
    "magisk-zapret2": "Magisk Zapret2",
    "zui": "ZUI",
    "zapret2-youtube-discord": "YouTube & Discord",
}


class PresetError(RuntimeError):
    """Ошибка работы с пресетом."""


class PresetNotFound(PresetError):
    """Пресет не найден."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    try:
        atomic_write_bytes(path, data)
    except OSError as exc:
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
    if value.lower() in RESERVED_NAMES:
        raise PresetError(
            f"Имя «{value}» зарезервировано API; выберите другое"
        )
    return value


def normalize_set(set_id: str | None) -> str:
    value = (set_id or "").strip().lower()
    if not value:
        return LOCAL_SET
    if not _SET_RE.match(value):
        raise PresetError(f"Некорректный набор пресетов: {set_id!r}")
    return value


def set_title(set_id: str) -> str:
    return SET_TITLES.get(set_id, set_id)


def _split_preset_ref(name: str, set_id: str | None = None) -> tuple[str, str]:
    """Разобрать ссылку на пресет: `набор/имя` или просто `имя`."""
    if set_id is not None:
        return normalize_set(set_id), str(name or "").strip()
    text = str(name or "").strip()
    if "/" in text:
        prefix, rest = text.split("/", 1)
        if _SET_RE.match(prefix):
            return prefix, rest
    return LOCAL_SET, text


def set_path(set_id: str) -> Path:
    return PRESETS_DIR / normalize_set(set_id)


def preset_path(name: str, set_id: str | None = None) -> Path:
    target_set, target_name = _split_preset_ref(name, set_id)
    safe = _safe_name(target_name)
    directory = set_path(target_set)
    path = directory / f"{safe}.txt"
    try:
        if path.resolve().parent != directory.resolve():
            raise PresetError("Путь пресета выходит за пределы набора")
    except (OSError, RuntimeError) as exc:
        raise PresetError(f"Не удалось проверить путь пресета: {exc}") from exc
    if not path.exists():
        # На Linux «Foo.TXT» и «foo.txt» — разные файлы; ищем без учёта регистра.
        try:
            matches = [
                item
                for item in directory.iterdir()
                if item.is_file() and item.name.lower() == path.name.lower()
            ]
        except OSError:
            matches = []
        if len(matches) == 1:
            return matches[0]
    return path


def meta_path(name: str, set_id: str | None = None) -> Path:
    target_set, target_name = _split_preset_ref(name, set_id)
    return set_path(target_set) / f"{_safe_name(target_name)}.json"


def _read_meta(name: str, set_id: str | None = None) -> dict:
    try:
        return json.loads(meta_path(name, set_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(name: str, data: dict, set_id: str | None = None) -> None:
    try:
        _atomic_write_json(meta_path(name, set_id), data)
    except PresetError:
        pass


def _legacy_meta(name: str) -> dict:
    try:
        return json.loads(
            (PRESETS_DIR / f"{name}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}


def _infer_set(meta: dict) -> str:
    """Определить набор по мета: origin, иначе единственный известный источник."""
    origin = str(meta.get("origin") or "").strip()
    if origin and _SET_RE.match(origin):
        return origin
    hashes = meta.get("source_hashes") or {}
    if isinstance(hashes, dict):
        keys = {
            key
            for key in hashes
            if isinstance(key, str) and _SET_RE.match(key)
        }
        if len(keys) == 1:
            return keys.pop()
    return LOCAL_SET


def _reassign_legacy_sets() -> None:
    """Перенести пресеты без origin из «Локальных» в набор по source_hashes."""
    local_dir = set_path(LOCAL_SET)
    if not local_dir.is_dir():
        return
    active = _read_state_active()
    new_active = active
    for meta_file in sorted(local_dir.glob("*.json")):
        name = meta_file.stem
        try:
            _safe_name(name)
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, PresetError):
            continue
        if str(meta.get("origin") or "").strip():
            continue
        target_set = _infer_set(meta)
        if target_set == LOCAL_SET:
            continue
        source_txt = local_dir / f"{name}.txt"
        if not source_txt.exists():
            continue
        target_dir = set_path(target_set)
        if (target_dir / source_txt.name).exists():
            continue
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            os.replace(source_txt, target_dir / source_txt.name)
            os.replace(meta_file, target_dir / meta_file.name)
        except OSError:
            continue
        meta["origin"] = target_set
        meta["set"] = target_set
        _write_meta(name, meta, target_set)
        if active == f"{LOCAL_SET}/{name}":
            new_active = f"{target_set}/{name}"
    if new_active != active and new_active:
        _set_state_active(new_active)


def ensure_layout() -> None:
    """Разложить старые плоские пресеты по наборам (идемпотентно)."""
    if not PRESETS_DIR.is_dir():
        return
    try:
        entries = [e for e in os.scandir(PRESETS_DIR) if e.is_file()]
    except OSError:
        return
    if entries:
        _migrate_flat_files(entries)
    key = str(PRESETS_DIR)
    if key not in _LAYOUT_READY:
        _reassign_legacy_sets()
        _LAYOUT_READY.add(key)


def _migrate_flat_files(entries: list[os.DirEntry[str]]) -> None:
    moved: dict[str, str] = {}
    for entry in entries:
        if not entry.name.lower().endswith(".txt"):
            continue
        name = entry.name[:-4]
        try:
            _safe_name(name)
        except PresetError:
            continue
        target_set = _infer_set(_legacy_meta(name))
        directory = set_path(target_set)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / entry.name
            if not target.exists():
                os.replace(entry.path, target)
            else:
                Path(entry.path).unlink(missing_ok=True)
            meta_src = PRESETS_DIR / f"{name}.json"
            meta_dst = directory / f"{name}.json"
            if meta_src.exists() and not meta_dst.exists():
                os.replace(meta_src, meta_dst)
            moved[name] = target_set
        except OSError:
            continue

    for entry in entries:
        if not entry.name.lower().endswith(".json"):
            continue
        name = entry.name[:-5]
        try:
            _safe_name(name)
        except PresetError:
            continue
        target_set = moved.get(name)
        if target_set is None:
            target_set = _infer_set(_legacy_meta(name))
        directory = set_path(target_set)
        target = directory / entry.name
        try:
            if not target.exists():
                os.replace(entry.path, target)
            else:
                Path(entry.path).unlink(missing_ok=True)
        except OSError:
            continue

    active = _read_state_active()
    if active and "/" not in active:
        _set_state_active(f"{moved.get(active, LOCAL_SET)}/{active}")


def list_sets() -> list[dict]:
    ensure_layout()
    counts: dict[str, int] = {}
    if PRESETS_DIR.is_dir():
        try:
            with os.scandir(PRESETS_DIR) as iterator:
                for entry in iterator:
                    if not entry.is_dir() or not _SET_RE.match(entry.name):
                        continue
                    try:
                        with os.scandir(entry.path) as files:
                            counts[entry.name] = sum(
                                1
                                for item in files
                                if item.name.lower().endswith(".txt")
                            )
                    except OSError:
                        counts[entry.name] = 0
        except OSError:
            pass

    order = [LOCAL_SET, *(sid for sid in REMOTE_SOURCES if sid != LOCAL_SET)]
    order.extend(sorted(sid for sid in counts if sid not in order))
    return [
        {
            "id": sid,
            "title": set_title(sid),
            "count": counts.get(sid, 0),
        }
        for sid in order
    ]


def _read_state_active() -> str | None:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("active")
    except (OSError, ValueError):
        return None


def _set_state_active(preset_id: str) -> None:
    MANAGED_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        STATE_FILE, {"active": preset_id, "updated_at": _now()}
    )


def get_active() -> str | None:
    value = _read_state_active()
    if not value:
        return None
    if "/" in value:
        prefix, name = value.split("/", 1)
        if _SET_RE.match(prefix):
            return f"{prefix}/{name}"
    for set_id in [s["id"] for s in list_sets()]:
        if preset_path(value, set_id).exists():
            return f"{set_id}/{value}"
    return f"{LOCAL_SET}/{value}"


def set_active(name: str, set_id: str | None = None) -> None:
    target_set, target_name = _split_preset_ref(name, set_id)
    _set_state_active(f"{target_set}/{_safe_name(target_name)}")


def clear_active() -> None:
    try:
        STATE_FILE.unlink()
    except OSError:
        pass


def _replace_ref(text: str, raw: str, replacement: str) -> str:
    """Заменить ссылку на ассет только там, где она стоит целым аргументом.

    Голая подстрока не подходит: `lists/a.txt` не должен менять `lists/a.txt.bak`
    или `/var/lib/zapret2/lists/a.txt` (уже переписанный путь).
    """
    pattern = re.compile(
        r"(?<![^\s\"'=@])" + re.escape(raw) + r"(?=[\s\"']|$)",
        re.MULTILINE,
    )
    return pattern.sub(lambda _match: replacement, text)


def _safe_asset_target(
    kind: str, rel: str, conflict_digest: str | None = None
) -> Path:
    if kind not in KINDS:
        raise PresetError(f"Недопустимый тип ассета: {kind!r}")
    if not rel or "\x00" in rel or "\\" in rel:
        raise PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    posix = PurePosixPath(rel)
    if posix.is_absolute() or any(
        part in ("", ".", "..") for part in posix.parts
    ):
        raise PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    if re.match(r"^[A-Za-z]:", posix.parts[0]):
        raise PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    raw_base = DATA_ROOT / kind
    if conflict_digest is not None:
        raw_base = raw_base / "_presets" / conflict_digest
    candidate = raw_base.joinpath(*posix.parts)
    try:
        resolved_base = raw_base.resolve()
        resolved_target = candidate.resolve()
    except OSError as exc:
        raise PresetError(f"Недопустимый путь ассета: {kind}/{rel}") from exc
    if resolved_target == resolved_base or not resolved_target.is_relative_to(
        resolved_base
    ):
        raise PresetError(
            f"Путь ассета выходит за пределы каталога: {kind}/{rel}"
        )
    return candidate


@functools.lru_cache(maxsize=4096)
def _split_ref(raw: str, default_kind: str) -> tuple[str, str] | None:
    value = raw.strip().strip('"').replace("\\", "/")
    if not value or value.startswith("$") or "://" in value:
        return None
    while value.startswith("./"):
        value = value[2:]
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

    if "files" in lowered and default_kind in KINDS:
        index = len(lowered) - 1 - lowered[::-1].index("files")
        rel = "/".join(parts[index + 1 :])
        if not rel:
            return None
        return default_kind, rel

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
        return default_kind, "/".join(parts)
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
        if "@" in stripped:
            for pattern, default_kind in _REF_PATTERNS:
                for match in pattern.finditer(stripped):
                    value = match.group(1) or match.group(2)
                    add(value.strip(), default_kind)
        if "list" in stripped or "ipset" in stripped:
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
        try:
            target = _safe_asset_target(ref["kind"], ref["rel"])
        except PresetError:
            missing.append(f"{ref['kind']}/{ref['rel']}")
            continue
        if target.exists():
            continue
        raw_path = Path(ref["raw"])
        if (
            raw_path.is_absolute()
            and ".." not in raw_path.parts
            and raw_path.exists()
        ):
            continue
        missing.append(f"{ref['kind']}/{ref['rel']}")
    return missing


def asset_details(text: str) -> list[dict]:
    details: list[dict] = []
    for ref in asset_refs(text):
        if ref["kind"] == "windivert":
            details.append(
                {
                    "kind": ref["kind"],
                    "rel": ref["rel"],
                    "path": ref["raw"],
                    "exists": True,
                    "optional": bool(ref.get("optional")),
                }
            )
            continue
        try:
            target = _safe_asset_target(ref["kind"], ref["rel"])
            exists = target.exists()
            path_str = str(target)
        except PresetError:
            exists = False
            path_str = f"{ref['kind']}/{ref['rel']}"
        details.append(
            {
                "kind": ref["kind"],
                "rel": ref["rel"],
                "path": path_str,
                "exists": exists,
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
            stderr = (proc.stderr or "").strip()
            stdout = (proc.stdout or "").strip()
            message = stderr or stdout
            detail = message[-4000:]
            raise PresetError(
                f"Конвертер завершился с кодом {proc.returncode}: "
                + (detail or "нет вывода")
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


_PRESET_LIST_LOCK = threading.Lock()
_LAYOUT_READY: set[str] = set()
_PRESET_LIST_CACHE: dict[
    str,
    tuple[
        tuple[int, int, int],
        tuple[tuple[tuple[str, str, str], ...], int, str | None],
    ],
] = {}


def list_presets(set_id: str | None = None) -> list[dict]:
    ensure_layout()
    active = get_active()
    items: list[dict] = []
    sets = list_sets()
    if set_id is not None:
        target_set = normalize_set(set_id)
        sets = [item for item in sets if item["id"] == target_set]
    if not PRESETS_DIR.exists():
        return items

    exists_cache: dict[tuple[str, str, str], bool] = {}
    seen_paths: set[str] = set()

    for current in sets:
        directory = set_path(current["id"])
        if not directory.is_dir():
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue

        txt_entries: list[os.DirEntry[str]] = []
        json_mtimes: dict[str, int] = {}
        for entry in entries:
            low = entry.name.lower()
            if not entry.is_file():
                continue
            if low.endswith(".txt"):
                txt_entries.append(entry)
            elif low.endswith(".json"):
                try:
                    json_mtimes[entry.name[:-5]] = entry.stat().st_mtime_ns
                except OSError:
                    pass

        txt_entries.sort(key=lambda e: e.name.lower())
        for entry in txt_entries:
            seen_paths.add(entry.path)
            name = entry.name[:-4]
            try:
                stat = entry.stat()
                key = (
                    stat.st_mtime_ns,
                    stat.st_size,
                    json_mtimes.get(name, 0),
                )
                with _PRESET_LIST_LOCK:
                    cached = _PRESET_LIST_CACHE.get(entry.path)
                if cached and cached[0] == key:
                    req_assets, strategies, imported_at = cached[1]
                else:
                    text = Path(entry.path).read_text(encoding="utf-8")
                    refs = asset_refs(text)
                    req_assets = tuple(
                        (ref["kind"], ref["rel"], ref["raw"])
                        for ref in refs
                        if ref["kind"] != "windivert"
                        and not ref.get("optional")
                    )
                    strategies = _count_strategies(text)
                    imported_at = _read_meta(name, current["id"]).get(
                        "imported_at"
                    )
                    with _PRESET_LIST_LOCK:
                        _PRESET_LIST_CACHE[entry.path] = (
                            key,
                            (req_assets, strategies, imported_at),
                        )

                missing: list[str] = []
                for kind, rel, raw in req_assets:
                    akey = (kind, rel, raw)
                    ok = exists_cache.get(akey)
                    if ok is None:
                        try:
                            target = _safe_asset_target(kind, rel)
                            ok = target.exists()
                        except PresetError:
                            ok = False
                        if not ok:
                            raw_path = Path(raw)
                            ok = (
                                raw_path.is_absolute()
                                and ".." not in raw_path.parts
                                and raw_path.exists()
                            )
                        exists_cache[akey] = ok
                    if not ok:
                        missing.append(f"{kind}/{rel}")

                preset_id = f"{current['id']}/{name}"
                items.append(
                    {
                        "id": preset_id,
                        "set": current["id"],
                        "set_title": set_title(current["id"]),
                        "name": name,
                        "file": entry.name,
                        "strategies": strategies,
                        "assets_ok": not missing,
                        "missing": missing,
                        "mtime": datetime.fromtimestamp(
                            stat.st_mtime
                        ).isoformat(timespec="seconds"),
                        "size": stat.st_size,
                        "active": preset_id == active,
                        "imported_at": imported_at,
                    }
                )
            except (OSError, UnicodeDecodeError):
                continue

    with _PRESET_LIST_LOCK:
        stale = [k for k in _PRESET_LIST_CACHE if k not in seen_paths]
        for k in stale:
            _PRESET_LIST_CACHE.pop(k, None)
    return items


def read_preset(name: str, set_id: str | None = None) -> dict:
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    try:
        text = path.read_text(encoding="utf-8")
        stat = path.stat()
    except FileNotFoundError as exc:
        raise PresetNotFound(f"Пресет не найден: {name}") from exc
    return {
        "id": f"{target_set}/{target_name}",
        "set": target_set,
        "set_title": set_title(target_set),
        "name": _safe_name(target_name),
        "content": text,
        "strategies": _count_strategies(text),
        "assets": asset_details(text),
        "missing": check_assets(text),
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
            timespec="seconds"
        ),
        "size": stat.st_size,
        "active": get_active() == f"{target_set}/{target_name}",
        "meta": _read_meta(target_name, target_set),
    }


def save_preset(name: str, content: str, set_id: str | None = None) -> dict:
    if "\x00" in content:
        raise PresetError("Пресет содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > MAX_PRESET_BYTES:
        raise PresetError("Пресет слишком большой")
    if not content.strip():
        raise PresetError("Пресет пуст")
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    _atomic_write_text(path, content)
    meta = _read_meta(target_name, target_set)
    meta.update({"updated_at": _now()})
    _write_meta(target_name, meta, target_set)
    return read_preset(target_name, target_set)


def delete_preset(name: str, set_id: str | None = None) -> None:
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    if not path.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    target = TRASH_DIR / f"{stamp}-{target_set}@{path.name}"
    counter = 1
    while target.exists():
        target = TRASH_DIR / f"{stamp}-{counter}-{target_set}@{path.name}"
        counter += 1
    _atomic_write_bytes(target, path.read_bytes())
    path.unlink()

    meta = meta_path(target_name, target_set)
    if meta.exists():
        try:
            meta_target = TRASH_DIR / f"{stamp}-{target_set}@{meta.name}"
            _atomic_write_bytes(meta_target, meta.read_bytes())
            meta.unlink()
        except OSError:
            pass
    if get_active() == f"{target_set}/{target_name}":
        clear_active()


def copy_preset(
    name: str, new_name: str, set_id: str | None = None
) -> dict:
    target_set, target_name = _split_preset_ref(name, set_id)
    source = preset_path(target_name, target_set)
    if not source.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")
    target = preset_path(new_name, target_set)
    if target.exists():
        raise PresetError(f"Пресет уже существует: {new_name}")
    text = source.read_text(encoding="utf-8")
    _atomic_write_text(target, text)
    meta = _read_meta(target_name, target_set)
    meta.update(
        {
            "copied_from": f"{target_set}/{target_name}",
            "imported_at": _now(),
        }
    )
    _write_meta(new_name, meta, target_set)
    return read_preset(new_name, target_set)


def _zip_parts(name: str) -> list[str]:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in ("..", "") for part in path.parts):
        raise PresetError(f"Недопустимый путь: {name}")
    if path.parts and re.match(r"^[A-Za-z]:$", path.parts[0]):
        raise PresetError(
            "Путь содержит диск Windows (C:). Выберите папку, а не диск."
        )
    return list(path.parts)


def _classify_files(
    files: dict[str, bytes],
) -> tuple[dict[str, str], dict[tuple[str, str], bytes]]:
    presets: dict[str, str] = {}
    assets: dict[tuple[str, str], bytes] = {}

    for name, data in files.items():
        parts = _zip_parts(name)
        lowered = [part.lower() for part in parts]

        if "presets" in lowered:
            index = len(lowered) - 1 - lowered[::-1].index("presets")
            rel = "/".join(parts[index + 1 :])
            if rel.lower().endswith(".txt"):
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PresetError(f"Пресет {rel} не в UTF-8") from exc
                # Path.read_text() нормализует CRLF->LF; исходник тоже приводим
                # к LF, иначе сравнение «изменился ли» всегда даёт True.
                presets[rel] = (
                    text.replace("\r\n", "\n").replace("\r", "\n")
                )
            continue

        for kind in KINDS:
            if kind in lowered:
                index = len(lowered) - 1 - lowered[::-1].index(kind)
                rel = "/".join(parts[index + 1 :])
                if rel:
                    assets[(kind, rel)] = data
                break

    return presets, assets


def _read_zip_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    remaining: int,
    err_msg: str,
) -> bytes:
    if info.file_size > remaining:
        raise PresetError(err_msg)
    chunks: list[bytes] = []
    read_total = 0
    try:
        with archive.open(info, "r") as stream:
            while True:
                to_read = min(256 * 1024, remaining - read_total + 1)
                chunk = stream.read(to_read)
                if not chunk:
                    break
                read_total += len(chunk)
                if read_total > remaining:
                    raise PresetError(err_msg)
                chunks.append(chunk)
    except (zipfile.BadZipFile, zlib.error, RuntimeError) as exc:
        raise PresetError(f"Повреждённый ZIP-архив: {exc}") from exc
    return b"".join(chunks)


def _read_zip_files(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_ZIP_BYTES:
        raise PresetError("ZIP слишком большой (максимум 100 МБ)")

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PresetError("Файл не является корректным ZIP") from exc

    files: dict[str, bytes] = {}
    total = 0
    count = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            count += 1
            if count > MAX_ZIP_FILES:
                raise PresetError("Слишком много файлов в ZIP")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise PresetError("Симлинки в ZIP не поддерживаются")

            parts = _zip_parts(info.filename)
            payload = _read_zip_member(
                archive,
                info,
                MAX_ZIP_BYTES - total,
                "Распакованный ZIP слишком большой",
            )
            total += len(payload)
            files["/".join(parts)] = payload

    return files


def _read_zip(data: bytes) -> tuple[dict[str, str], dict[tuple[str, str], bytes]]:
    return _classify_files(_read_zip_files(data))


def _find_asset(
    assets: dict[tuple[str, str], bytes], kind: str, rel: str
) -> bytes | None:
    exact = assets.get((kind, rel))
    if exact is not None:
        return exact
    basename = PurePosixPath(rel).name.lower()
    matches = [
        data
        for (asset_kind, asset_rel), data in assets.items()
        if asset_kind == kind and PurePosixPath(asset_rel).name.lower() == basename
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _unique_name(name: str, used: set[str]) -> str:
    candidate = name
    if candidate not in used:
        return candidate
    counter = 2
    while True:
        suffix = f"-{counter}"
        base = name[: max(1, MAX_PRESET_NAME_LEN - len(suffix))]
        candidate = f"{base}{suffix}"
        if candidate not in used:
            return candidate
        counter += 1


def _preset_version(text: str) -> dict:
    """Версия пресета из его шапки: дата изменения и BuiltinVersion."""
    found: dict[str, str] = {}
    for line in text.splitlines()[:60]:
        match = re.match(
            r"^#\s*(Modified|Created|BuiltinVersion)\s*:\s*(.+?)\s*$",
            line,
            re.IGNORECASE,
        )
        if not match:
            continue
        key = match.group(1).lower()
        found.setdefault(key, match.group(2).strip())
    return {
        "modified": found.get("modified") or found.get("created") or "",
        "builtin": found.get("builtinversion") or "",
    }


def _parse_version_date(value: str) -> datetime | None:
    if not value:
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None)


def _parse_version_numbers(value: str) -> tuple[int, ...] | None:
    parts = re.findall(r"\d+", value or "")
    if not parts:
        return None
    return tuple(int(part) for part in parts)


def _version_newer(incoming: dict, stored: dict) -> bool | None:
    """True — входящая версия новее, False — старее, None — сравнить нельзя."""
    if not stored:
        return None
    incoming_date = _parse_version_date(str(incoming.get("modified") or ""))
    stored_date = _parse_version_date(str(stored.get("modified") or ""))
    if incoming_date and stored_date and incoming_date != stored_date:
        return incoming_date > stored_date

    incoming_numbers = _parse_version_numbers(str(incoming.get("builtin") or ""))
    stored_numbers = _parse_version_numbers(str(stored.get("builtin") or ""))
    if (
        incoming_numbers
        and stored_numbers
        and incoming_numbers != stored_numbers
    ):
        return incoming_numbers > stored_numbers
    return None


def _import_one(
    name: str,
    text: str,
    assets: dict[tuple[str, str], bytes],
    overwrite: bool,
    source: str,
    validator: Callable[[str, str], None] | None = None,
    origin: str = "",
    set_id: str = LOCAL_SET,
) -> dict:
    target_set = normalize_set(set_id)
    path = preset_path(name, target_set)
    if path.exists() and not overwrite:
        raise PresetError("Пресет уже существует (включите перезапись)")

    refs = asset_refs(text)
    missing: list[str] = []
    used: set[str] = set()
    written: set[str] = set()
    pending_writes: list[tuple[Path, bytes]] = []
    pending_dirs: list[Path] = []
    rewritten = text

    for ref in refs:
        if ref["kind"] == "windivert":
            continue
        target = _safe_asset_target(ref["kind"], ref["rel"])
        source_data = _find_asset(assets, ref["kind"], ref["rel"])

        if source_data is None:
            if (
                not target.exists()
                and ref["kind"] == "lists"
                and target.name.lower().startswith("list-")
            ):
                alt_name = target.name[5:]
                if alt_name and alt_name not in (".", ".."):
                    alt_target = target.with_name(alt_name)
                    if alt_target.exists():
                        target = alt_target
            if not target.exists():
                if ref.get("optional"):
                    pending_dirs.append(target.parent)
                    used.add(str(target))
                    final_text = str(target)
                    if ref["raw"] != final_text:
                        rewritten = _replace_ref(rewritten, ref["raw"], final_text)
                    continue
                missing.append(f"{ref['kind']}/{ref['rel']}")
                continue
        else:
            if target.exists():
                try:
                    same = _sha256(target.read_bytes()) == _sha256(source_data)
                except OSError:
                    same = False
                if not same:
                    digest = _sha256(source_data)
                    target = _safe_asset_target(
                        ref["kind"],
                        ref["rel"],
                        conflict_digest=digest[:16],
                    )
                    already_written = False
                    if target.exists():
                        try:
                            already_written = (
                                _sha256(target.read_bytes()) == digest
                            )
                        except OSError:
                            already_written = False
                    if not already_written:
                        pending_writes.append((target, source_data))
                        written.add(str(target))
            else:
                pending_writes.append((target, source_data))
                written.add(str(target))

        used.add(str(target))
        final_text = str(target)
        if ref["raw"] != final_text:
            rewritten = _replace_ref(rewritten, ref["raw"], final_text)

    if missing:
        raise PresetError(
            "Не хватает файлов: " + ", ".join(sorted(set(missing))[:20])
        )

    unchanged = False
    if path.exists() and not pending_writes:
        try:
            unchanged = path.read_text(encoding="utf-8") == rewritten
        except OSError:
            unchanged = False

    meta_before = _read_meta(name, target_set)
    digest = _sha256(text.encode("utf-8"))
    incoming_version = _preset_version(text)
    versions = dict(meta_before.get("source_versions") or {})
    stored_version = versions.get(origin) if origin else None

    if not unchanged and stored_version:
        newer = _version_newer(incoming_version, stored_version)
        if newer is False:
            raise PresetError(
                "версия источника старее установленной — обновление пропущено"
            )

    if not unchanged:
        newly_created: list[Path] = []
        try:
            for directory in pending_dirs:
                directory.mkdir(parents=True, exist_ok=True)
            for target_path, target_data in pending_writes:
                existed = target_path.exists()
                _atomic_write_bytes(target_path, target_data)
                if not existed:
                    newly_created.append(target_path)
            if validator is not None:
                validator(name, rewritten)
        except Exception:
            for created in newly_created:
                try:
                    created.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        hashes = dict(meta_before.get("source_hashes") or {})
        if origin:
            hashes[origin] = digest
            versions[origin] = {**incoming_version, "hash": digest}
        _atomic_write_text(path, rewritten)
        _write_meta(
            name,
            {
                "name": name,
                "set": target_set,
                "source": source,
                "origin": origin or None,
                "source_hashes": hashes,
                "source_versions": versions,
                "imported_at": _now(),
                "assets_used": sorted(used),
                "assets_written": sorted(written),
                "missing": [],
                "strategies": _count_strategies(rewritten),
            },
            target_set,
        )
    else:
        # Пресет не изменился: обновляем сведения об источнике, если их не было.
        if origin:
            hashes = dict(meta_before.get("source_hashes") or {})
            changed_meta = False
            if not hashes.get(origin):
                hashes[origin] = digest
                changed_meta = True
            if versions.get(origin) != {**incoming_version, "hash": digest}:
                versions[origin] = {**incoming_version, "hash": digest}
                changed_meta = True
            if changed_meta:
                meta_before.update(
                    {
                        "name": name,
                        "set": target_set,
                        "source": source,
                        "source_hashes": hashes,
                        "source_versions": versions,
                        "imported_at": meta_before.get("imported_at") or _now(),
                        "strategies": _count_strategies(rewritten),
                    }
                )
                _write_meta(name, meta_before, target_set)
    return {
        "name": name,
        "set": target_set,
        "assets_used": sorted(used),
        "assets_written": sorted(written),
        "strategies": _count_strategies(rewritten),
        "unchanged": unchanged,
    }


def import_tree(
    files: dict[str, bytes],
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    origin: str = "",
    progress: Callable[[dict], None] | None = None,
    set_id: str = LOCAL_SET,
) -> dict:
    target_set = normalize_set(set_id)
    if not files:
        raise PresetError("Не передано ни одного файла")
    if len(files) > MAX_ZIP_FILES:
        raise PresetError("Слишком много файлов")
    if sum(len(data) for data in files.values()) > MAX_ZIP_BYTES:
        raise PresetError("Слишком большой объём файлов")

    presets, assets = _classify_files(files)
    if not presets:
        raise PresetError(
            "Не найдено пресетов (ожидается папка presets с *.txt)"
        )

    imported: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    used: set[str] = set()
    written: set[str] = set()
    names: set[str] = set()
    unchanged_count = 0
    total = len(presets)
    _notify(progress, "import", f"импорт пресетов (0/{total})", 0.0, 0, total)

    for index, (rel, text) in enumerate(
        sorted(presets.items(), key=lambda item: item[0].lower())
    ):
        base = PurePosixPath(rel).stem.strip() or "preset"
        _notify(
            progress,
            "import",
            f"импорт {index + 1}/{total}: {base}",
            (index + 1) / max(1, total),
            index + 1,
            total,
        )
        try:
            name = _unique_name(_safe_name(base), names)
            names.add(name)
            result = _import_one(
                name,
                text,
                assets,
                overwrite,
                rel,
                validator,
                origin,
                target_set,
            )
            used.update(result.pop("assets_used", []))
            written.update(result.pop("assets_written", []))
            imported.append(result)
            if result.get("unchanged"):
                unchanged_count += 1
            else:
                _notify(
                    progress,
                    "updated",
                    f"обновлён: {name}",
                    None,
                    index + 1,
                    total,
                )
        except PresetError as exc:
            message = str(exc)
            if (
                "уже существует" in message
                or "старее" in message
            ):
                skipped.append({"preset": base, "reason": message})
                _notify(
                    progress,
                    "skipped",
                    f"пропущен: {base} — {message}",
                    None,
                    index + 1,
                    total,
                )
            else:
                errors.append({"preset": base, "error": message})
                _notify(
                    progress,
                    "error",
                    f"ошибка: {base} — {message}",
                    None,
                    index + 1,
                    total,
                )

    updated = len(imported) - unchanged_count
    older_skipped = sum(
        1 for item in skipped if "старее" in item.get("reason", "")
    )
    _notify(
        progress,
        "done",
        f"обновлено {updated}, без изменений {unchanged_count}, "
        f"пропущено {len(skipped)}"
        + (f" (старее {older_skipped})" if older_skipped else "")
        + f", ошибок {len(errors)}",
        1.0,
        total,
        total,
    )
    return {
        "imported": imported,
        "updated": updated,
        "unchanged": unchanged_count,
        "skipped": skipped,
        "errors": errors,
        "set": target_set,
        "assets_used": len(used),
        "assets_copied": len(written),
    }


def import_zip(
    data: bytes,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
    set_id: str = LOCAL_SET,
) -> dict:
    return import_tree(
        _read_zip_files(data),
        overwrite,
        validator=validator,
        progress=progress,
        set_id=set_id,
    )


REMOTE_SOURCES: dict[str, dict[str, str]] = {
    "zapretgui": {
        "id": "zapretgui",
        "name": "Zapret2 GUI (140 пресетов winws2)",
        "repo": "zapret-discordyoutube/zapretgui",
        "url": "https://codeload.github.com/zapret-discordyoutube/zapretgui/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/zapretgui/tree/main/src/presets/builtin/winws2",
        "description": "Основной каталог встроенных пресетов Zapret2 GUI (140 шт.)",
        "presets_prefix": "src/presets/builtin/winws2/",
    },
    "magisk-zapret2": {
        "id": "magisk-zapret2",
        "name": "Magisk Zapret2 (98 пресетов + lua/bin/lists)",
        "repo": "zapret-discordyoutube/magisk-zapret2",
        "url": "https://codeload.github.com/zapret-discordyoutube/magisk-zapret2/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/magisk-zapret2/tree/main/zapret2",
        "description": "Наборы nfqws2, Lua-модули, бинарные фейки и списки хостов",
        "subdir": "zapret2/",
    },
    "zui": {
        "id": "zui",
        "name": "Zapret Universal Interface (82 пресета + lua/bin/lists)",
        "repo": "AmantesNihilo/zapret-universal-interface",
        "url": "https://codeload.github.com/AmantesNihilo/zapret-universal-interface/zip/refs/heads/main",
        "html_url": "https://github.com/AmantesNihilo/zapret-universal-interface/tree/main/resources/zapret2",
        "description": "Коллекция пресетов ZUI и альтернативных Lua-скриптов",
        "subdir": "resources/zapret2/",
    },
    "zapret2-youtube-discord": {
        "id": "zapret2-youtube-discord",
        "name": "Zapret2 YouTube & Discord (70 пресетов + lua/bin/lists)",
        "repo": "zapret-discordyoutube/zapret2-youtube-discord",
        "url": "https://codeload.github.com/zapret-discordyoutube/zapret2-youtube-discord/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/zapret2-youtube-discord",
        "description": "Базовый набор пресетов, списков и фейков для YouTube и Discord",
        "subdir": "",
    },
}


def list_remote_sources() -> list[dict[str, str]]:
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "repo": item["repo"],
            "html_url": item["html_url"],
            "description": item["description"],
        }
        for item in REMOTE_SOURCES.values()
    ]


def _download_remote_zip(url: str, timeout: float = 45.0) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(3):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "zapret2-web/0.9.2",
                "Accept": "application/zip, application/octet-stream",
            },
        )
        chunks: list[bytes] = []
        total = 0
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > MAX_ZIP_BYTES:
                        raise PresetError("Архив с GitHub слишком большой (>100 МБ)")
                    chunks.append(chunk)
            return b"".join(chunks)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    raise PresetError(f"Не удалось скачать архив с GitHub: {last_exc}") from last_exc


def _extract_source_files(data: bytes, source: dict[str, str]) -> dict[str, bytes]:
    if len(data) > MAX_ZIP_BYTES:
        raise PresetError("ZIP слишком большой (максимум 100 МБ)")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PresetError("Скачанный архив не является корректным ZIP") from exc

    presets_prefix = source.get("presets_prefix", "")
    subdir = source.get("subdir", "")
    allowed_roots = ("presets/", *(f"{k}/" for k in KINDS))

    files: dict[str, bytes] = {}
    total = 0
    count = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            parts = _zip_parts(info.filename)
            if len(parts) < 2:
                continue
            # Снимаем корневую папку архива GitHub (<repo>-<branch>/).
            rel = "/".join(parts[1:])

            if presets_prefix:
                if not rel.startswith(presets_prefix):
                    continue
                inner = rel[len(presets_prefix) :]
                if not inner or not inner.lower().endswith(".txt"):
                    continue
                mapped = f"presets/{inner}"
            else:
                if subdir and not rel.startswith(subdir):
                    continue
                inner = rel[len(subdir) :] if subdir else rel
                if not inner.startswith(allowed_roots):
                    continue
                mapped = inner

            count += 1
            if count > MAX_ZIP_FILES:
                raise PresetError("Слишком много файлов в архиве источника")
            payload = _read_zip_member(
                archive,
                info,
                MAX_ZIP_BYTES - total,
                "Распакованный архив источника слишком большой",
            )
            total += len(payload)
            files[mapped] = payload

    return files


def _rewrite_against_existing(
    text: str, assets: dict[tuple[str, str], bytes]
) -> str | None:
    """Пересобрать пресет так же, как импорт, но без записи на диск.

    Возвращает ожидаемый текст пресета или None, если ассетов не хватает и
    сравнение невозможно.
    """
    rewritten = text
    cache: dict[str, bytes | None] = {}
    for ref in asset_refs(text):
        kind, rel, raw = ref["kind"], ref["rel"], ref["raw"]
        if kind == "windivert":
            continue
        target = DATA_ROOT / kind / rel
        source_data = _find_asset(assets, kind, rel)

        if source_data is None:
            if not target.exists() and not ref.get("optional"):
                return None
            final = target
        elif not target.exists():
            final = target
        else:
            key = str(target)
            if key not in cache:
                try:
                    cache[key] = target.read_bytes()
                except OSError:
                    cache[key] = None
            existing = cache[key]
            if existing is not None and _sha256(existing) == _sha256(source_data):
                final = target
            else:
                final = DATA_ROOT / kind / "_presets" / _sha256(source_data)[:16] / rel

        final_text = str(final)
        if raw != final_text:
            rewritten = _replace_ref(rewritten, raw, final_text)
    return rewritten


def _notify(
    progress: Callable[[dict], None] | None,
    stage: str,
    message: str,
    fraction: float | None = None,
    current: int | None = None,
    total: int | None = None,
) -> None:
    if progress is None:
        return
    progress(
        {
            "stage": stage,
            "message": message,
            "fraction": fraction,
            "current": current,
            "total": total,
        }
    )


def check_remote_presets(
    source_id: str,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Скачать источник и сравнить его пресеты с установленными.

    Пресеты не изменяются; в meta лишь кэшируется хеш исходника, если его не было.
    """
    source = REMOTE_SOURCES.get((source_id or "").strip())
    if source is None:
        raise PresetError(f"Неизвестный источник пресетов: {source_id!r}")

    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = _download_remote_zip(source["url"])
    _notify(
        progress,
        "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ",
        0.30,
    )
    _notify(progress, "extract", "распаковка архива…", 0.36)
    files = _extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.46)
    presets, assets = _classify_files(files)

    new = changed = unchanged = unknown = older = errors = 0
    target_set = source["id"]
    names: set[str] = set()
    total = len(presets)
    step = max(1, total // 10)
    _notify(progress, "compare", f"сравнение пресетов (0/{total})", 0.50, 0, total)
    for index, (rel, text) in enumerate(
        sorted(presets.items(), key=lambda item: item[0].lower())
    ):
        if progress is not None and index and index % step == 0:
            _notify(
                progress,
                "compare",
                f"сравнение {index}/{total}: {PurePosixPath(rel).name}",
                0.50 + 0.5 * index / max(1, total),
                index,
                total,
            )
        base = PurePosixPath(rel).stem.strip() or "preset"
        try:
            name = _unique_name(_safe_name(base), names)
        except PresetError:
            errors += 1
            continue
        names.add(name)

        path = preset_path(name, target_set)
        if not path.exists():
            new += 1
            continue
        digest = _sha256(text.encode("utf-8"))
        meta = _read_meta(name, target_set)
        hashes = dict(meta.get("source_hashes") or {})
        versions = dict(meta.get("source_versions") or {})
        expected = str(hashes.get(source["id"]) or "")
        if expected:
            if expected == digest:
                unchanged += 1
            else:
                incoming_version = _preset_version(text)
                stored_version = versions.get(source["id"]) or {}
                if _version_newer(incoming_version, stored_version) is False:
                    older += 1
                else:
                    changed += 1
            continue

        candidate = _rewrite_against_existing(text, assets)
        if candidate is None:
            unknown += 1
            continue
        try:
            same_as_source = path.read_text(encoding="utf-8") == candidate
        except OSError:
            same_as_source = False
        if same_as_source:
            # Хеш этого источника отсутствовал: кэшируем его, не меняя пресет.
            hashes[source["id"]] = digest
            versions[source["id"]] = {**_preset_version(text), "hash": digest}
            meta.update(
                {
                    "name": name,
                    "set": target_set,
                    "source": rel,
                    "source_hashes": hashes,
                    "source_versions": versions,
                    "imported_at": meta.get("imported_at") or _now(),
                }
            )
            _write_meta(name, meta, target_set)
            unchanged += 1
        else:
            changed += 1

    _notify(
        progress,
        "done",
        f"готово: новых {new}, изменённых {changed}, без изменений {unchanged}"
        + (f", старее {older}" if older else "")
        + (f", без хеша {unknown}" if unknown else "")
        + (f", ошибок {errors}" if errors else ""),
        1.0,
        total,
        total,
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        "presets": len(presets),
        "assets": len(assets),
        "new": new,
        "changed": changed,
        "unchanged": unchanged,
        "unknown": unknown,
        "older": older,
        "errors": errors,
    }


def sync_remote_presets(
    source_id: str,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    source = REMOTE_SOURCES.get((source_id or "").strip())
    if source is None:
        raise PresetError(f"Неизвестный источник пресетов: {source_id!r}")

    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = _download_remote_zip(source["url"])
    _notify(
        progress,
        "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ",
        0.15,
    )
    _notify(progress, "extract", "распаковка архива…", 0.18)
    files = _extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.22)

    def scaled(event: dict) -> None:
        if progress is None:
            return
        fraction = event.get("fraction")
        if isinstance(fraction, (int, float)):
            event = {**event, "fraction": 0.25 + 0.75 * float(fraction)}
        progress(event)

    result = import_tree(
        files,
        overwrite=overwrite,
        validator=validator,
        origin=source["id"],
        progress=scaled,
        set_id=source["id"],
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        **result,
    }
