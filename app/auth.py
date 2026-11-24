"""HTTP Basic Auth: загрузка пароля и проверка заголовка Authorization."""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class AuthConfigError(RuntimeError):
    """Авторизация настроена неверно; приложение не должно стартовать."""


@dataclass(frozen=True)
class AuthSettings:
    user: str
    password: str

    @property
    def enabled(self) -> bool:
        return bool(self.password)


def load_auth_settings(env: Mapping[str, str]) -> AuthSettings:
    user = (env.get("WEB_USER") or "admin").strip() or "admin"
    password = _read_password(env)
    if password:
        return AuthSettings(user=user, password=password)
    if (env.get("WEB_AUTH_DISABLED") or "").strip() == "1":
        return AuthSettings(user=user, password="")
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
