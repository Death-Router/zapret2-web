"""FastAPI-приложение для управления сервисом zapret2."""

from __future__ import annotations

import base64
import logging
import os
import secrets
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.config_model import ConfigModel
from app.config_schema import GROUPS, SchemaError, param_meta, validate_value
from app.config_store import ConfigError, ConfigNotFound, ConfigStore
from app.control import ALLOWED_ACTIONS, ControlError, ServiceControl, Settings
from app.presets import PresetError, convert_preset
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
from app.update import UpdateError, check_updates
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
UPDATE_CMD = os.getenv("ZAPRET_UPDATE_CMD", "").strip()
UPDATE_TIMEOUT = float(os.getenv("ZAPRET_UPDATE_TIMEOUT", "600"))

settings = Settings.from_env()
control = ServiceControl(settings)
config_store = ConfigStore(CONFIG_PATH)
dry_run = DryRunValidator(control)


class ConfigPayload(BaseModel):
    content: str


class ConfigValuesPayload(BaseModel):
    updates: dict[str, dict]


class StrategyItem(BaseModel):
    name: str = ""
    lines: list[str]


class StrategiesPayload(BaseModel):
    global_lines: list[str] | None = None
    strategies: list[StrategyItem]
    ports: dict[str, str] | None = None
    merge_ports: bool = True
    restart: bool = False
    validate: bool = True


class StrategiesValidatePayload(BaseModel):
    global_lines: list[str] | None = None
    strategies: list[StrategyItem]


class UpdatePayload(BaseModel):
    restart: bool = True


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Сервис: %s, режим управления: %s", settings.service, control.mode
    )
    logger.info("Конфиг: %s", config_store.display_path)
    if not WEB_PASSWORD:
        logger.warning("WEB_PASSWORD не задан — авторизация отключена")
    if not UPDATE_CMD:
        logger.info("ZAPRET_UPDATE_CMD не задан — кнопка обновления отключена")
    yield


app = FastAPI(title="zapret2 web control", version="0.4.0", lifespan=lifespan)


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
    payload: dict = {"update_command_configured": bool(UPDATE_CMD)}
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


@app.post("/api/update")
def update_run(payload: UpdatePayload) -> dict:
    if control.mode == "mock":
        raise HTTPException(
            status_code=501, detail="Обновление недоступно в mock-режиме"
        )
    if not UPDATE_CMD:
        raise HTTPException(
            status_code=501,
            detail="ZAPRET_UPDATE_CMD не настроен на сервере",
        )

    try:
        backup = config_store.backup()
    except ConfigNotFound:
        backup = None
    except ConfigError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Не удалось создать резервную копию: {exc}",
        ) from exc

    if control.mode == "nsenter":
        cmd = [
            "nsenter",
            f"--target={settings.nsenter_target}",
            "--mount",
            "--uts",
            "--ipc",
            "--net",
            "--pid",
            "--",
            "sh",
            "-c",
            UPDATE_CMD,
        ]
    else:
        cmd = ["sh", "-c", UPDATE_CMD]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=UPDATE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Обновление не завершилось за {UPDATE_TIMEOUT:g} с",
        ) from exc

    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail=output[-4000:]
            or f"Команда завершилась с кодом {proc.returncode}",
        )

    result: dict = {
        "ok": True,
        "returncode": proc.returncode,
        "output": output[-4000:],
        "backup": backup,
    }
    if payload.restart:
        try:
            result["status"] = control.action("restart")
        except ControlError as exc:
            result["restart_error"] = str(exc)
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


@app.put("/api/strategies")
def strategies_write(payload: StrategiesPayload) -> dict:
    if not payload.strategies:
        raise HTTPException(
            status_code=400, detail="Нужна хотя бы одна стратегия"
        )

    data, model, current = _current_strategy_set()
    candidate = _build_strategy_set(
        payload.global_lines, payload.strategies, current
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
    if payload.validate:
        try:
            validation = dry_run.validate(
                candidate.global_lines, strategy_text.splitlines()
            )
        except DryRunError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    updates: dict[str, dict] = {
        "NFQWS2_OPT": {"value": option_text, "enabled": True}
    }
    ports_input = payload.ports or {}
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
            if payload.merge_ports:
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
    }
    if changed:
        response["size"] = result.get("size")
        response["mtime"] = result.get("mtime")
    if payload.restart and changed:
        try:
            response["status"] = control.action("restart")
        except ControlError as exc:
            response["restart_error"] = str(exc)
    return response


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
