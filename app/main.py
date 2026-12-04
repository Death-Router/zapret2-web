"""FastAPI-приложение для управления сервисом zapret2."""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from app.auth import (
    AuthConfigError,
    AuthSettings,
    PasswordValidationError,
    is_authorized,
    load_auth_settings,
    save_persisted_password,
)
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
from app.config_model import ConfigModel
from app.config_schema import GROUPS, SchemaError, param_meta, validate_value
from app.config_store import ConfigError, ConfigNotFound, ConfigStore
from app.control import ALLOWED_ACTIONS, ControlError, ServiceControl, Settings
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
    MAX_PRESET_BYTES,
    MAX_ZIP_BYTES,
    PresetError,
    PresetNotFound,
    check_remote_presets,
    convert_preset,
    copy_preset,
    delete_preset,
    import_zip,
    list_presets,
    list_remote_sources,
    list_sets,
    normalize_set,
    read_preset,
    save_preset,
    sync_remote_presets,
)
from app.presets import (
    clear_active as clear_active_preset,
)
from app.presets import (
    get_active as get_active_preset,
)
from app.presets import (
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
    validate_port_spec,
)
from app.update import UpdateError, Updater, check_updates
from app.validator import DryRunError, DryRunValidator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("zapret2.web")

_READ_CHUNK = 1024 * 1024
_MAX_JSON_BODY_BYTES = 10 * 1024 * 1024
_AUTH_FAIL_WINDOW = 60.0
_AUTH_MAX_FAILS = 15
_AUTH_MAX_TRACKED_IPS = 1024
_MUTATING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "static" / "index.html"
HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))

_auth_lock = threading.Lock()
_auth_failures: dict[str, list[float]] = {}

try:
    AUTH = load_auth_settings(os.environ, default_data_root=DATA_ROOT)
except AuthConfigError as exc:
    raise SystemExit(f"zapret2-web: {exc}") from None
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
    confirm: str = ""


class PresetNamePayload(BaseModel):
    name: str
    set: str = "local"


class PresetCopyPayload(BaseModel):
    name: str
    new_name: str
    set: str = "local"


class PresetContentPayload(BaseModel):
    content: str


class PresetApplyPayload(BaseModel):
    name: str
    set: str = "local"
    restart: bool = False


class PresetSyncPayload(BaseModel):
    source: str
    overwrite: bool = False


class PresetCheckPayload(BaseModel):
    source: str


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


class PasswordChangePayload(BaseModel):
    current_password: str
    new_password: str


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Сервис: %s, режим управления: %s", settings.service, control.mode
    )
    logger.info("Конфиг: %s", config_store.display_path)
    logger.info("Обновление zapret2: %s", updater.install_dir)
    if not AUTH.enabled:
        logger.warning("WEB_AUTH_DISABLED=1 — авторизация отключена")
    await run_in_threadpool(list_presets)
    yield
    await run_in_threadpool(updater.wait_for_shutdown)


app = FastAPI(title="zapret2 web control", version="0.9.2", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount(
    "/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static"
)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _is_auth_rate_limited(client: str, now: float) -> bool:
    with _auth_lock:
        recent = [
            ts for ts in _auth_failures.get(client, ()) if now - ts < _AUTH_FAIL_WINDOW
        ]
        if recent:
            _auth_failures[client] = recent
        else:
            _auth_failures.pop(client, None)
        return len(recent) >= _AUTH_MAX_FAILS


def _record_auth_failure(client: str, now: float) -> None:
    with _auth_lock:
        if (
            client not in _auth_failures
            and len(_auth_failures) >= _AUTH_MAX_TRACKED_IPS
        ):
            _auth_failures.clear()
        recent = [
            ts for ts in _auth_failures.get(client, ()) if now - ts < _AUTH_FAIL_WINDOW
        ]
        recent.append(now)
        _auth_failures[client] = recent


def _clear_auth_failures(client: str) -> None:
    with _auth_lock:
        _auth_failures.pop(client, None)


@app.middleware("http")
async def request_guard(request: Request, call_next):
    if request.method in _MUTATING_METHODS:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site == "cross-site":
            return Response("Forbidden (cross-site request)", status_code=403)
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            host = (request.headers.get("host") or "").strip().lower()
            parsed_origin = urlparse(origin)
            origin_host = parsed_origin.netloc.lower()
            if origin.lower() == "null" or not origin_host or (host and origin_host != host):
                return Response("Forbidden (invalid origin)", status_code=403)

    content_type = (request.headers.get("content-type") or "").lower()
    if not content_type.startswith("multipart/form-data"):
        raw_len = request.headers.get("content-length")
        if raw_len is not None:
            try:
                content_length = int(raw_len)
            except ValueError:
                return Response("Bad Content-Length", status_code=400)
            if content_length > _MAX_JSON_BODY_BYTES:
                return Response("Payload Too Large", status_code=413)

    return await call_next(request)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # /api/health открыт для HEALTHCHECK контейнера.
    with _auth_lock:
        current_auth = AUTH
    if current_auth.enabled and request.url.path != "/api/health":
        client = _client_key(request)
        now = time.monotonic()
        header = request.headers.get("authorization")
        if header and _is_auth_rate_limited(client, now):
            return Response(
                "Too Many Requests",
                status_code=429,
                headers={"Retry-After": str(int(_AUTH_FAIL_WINDOW))},
            )
        if not is_authorized(header, current_auth):
            if header:
                _record_auth_failure(client, now)
            return Response(
                "Unauthorized",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="zapret2", charset="UTF-8"'
                },
            )
        _clear_auth_failures(client)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    )
    return response


@app.get("/", include_in_schema=False)
def index() -> Response:
    try:
        html = INDEX_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    html = html.replace("{{APP_VERSION}}", app.version)
    return Response(
        html,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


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
        "user": AUTH.user,
        "auth_enabled": AUTH.enabled,
    }
    try:
        payload.update(control.version())
    except ControlError as exc:
        payload.update({"version": None, "raw": None, "error": str(exc)})
    return payload


@app.post("/api/auth/password")
def auth_change_password(payload: PasswordChangePayload) -> dict:
    global AUTH
    with _auth_lock:
        if not AUTH.enabled:
            raise HTTPException(status_code=400, detail="Авторизация отключена")
        if not secrets.compare_digest(
            payload.current_password.encode("utf-8"),
            AUTH.password.encode("utf-8"),
        ):
            raise HTTPException(status_code=400, detail="Неверный текущий пароль")
        try:
            save_persisted_password(
                DATA_ROOT,
                AUTH.user,
                payload.new_password,
                host_env_path=HOST_ROOT / "opt" / "zapret2-web" / ".env",
            )
        except PasswordValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Не удалось сохранить пароль: {exc}"
            ) from exc
        AUTH = AuthSettings(user=AUTH.user, password=payload.new_password)
        user = AUTH.user
    logger.info("Пароль пользователя %s изменён через веб-интерфейс", user)
    return {"ok": True, "user": user}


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


@app.post("/api/update", status_code=202)
def update_run(payload: UpdatePayload) -> dict:
    if payload.confirm != "UPDATE":
        raise HTTPException(
            status_code=400,
            detail="Для обновления введите UPDATE",
        )
    try:
        updater.start(payload.tag, force=payload.force)
    except UpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"started": True, "tag": payload.tag, "force": payload.force}


@app.get("/api/config")
def config_read() -> dict:
    try:
        return config_store.read()
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _ensure_not_updating() -> None:
    if updater.status().get("running"):
        raise HTTPException(
            status_code=409,
            detail="Идёт обновление zapret2; изменение конфига временно заблокировано",
        )


@app.put("/api/config")
def config_write(payload: ConfigPayload) -> dict:
    _ensure_not_updating()
    try:
        result = config_store.write(payload.content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_active_preset()
    return result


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
    _ensure_not_updating()

    with config_store._lock:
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
                **data,
            }

        try:
            result = config_store.write(new_text)
        except ConfigNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if "NFQWS2_OPT" in normalized:
        clear_active_preset()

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
    global_lines: list[str] | None,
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
    _ensure_not_updating()

    data, model, current_set = _current_strategy_set()
    resolved_globals = (
        current_set.global_lines
        if global_lines is None
        else list(global_lines)
    )
    candidate = StrategySet(
        global_lines=resolved_globals, strategies=list(strategies)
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
                value = validate_port_spec(str(ports_input.get(key) or ""))
        except StrategyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updates[param] = {"value": value, "enabled": True}

    with config_store._lock:
        _ensure_not_updating()
        latest = _read_config_or_raise()
        if latest["content"] != data["content"]:
            raise HTTPException(
                status_code=409,
                detail="Конфиг изменился во время проверки; повторите сохранение",
            )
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
            result = latest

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
    return _apply_strategy_set(
        None if payload.global_lines is None else list(payload.global_lines),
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


async def read_upload(upload: UploadFile, limit: int) -> bytes:
    """Читать загрузку частями и прервать, как только она превысит limit."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_READ_CHUNK):
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"Файл слишком большой (лимит {limit} байт)",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@app.post("/api/presets/convert")
async def preset_convert(file: UploadFile = File(...)) -> dict:
    try:
        payload = await read_upload(file, MAX_PRESET_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать файл: {exc}"
        ) from exc
    try:
        return await run_in_threadpool(
            convert_preset, payload, file.filename or "preset.txt"
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _preview_preset(name: str, set_id: str = "local") -> dict:
    try:
        info = read_preset(name, set_id)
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
def presets_list(set_id: str = Query("", alias="set")) -> dict:
    return {
        "presets": list_presets(normalize_set(set_id) if set_id else None),
        "sets": list_sets(),
        "active": get_active_preset(),
        "data_root": str(DATA_ROOT),
        "sources": list_remote_sources(),
    }


@app.get("/api/presets/sources")
def presets_sources() -> dict:
    return {"sources": list_remote_sources()}


@app.post("/api/presets/check")
async def preset_check(payload: PresetCheckPayload) -> dict:
    try:
        return await run_in_threadpool(check_remote_presets, payload.source)
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _stream_preset_task(worker) -> StreamingResponse:
    """Запустить задачу в фоне и отдавать её подзадачи потоком NDJSON."""

    def events():
        channel: queue.Queue[dict | None] = queue.Queue()
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                outcome["result"] = worker(channel.put)
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = str(exc) or exc.__class__.__name__
            finally:
                channel.put(None)

        worker_thread = threading.Thread(
            target=run, name="preset-task", daemon=True
        )
        worker_thread.start()
        while True:
            event = channel.get()
            if event is None:
                break
            yield json.dumps({"type": "progress", **event}, ensure_ascii=False) + "\n"
        worker_thread.join(timeout=5)
        if "error" in outcome:
            yield (
                json.dumps(
                    {"type": "error", "message": outcome["error"]},
                    ensure_ascii=False,
                )
                + "\n"
            )
        else:
            yield (
                json.dumps(
                    {"type": "result", "data": outcome.get("result")},
                    ensure_ascii=False,
                )
                + "\n"
            )

    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.post("/api/presets/check/stream")
def preset_check_stream(payload: PresetCheckPayload) -> StreamingResponse:
    """Проверка источника с потоковой отдачей подзадач (NDJSON)."""
    return _stream_preset_task(
        lambda emit: check_remote_presets(payload.source, progress=emit)
    )


@app.post("/api/presets/import/stream")
async def preset_import_stream(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
    set_id: str = Form("local", alias="set"),
) -> StreamingResponse:
    """Импорт ZIP с потоковой отдачей подзадач (NDJSON)."""
    try:
        data = await read_upload(file, MAX_ZIP_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать ZIP: {exc}"
        ) from exc
    return _stream_preset_task(
        lambda emit: import_zip(
            data,
            overwrite,
            _validate_import_preset,
            progress=emit,
            set_id=set_id,
        )
    )


@app.post("/api/presets/sync/stream")
def preset_sync_stream(payload: PresetSyncPayload) -> StreamingResponse:
    """Импорт источника с потоковой отдачей подзадач (NDJSON)."""
    return _stream_preset_task(
        lambda emit: sync_remote_presets(
            payload.source,
            payload.overwrite,
            _validate_import_preset,
            progress=emit,
        )
    )


@app.post("/api/presets/sync")
async def preset_sync(payload: PresetSyncPayload) -> dict:
    try:
        return await run_in_threadpool(
            sync_remote_presets,
            payload.source,
            payload.overwrite,
            validator=_validate_import_preset,
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/presets/{name}")
def preset_read(name: str, set_id: str = Query("local", alias="set")) -> dict:
    try:
        return read_preset(name, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/presets/{name}")
def preset_save(
    name: str,
    payload: PresetContentPayload,
    set_id: str = Query("local", alias="set"),
) -> dict:
    try:
        return save_preset(name, payload.content, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/presets/{name}")
def preset_delete(
    name: str, set_id: str = Query("local", alias="set")
) -> dict:
    try:
        delete_preset(name, set_id)
        return {"ok": True, "deleted": name, "set": set_id}
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/presets/copy")
def preset_copy(payload: PresetCopyPayload) -> dict:
    try:
        return copy_preset(payload.name, payload.new_name, payload.set)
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


@app.post("/api/presets/import")
async def preset_import(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
    set_id: str = Form("local", alias="set"),
) -> dict:
    try:
        data = await read_upload(file, MAX_ZIP_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать ZIP: {exc}"
        ) from exc
    try:
        return await run_in_threadpool(
            import_zip,
            data,
            overwrite,
            validator=_validate_import_preset,
            set_id=set_id,
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/presets/preview")
def preset_preview(payload: PresetNamePayload) -> dict:
    return _preview_preset(payload.name, payload.set)


@app.post("/api/presets/apply")
def preset_apply(payload: PresetApplyPayload) -> dict:
    preview = _preview_preset(payload.name, payload.set)
    preset_id = f"{normalize_set(payload.set)}/{payload.name}"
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
        active_preset=preset_id,
    )
    return {
        "preset": preset_id,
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
        return {"ok": True, **create_config_backup(config_store)}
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
    _ensure_not_updating()
    validation = _validate_config_content(content)
    try:
        result = config_store.write(content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_active_preset()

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
    _ensure_not_updating()
    try:
        extracted = extract_data_archive(payload.filename)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        safety = create_data_archive()
    except BackupError as exc:
        shutil.rmtree(extracted, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    status = None
    try:
        control.action("stop")
        replace_data_root(extracted)
        status = control.action("start")
        if status.get("state") != "active":
            raise ControlError("сервис не запустился после восстановления данных")
    except (BackupError, ControlError, OSError) as exc:
        rollback_error = None
        safety_extract: Path | None = None
        try:
            safety_extract = extract_data_archive(safety["data"])
            replace_data_root(safety_extract)
            control.action("start")
        except Exception as rollback_exc:  # noqa: BLE001
            rollback_error = str(rollback_exc)
        finally:
            if safety_extract is not None:
                shutil.rmtree(safety_extract, ignore_errors=True)
        detail = f"Восстановление не удалось: {exc}"
        if rollback_error:
            detail += f"; откат тоже не удался: {rollback_error}"
        raise HTTPException(status_code=500, detail=detail) from exc
    finally:
        shutil.rmtree(extracted, ignore_errors=True)

    return {
        "ok": True,
        "restored": payload.filename,
        "safety": safety,
        "status": status,
    }
