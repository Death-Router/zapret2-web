"""HTTP Basic Auth: загрузка, проверка и смена пароля."""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.fsutil import atomic_write_bytes

MIN_PASSWORD_LEN = 5
MAX_PASSWORD_LEN = 12


class AuthConfigError(RuntimeError):
    """Авторизация настроена неверно; приложение не должно стартовать."""


class PasswordValidationError(ValueError):
    """Новый пароль не прошёл валидацию."""


@dataclass(frozen=True)
class AuthSettings:
    user: str
    password: str

    @property
    def enabled(self) -> bool:
        return bool(self.password)


def auth_state_path(data_root: Path) -> Path:
    return data_root / "managed" / "auth.json"


def read_persisted_password(
    data_root: Path, user: str | None = None
) -> str | None:
    path = auth_state_path(data_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AuthConfigError(f"Не удалось прочитать {path}: {exc}") from exc
    if not isinstance(data, dict):
        return None
    stored_user = data.get("user")
    if user is not None and isinstance(stored_user, str) and stored_user.strip():
        if stored_user.strip() != user:
            # Пароль принадлежит другому логину — не применяем его.
            return None
    password = data.get("password")
    if isinstance(password, str) and password:
        return password
    return None


def validate_new_password(password: str) -> str:
    if (
        not isinstance(password, str)
        or "\x00" in password
        or "\r" in password
        or "\n" in password
    ):
        raise PasswordValidationError(
            "Пароль содержит недопустимые управляющие символы"
        )
    if not (MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN):
        raise PasswordValidationError(
            f"Пароль должен быть от {MIN_PASSWORD_LEN} до {MAX_PASSWORD_LEN} символов"
        )
    return password


def save_persisted_password(
    data_root: Path,
    user: str,
    password: str,
    host_env_path: Path | None = None,
) -> None:
    validate_new_password(password)
    path = auth_state_path(data_root)
    payload = {
        "user": user,
        "password": password,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write_bytes(path, raw, mode=0o600)
    if host_env_path is not None:
        _sync_host_env(host_env_path, password)


def _sync_host_env(env_path: Path, password: str) -> None:
    """Синхронизировать пароль с .env и secrets/web_password (если он используется)."""
    if "'" in password or not env_path.is_file():
        return
    secret_path = env_path.parent / "secrets" / "web_password"
    use_secret = secret_path.is_file() or secret_path.parent.is_dir()
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
        updated: list[str] = []
        found = False
        value = "''" if use_secret else f"'{password}'"
        for line in lines:
            if line.startswith("WEB_PASSWORD="):
                updated.append(f"WEB_PASSWORD={value}")
                found = True
            else:
                updated.append(line)
        if found:
            atomic_write_bytes(
                env_path, ("\n".join(updated) + "\n").encode("utf-8"), mode=0o600
            )
        if use_secret:
            atomic_write_bytes(secret_path, password.encode("utf-8"), mode=0o600)
    except OSError:
        pass


def load_auth_settings(
    env: Mapping[str, str],
    default_data_root: Path | None = None,
) -> AuthSettings:
    user = (env.get("WEB_USER") or "admin").strip() or "admin"
    if (env.get("WEB_AUTH_DISABLED") or "").strip() == "1":
        return AuthSettings(user=user, password="")
    data_root_raw = (env.get("ZAPRET_DATA_ROOT") or "").strip()
    data_root = (
        Path(data_root_raw) if data_root_raw else default_data_root
    )
    if data_root is not None:
        persisted = read_persisted_password(data_root, user)
        if persisted:
            return AuthSettings(user=user, password=persisted)
    password = _read_password(env)
    if password:
        return AuthSettings(user=user, password=password)
    raise AuthConfigError(
        "Пароль не задан: укажите WEB_PASSWORD или WEB_PASSWORD_FILE. "
        "Отключить авторизацию можно только явно: WEB_AUTH_DISABLED=1."
    )


def _read_password(env: Mapping[str, str]) -> str:
    path = (env.get("WEB_PASSWORD_FILE") or "").strip()
    if not path:
        return (env.get("WEB_PASSWORD") or "").strip()
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise AuthConfigError(f"Не удалось прочитать WEB_PASSWORD_FILE: {exc}") from exc


def is_authorized(header: str | None, settings: AuthSettings) -> bool:
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    user, _, password = decoded.partition(":")
    user_ok = secrets.compare_digest(user.encode(), settings.user.encode())
    password_ok = secrets.compare_digest(password.encode(), settings.password.encode())
    return user_ok and password_ok
