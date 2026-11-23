"""FastAPI-приложение для управления сервисом zapret2."""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.config_model import ConfigModel
from app.config_schema import GROUPS, SchemaError, param_meta, validate_value
from app.config_store import ConfigError, ConfigNotFound, ConfigStore
from app.control import ALLOWED_ACTIONS, ControlError, ServiceControl, Settings
from app.backups import (
    BackupError,
    create_config_backup,
    create_data_archive,
    extract_data_archive,
    list_backups,
    read_config_archive,
    read_config_backup,
    replace_data_root,
    restore_list,
    restore_preset,
)
from app.lists import (
    ListError,
    ListNotFound,
    ListValidationError,
    copy_list,
    create_list,
    delete_list,
    list_files,
    read_list,
    save_list,
    validate_content,
)
from app.presets import (
    DATA_ROOT,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_FILES,
    PresetError,
    PresetNotFound,
    clear_active as clear_active_preset,
    convert_preset,
    copy_preset,
    delete_preset,
    get_active as get_active_preset,
    import_tree,
    list_presets,
    read_preset,
    save_preset,
    set_active as set_active_preset,
)
from app.strategies import (
    Strategy,
    StrategyError,
    StrategySet,
    merge_ports,
    parse_strategy_options,
    serialize_strategy_set,
    summarize,
    validate_global_lines,
)
from app.update import UpdateError, Updater, check_updates
from app.validator import DryRunError, DryRunValidator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("zapret2.web")

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "static" / "index.html"

WEB_USER = os.getenv("WEB_USER", "admin")
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "")
CONFIG_PATH = os.getenv("ZAPRET_CONFIG_PATH", "/host/opt/zapret2/config")

settings = Settings.from_env()
control = ServiceControl(settings)
config_store = ConfigStore(CONFIG_PATH)
dry_run = DryRunValidator(control)
updater = Updater(control, dry_run)


class ConfigPayload(BaseModel):
    content: str


class ConfigValuesPayload(BaseModel):
    updates: dict[str, dict]


class StrategyItem(BaseModel):
    name: str = ""
    lines: list[str]


class StrategiesPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    global_lines: list[str] | None = None
    strategies: list[StrategyItem]
    ports: dict[str, str] | None = None
    merge_ports: bool = True
    restart: bool = False
    validate_options: bool = Field(default=True, alias="validate")


class StrategiesValidatePayload(BaseModel):
    global_lines: list[str] | None = None
    strategies: list[StrategyItem]


class UpdatePayload(BaseModel):
    tag: str | None = None
    force: bool = False
    restart: bool = True
    confirm: str = ""


class PresetNamePayload(BaseModel):
    name: str


class PresetCopyPayload(BaseModel):
    name: str
    new_name: str


class PresetContentPayload(BaseModel):
    content: str


class PresetApplyPayload(BaseModel):
    name: str
    restart: bool = False


class ListContentPayload(BaseModel):
    content: str
    force: bool = False


class ListCreatePayload(BaseModel):
    name: str
    content: str = ""


class ListCopyPayload(BaseModel):
    name: str
    new_name: str


class ListValidatePayload(BaseModel):
    content: str


class BackupConfigRestorePayload(BaseModel):
    name: str
    restart: bool = True


class BackupPresetRestorePayload(BaseModel):
    filename: str


class BackupListRestorePayload(BaseModel):
    kind: str
    filename: str


class BackupDataRestorePayload(BaseModel):
    filename: str
    confirm: str = ""


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Сервис: %s, режим управления: %s", settings.service, control.mode
    )
    logger.info("Конфиг: %s", config_store.display_path)
    logger.info("Обновление zapret2: %s", updater.install_dir)
    if not WEB_PASSWORD:
        logger.warning("WEB_PASSWORD не задан — авторизация отключена")
    yield


app = FastAPI(title="zapret2 web control", version="0.8.2", lifespan=lifespan)


def _authorized(header: str | None) -> bool:
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
        user, _, password = decoded.partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return secrets.compare_digest(user, WEB_USER) and secrets.compare_digest(
        password, WEB_PASSWORD
    )


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # /api/health открыт для HEALTHCHECK контейнера.
    if WEB_PASSWORD and request.url.path != "/api/health":
        if not _authorized(request.headers.get("authorization")):
            return Response(
                "Unauthorized",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="zapret2", charset="UTF-8"'
                },
            )
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(INDEX_FILE, media_type="text/html; charset=utf-8")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": settings.service, "mode": control.mode}


@app.get("/api/status")
def status() -> dict:
    try:
        return control.status()
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/service/{action}")
def service_action(action: str) -> dict:
    if action not in ALLOWED_ACTIONS:
        raise HTTPException(
            status_code=400, detail=f"Недопустимое действие: {action}"
        )
    try:
        return control.action(action)
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/logs")
def logs(lines: int = 200) -> dict:
    try:
        return control.logs(lines)
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/version")
def version_info() -> dict:
    payload: dict = {
        "updater_available": True,
        "web_version": app.version,
    }
    try:
        payload.update(control.version())
    except ControlError as exc:
        payload.update({"version": None, "raw": None, "error": str(exc)})
    return payload


@app.get("/api/update/check")
def update_check() -> dict:
    try:
        current = control.version().get("version") or ""
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    try:
        return check_updates(current)
    except UpdateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/update/status")
def update_status() -> dict:
    return updater.status()


@app.post("/api/update")
def update_run(payload: UpdatePayload) -> dict:
    if payload.confirm != "UPDATE":
        raise HTTPException(
            status_code=400,
            detail="Для обновления введите UPDATE",
        )
    try:
        result = updater.update(payload.tag, force=payload.force)
    except UpdateError as exc:
        message = str(exc)
        status_code = 409 if "уже выполняется" in message else 500
        raise HTTPException(status_code=status_code, detail=message) from exc
    if not payload.restart:
        # Без перезапуска нельзя проверить, что новая версия работает.
        result["restart_note"] = "сервис перезапущен принудительно"
    return result


@app.get("/api/config")
def config_read() -> dict:
    try:
        return config_store.read()
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.put("/api/config")
def config_write(payload: ConfigPayload) -> dict:
    try:
        return config_store.write(payload.content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _read_config_or_raise() -> dict:
    try:
        return config_store.read()
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/config/schema")
def config_schema() -> dict:
    data = _read_config_or_raise()
    model = ConfigModel(data["content"])
    params = []
    for entry in model.unique_entries():
        meta = param_meta(entry.name, entry)
        params.append(
            {
                "name": entry.name,
                "group": meta["group"],
                "label": meta["label"],
                "type": meta["type"],
                "options": meta.get("options"),
                "min": meta.get("min"),
                "max": meta.get("max"),
                "hint": meta.get("hint", ""),
                "doc": entry.comments,
                "value": entry.value,
                "active": entry.active,
                "multiline": entry.multiline,
                "can_disable": meta.get("can_disable", True),
                "required": meta.get("required", False),
            }
        )
    return {
        "groups": GROUPS,
        "params": params,
        "path": data["path"],
        "source": "https://github.com/bol-van/zapret2/blob/master/config.default",
    }


@app.put("/api/config/values")
def config_values(payload: ConfigValuesPayload) -> dict:
    if len(payload.updates) > 200:
        raise HTTPException(status_code=400, detail="Слишком много изменений")

    data = _read_config_or_raise()
    model = ConfigModel(data["content"])
    normalized: dict[str, dict] = {}

    for name, change in payload.updates.items():
        entry = model.by_name.get(name)
        if entry is None:
            raise HTTPException(
                status_code=400, detail=f"Неизвестный параметр: {name}"
            )
        meta = param_meta(name, entry)
        enabled = bool(change.get("enabled", entry.active))
        raw_value = change.get("value", entry.value)
        if raw_value is None:
            raise HTTPException(
                status_code=400, detail=f"{name}: значение не задано"
            )
        value = str(raw_value)
        try:
            validate_value(name, value, meta)
        except SchemaError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not enabled and not meta.get("can_disable", True):
            raise HTTPException(
                status_code=400,
                detail=f"Параметр {name} нельзя отключить",
            )
        normalized[name] = {"value": value, "enabled": enabled}

    new_text = model.apply(normalized)
    if new_text == data["content"]:
        return {
            "ok": True,
            "changed": False,
            "applied": [],
            **config_store.read(),
        }

    try:
        result = config_store.write(new_text)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "ok": True,
        "changed": True,
        "applied": sorted(normalized),
        **result,
    }


def _current_strategy_set() -> tuple[dict, ConfigModel, StrategySet]:
    data = _read_config_or_raise()
    model = ConfigModel(data["content"])
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        raise HTTPException(
            status_code=404, detail="Параметр NFQWS2_OPT не найден"
        )
    return data, model, parse_strategy_options(entry.value)


def _strategy_items(strategy_set: StrategySet) -> list[dict]:
    return [
        {
            "index": index,
            "name": strategy.name,
            "lines": strategy.lines,
            "summary": summarize(strategy),
        }
        for index, strategy in enumerate(strategy_set.strategies)
    ]


def _ports_from_model(model: ConfigModel) -> dict:
    def get(name: str) -> str:
        entry = model.by_name.get(name)
        return entry.value if entry else ""

    return {"tcp": get("NFQWS2_PORTS_TCP"), "udp": get("NFQWS2_PORTS_UDP")}


def _build_strategy_set(
    payload_global_lines: list[str] | None,
    items: list[StrategyItem],
    current: StrategySet,
) -> StrategySet:
    global_lines = (
        current.global_lines
        if payload_global_lines is None
        else list(payload_global_lines)
    )
    return StrategySet(
        global_lines=global_lines,
        strategies=[Strategy(item.name, list(item.lines)) for item in items],
    )


@app.get("/api/strategies")
def strategies_read() -> dict:
    data, model, strategy_set = _current_strategy_set()
    return {
        "path": data["path"],
        "global_lines": strategy_set.global_lines,
        "strategies": _strategy_items(strategy_set),
        "ports": _ports_from_model(model),
        "validation_available": dry_run.available,
    }


@app.post("/api/strategies/validate")
def strategies_validate(payload: StrategiesValidatePayload) -> dict:
    if not payload.strategies:
        raise HTTPException(
            status_code=400, detail="Нужна хотя бы одна стратегия"
        )
    _, _, current = _current_strategy_set()
    candidate = _build_strategy_set(
        payload.global_lines, payload.strategies, current
    )
    try:
        validate_global_lines(candidate.global_lines)
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        return dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
    except DryRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _apply_strategy_set(
    global_lines: list[str],
    strategies: list[Strategy],
    ports: dict[str, str] | None,
    merge_ports_enabled: bool,
    restart: bool,
    validate: bool,
    validate_lua: bool = False,
    active_preset: str | None = None,
) -> dict:
    if not strategies:
        raise HTTPException(
            status_code=400, detail="Нужна хотя бы одна стратегия"
        )

    data, model, _ = _current_strategy_set()
    candidate = StrategySet(
        global_lines=list(global_lines), strategies=list(strategies)
    )

    try:
        validate_global_lines(candidate.global_lines)
        option_text = serialize_strategy_set(candidate)
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    validation = {"ok": True, "skipped": True, "output": ""}
    if validate:
        try:
            validation = dry_run.validate(
                candidate.global_lines, strategy_text.splitlines()
            )
        except DryRunError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    validation_lua = {"ok": True, "skipped": True, "output": ""}
    if validate_lua:
        try:
            validation_lua = dry_run.validate_lua(candidate.global_lines)
        except DryRunError as exc:
            raise HTTPException(
                status_code=400, detail=f"Lua init: {exc}"
            ) from exc

    updates: dict[str, dict] = {
        "NFQWS2_OPT": {"value": option_text, "enabled": True}
    }
    ports_input = ports or {}
    for key, param in (
        ("tcp", "NFQWS2_PORTS_TCP"),
        ("udp", "NFQWS2_PORTS_UDP"),
    ):
        if key not in ports_input:
            continue
        entry = model.by_name.get(param)
        if entry is None:
            continue
        try:
            if merge_ports_enabled:
                value = merge_ports(
                    entry.value, str(ports_input.get(key) or "")
                )
            else:
                value = str(ports_input.get(key) or "")
        except StrategyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updates[param] = {"value": value, "enabled": True}

    new_config = model.apply(updates)
    changed = new_config != data["content"]
    if changed:
        try:
            result = config_store.write(new_config)
        except ConfigNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        result = data

    if active_preset is not None:
        set_active_preset(active_preset)
    elif changed:
        clear_active_preset()

    model_after = ConfigModel(result["content"])
    entry_after = model_after.by_name.get("NFQWS2_OPT")
    strategy_set_after = (
        parse_strategy_options(entry_after.value)
        if entry_after
        else StrategySet()
    )
    response: dict = {
        "ok": True,
        "changed": changed,
        "path": result["path"],
        "global_lines": strategy_set_after.global_lines,
        "strategies": _strategy_items(strategy_set_after),
        "ports": _ports_from_model(model_after),
        "validation": validation,
        "validation_lua": validation_lua,
    }
    if changed:
        response["size"] = result.get("size")
        response["mtime"] = result.get("mtime")
    if restart and changed:
        try:
            response["status"] = control.action("restart")
        except ControlError as exc:
            response["restart_error"] = str(exc)
    return response


@app.put("/api/strategies")
def strategies_write(payload: StrategiesPayload) -> dict:
    _, _, current = _current_strategy_set()
    global_lines = (
        current.global_lines
        if payload.global_lines is None
        else list(payload.global_lines)
    )
    return _apply_strategy_set(
        global_lines,
        [
            Strategy(item.name, list(item.lines))
            for item in payload.strategies
        ],
        payload.ports,
        payload.merge_ports,
        payload.restart,
        payload.validate_options,
        validate_lua=False,
        active_preset=None,
    )


@app.post("/api/presets/convert")
async def preset_convert(file: UploadFile = File(...)) -> dict:
    try:
        payload = await file.read()
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать файл: {exc}"
        ) from exc
    try:
        return convert_preset(payload, file.filename or "preset.txt")
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _preview_preset(name: str) -> dict:
    try:
        info = read_preset(name)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if info["missing"]:
        raise HTTPException(
            status_code=400,
            detail="Не хватает файлов: "
            + ", ".join(info["missing"][:20]),
        )

    try:
        converted = convert_preset(info["content"].encode("utf-8"), name)
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    candidate = StrategySet(
        global_lines=converted["global_lines"],
        strategies=[
            Strategy(item["name"], item["lines"])
            for item in converted["strategies"]
        ],
    )
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        dry = dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
        lua = dry_run.validate_lua(candidate.global_lines)
    except DryRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        **converted,
        "missing": info["missing"],
        "validation": dry,
        "validation_lua": lua,
    }


@app.get("/api/presets")
def presets_list() -> dict:
    return {
        "presets": list_presets(),
        "active": get_active_preset(),
        "data_root": str(DATA_ROOT),
    }


@app.get("/api/presets/{name}")
def preset_read(name: str) -> dict:
    try:
        return read_preset(name)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/presets/{name}")
def preset_save(name: str, payload: PresetContentPayload) -> dict:
    try:
        return save_preset(name, payload.content)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/presets/{name}")
def preset_delete(name: str) -> dict:
    try:
        delete_preset(name)
        return {"ok": True, "deleted": name}
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/presets/copy")
def preset_copy(payload: PresetCopyPayload) -> dict:
    try:
        return copy_preset(payload.name, payload.new_name)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_import_preset(name: str, content: str) -> None:
    """Проверяет импортированный пресет запуском nfqws2 --dry-run."""
    def short(message: str) -> str:
        message = str(message)
        return message[:400] + "…" if len(message) > 400 else message

    try:
        converted = convert_preset(content.encode("utf-8"), name)
    except PresetError as exc:
        raise PresetError(f"конвертация: {short(exc)}") from exc

    candidate = StrategySet(
        global_lines=converted["global_lines"],
        strategies=[
            Strategy(item["name"], item["lines"])
            for item in converted["strategies"]
        ],
    )
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise PresetError(f"стратегии: {short(exc)}") from exc

    try:
        result = dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
    except DryRunError as exc:
        raise PresetError(f"nfqws2 dry-run: {short(exc)}") from exc
    if not result.get("ok"):
        raise PresetError(
            "nfqws2 dry-run: "
            + short(result.get("output") or "ошибка")
        )


@app.post("/api/presets/import-folder")
async def preset_import_folder(request: Request) -> dict:
    try:
        form = await request.form(
            max_files=MAX_IMPORT_FILES,
            max_part_size=MAX_IMPORT_BYTES,
        )
    except Exception as exc:  # noqa: BLE001 - Starlette raises its own errors
        raise HTTPException(
            status_code=400,
            detail=f"Не удалось разобрать загрузку: {exc}",
        ) from exc

    paths_raw = form.get("paths", "[]")
    try:
        path_list = json.loads(paths_raw if isinstance(paths_raw, str) else "[]")
        if not isinstance(path_list, list):
            path_list = []
    except ValueError:
        path_list = []

    overwrite_raw = form.get("overwrite", "false")
    overwrite = str(overwrite_raw).lower() in ("1", "true", "yes", "on")

    tree: dict[str, bytes] = {}
    for index, upload in enumerate(form.getlist("files")):
        relative = (
            path_list[index]
            if index < len(path_list)
            else (getattr(upload, "filename", "") or "")
        )
        if not relative or not hasattr(upload, "read"):
            continue
        try:
            tree[str(relative)] = await upload.read()
        except OSError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Не удалось прочитать {relative}: {exc}",
            ) from exc

    try:
        return await run_in_threadpool(
            import_tree, tree, overwrite, validator=_validate_import_preset
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/presets/preview")
def preset_preview(payload: PresetNamePayload) -> dict:
    return _preview_preset(payload.name)


@app.post("/api/presets/apply")
def preset_apply(payload: PresetApplyPayload) -> dict:
    preview = _preview_preset(payload.name)
    strategies = [
        Strategy(item["name"], item["lines"])
        for item in preview["strategies"]
    ]
    result = _apply_strategy_set(
        preview["global_lines"],
        strategies,
        preview["ports"],
        True,
        payload.restart,
        True,
        validate_lua=True,
        active_preset=payload.name,
    )
    return {
        "preset": payload.name,
        "filename": preview.get("filename"),
        "report": preview.get("report"),
        **result,
    }


@app.get("/api/lists")
def lists_index() -> dict:
    return {"lists": list_files(), "data_root": str(DATA_ROOT)}


@app.get("/api/lists/{name}")
def list_read(name: str) -> dict:
    try:
        return read_list(name)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/lists/{name}")
def list_save(name: str, payload: ListContentPayload) -> dict:
    try:
        return save_list(name, payload.content, force=payload.force)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/lists/validate")
def list_validate(payload: ListValidatePayload) -> dict:
    return validate_content(payload.content)


@app.post("/api/lists")
def list_create(payload: ListCreatePayload) -> dict:
    try:
        return create_list(payload.name, payload.content)
    except ListValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/lists/copy")
def list_copy(payload: ListCopyPayload) -> dict:
    try:
        return copy_list(payload.name, payload.new_name)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/lists/{name}")
def list_delete(name: str) -> dict:
    try:
        delete_list(name)
        return {"ok": True, "deleted": name}
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_config_content(content: str) -> dict:
    model = ConfigModel(content)
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        return {}
    strategy_set = parse_strategy_options(entry.value)
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=strategy_set.strategies)
        )
        dry = dry_run.validate(
            strategy_set.global_lines, strategy_text.splitlines()
        )
        lua = dry_run.validate_lua(strategy_set.global_lines)
    except (StrategyError, DryRunError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"dry_run": dry, "lua": lua}


@app.get("/api/backups")
def backups_index() -> dict:
    return list_backups()


@app.post("/api/backups/config")
def backups_config_create() -> dict:
    try:
        return {"ok": True, **create_config_backup()}
    except BackupError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/backups/config/restore")
def backups_config_restore(payload: BackupConfigRestorePayload) -> dict:
    try:
        content = read_config_backup(payload.name)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _restore_config_content(content, payload.restart, payload.name)


@app.post("/api/backups/config-archive/restore")
def backups_config_archive_restore(
    payload: BackupConfigRestorePayload,
) -> dict:
    try:
        content = read_config_archive(payload.name)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _restore_config_content(content, payload.restart, payload.name)


def _restore_config_content(
    content: str, restart: bool, name: str
) -> dict:
    validation = _validate_config_content(content)
    try:
        result = config_store.write(content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    response: dict = {
        "ok": True,
        "restored": name,
        "validation": validation,
        **result,
    }
    if restart:
        try:
            response["status"] = control.action("restart")
        except ControlError as exc:
            response["restart_error"] = str(exc)
    return response


@app.post("/api/backups/preset/restore")
def backups_preset_restore(payload: BackupPresetRestorePayload) -> dict:
    try:
        return {"ok": True, **restore_preset(payload.filename)}
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/backups/list/restore")
def backups_list_restore(payload: BackupListRestorePayload) -> dict:
    try:
        return {
            "ok": True,
            **restore_list(payload.kind, payload.filename),
        }
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/backups/data")
def backups_data_create() -> dict:
    try:
        return {"ok": True, **create_data_archive()}
    except BackupError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/backups/data/restore")
def backups_data_restore(payload: BackupDataRestorePayload) -> dict:
    if payload.confirm != "RESTORE":
        raise HTTPException(
            status_code=400,
            detail="Для восстановления данных введите RESTORE",
        )
    try:
        safety = create_data_archive()
    except BackupError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    extracted = None
    status = None
    try:
        control.action("stop")
        extracted = extract_data_archive(payload.filename)
        replace_data_root(extracted)
        status = control.action("start")
        if status.get("state") != "active":
            raise ControlError("сервис не запустился после восстановления данных")
    except (BackupError, ControlError, OSError) as exc:
        rollback_error = None
        try:
            if extracted:
                shutil.rmtree(extracted, ignore_errors=True)
            safety_extract = extract_data_archive(safety["data"])
            replace_data_root(safety_extract)
            shutil.rmtree(safety_extract, ignore_errors=True)
            control.action("start")
        except Exception as rollback_exc:  # noqa: BLE001
            rollback_error = str(rollback_exc)
        detail = f"Восстановление не удалось: {exc}"
        if rollback_error:
            detail += f"; откат тоже не удался: {rollback_error}"
        raise HTTPException(status_code=500, detail=detail) from exc
    finally:
        if extracted:
            shutil.rmtree(extracted, ignore_errors=True)

    return {
        "ok": True,
        "restored": payload.filename,
        "safety": safety,
        "status": status,
    }
