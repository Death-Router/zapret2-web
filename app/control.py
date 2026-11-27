"""Управление systemd-сервисом zapret2 из контейнера на хосте."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

ALLOWED_ACTIONS = ("start", "stop", "restart")

# Имя юнита не должно начинаться с '-' или давать подсунуть лишние аргументы systemctl.
_SERVICE_RE = re.compile(r"^[A-Za-z0-9@_.:][A-Za-z0-9@_.:\-]*$")
_PID_RE = re.compile(r"^[1-9][0-9]*$")


class ControlError(RuntimeError):
    """Не удалось выполнить операцию управления сервисом."""


@dataclass(frozen=True)
class Settings:
    service: str
    mode: str
    nsenter_target: str
    timeout: float
    bin_path: str

    @classmethod
    def from_env(cls) -> "Settings":
        service = (os.getenv("ZAPRET_SERVICE") or "zapret2").strip()
        if not _SERVICE_RE.match(service):
            raise ValueError(f"Некорректное имя сервиса: {service!r}")

        mode = (os.getenv("CONTROL_MODE") or "auto").strip().lower()
        if mode not in ("auto", "nsenter", "systemctl", "mock"):
            raise ValueError(f"Неизвестный CONTROL_MODE: {mode!r}")

        nsenter_target = (os.getenv("NSENTER_TARGET") or "1").strip()
        if not _PID_RE.match(nsenter_target):
            raise ValueError(f"Некорректный NSENTER_TARGET: {nsenter_target!r}")

        timeout_raw = (os.getenv("CONTROL_TIMEOUT") or "20").strip()
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise ValueError(
                f"Некорректный CONTROL_TIMEOUT: {timeout_raw!r}"
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(f"CONTROL_TIMEOUT должен быть > 0: {timeout_raw!r}")

        return cls(
            service=service,
            mode=mode,
            nsenter_target=nsenter_target,
            timeout=timeout,
            bin_path=(
                os.getenv("ZAPRET_BIN") or "/opt/zapret2/nfq2/nfqws2"
            ).strip(),
        )

    def resolve_mode(self) -> str:
        """Определяет, как дотянуться до systemd хоста."""
        if self.mode != "auto":
            return self.mode
        if shutil.which("nsenter") and _host_systemd_visible():
            return "nsenter"
        if shutil.which("systemctl"):
            return "systemctl"
        raise ValueError(
            "CONTROL_MODE=auto не может управлять systemd: нет nsenter "
            "(нужен pid: host и systemd как PID 1) и нет systemctl. "
            "Для разработки задайте CONTROL_MODE=mock явно."
        )


def _host_systemd_visible() -> bool:
    """PID 1 должен быть systemd хоста (работает при pid: host)."""
    try:
        with open("/proc/1/comm", "r", encoding="utf-8") as handle:
            return handle.read().strip() == "systemd"
    except OSError:
        return False


class ServiceControl:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.mode = settings.resolve_mode()
        self._mock_lock = threading.Lock()
        self._mock_state = {
            "state": "inactive",
            "sub_state": "dead",
            "unit_file_state": "enabled",
            "active_since": None,
        }

    # --- низкий уровень ---------------------------------------------------

    def _host_prefix(self, tool: str) -> list[str]:
        if self.mode == "nsenter":
            return [
                "nsenter",
                f"--target={self.settings.nsenter_target}",
                "--mount",
                "--uts",
                "--ipc",
                "--net",
                "--pid",
                "--",
                tool,
            ]
        if self.mode == "systemctl":
            return [tool]
        raise ControlError("mock-режим не выполняет команды")

    def _run(
        self,
        args: list[str],
        tool: str = "systemctl",
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = self._host_prefix(tool) + args
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.settings.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ControlError(f"Не найден исполняемый файл: {cmd[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ControlError(
                f"Команда не завершилась за {timeout or self.settings.timeout:g} с"
            ) from exc
        except OSError as exc:
            raise ControlError(f"Не удалось выполнить {cmd[0]}: {exc}") from exc

    def run_host(
        self,
        tool: str,
        args: list[str],
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Запустить произвольный бинарник на хосте (через nsenter)."""
        return self._run(args, tool=tool, timeout=timeout)

    # --- публичное API ----------------------------------------------------

    def status(self) -> dict:
        if self.mode == "mock":
            with self._mock_lock:
                snapshot = dict(self._mock_state)
            return self._payload(snapshot)

        proc = self._run(
            [
                "show",
                "-p",
                "ActiveState",
                "-p",
                "SubState",
                "-p",
                "UnitFileState",
                "-p",
                "ActiveEnterTimestamp",
                "--",
                self.settings.service,
            ]
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "systemctl show завершился с ошибкой"
            )
            return self._payload(
                {
                    "state": "unknown",
                    "sub_state": None,
                    "unit_file_state": None,
                    "active_since": None,
                },
                error=message,
            )

        props: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key.strip()] = value.strip()

        return self._payload(
            {
                "state": props.get("ActiveState") or "unknown",
                "sub_state": props.get("SubState") or None,
                "unit_file_state": props.get("UnitFileState") or None,
                "active_since": (
                    props.get("ActiveEnterTimestamp") or None
                    if (props.get("ActiveState") or "") == "active"
                    else None
                ),
            }
        )

    def logs(self, lines: int = 200) -> dict:
        count = max(1, min(int(lines), 2000))
        if self.mode == "mock":
            return {
                "service": self.settings.service,
                "lines": ["mock-режим: journalctl недоступен"],
                "checked_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
            }
        proc = self._run(
            [
                "-u",
                self.settings.service,
                "-n",
                str(count),
                "--no-pager",
                "--output=short-iso",
                "-q",
            ],
            tool="journalctl",
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "journalctl завершился с ошибкой"
            )
            raise ControlError(message)
        return {
            "service": self.settings.service,
            "lines": proc.stdout.rstrip("\n").splitlines(),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def version(self) -> dict:
        if self.mode == "mock":
            return {"version": "v0.0.0-mock", "raw": "mock"}
        proc = self._run(["--version"], tool=self.settings.bin_path)
        raw = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 or not raw:
            raise ControlError(raw or "не удалось получить версию zapret2")
        line = raw.splitlines()[0].strip()
        match = re.search(r"v\d+(?:\.\d+)*", line)
        return {"version": match.group(0) if match else line, "raw": line}

    def action(self, action: str) -> dict:
        if action not in ALLOWED_ACTIONS:
            raise ControlError(f"Недопустимое действие: {action!r}")

        if self.mode == "mock":
            self._mock_action(action)
            return self.status()

        proc = self._run([action, "--", self.settings.service])
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or f"systemctl {action} завершился с кодом {proc.returncode}"
            )
            raise ControlError(message)

        # Даём systemd мгновение обновить состояние юнита.
        time.sleep(0.2)
        return self.status()

    # --- вспомогательное --------------------------------------------------

    def _payload(self, data: dict, error: str | None = None) -> dict:
        payload = {
            "service": self.settings.service,
            "mode": self.mode,
            "state": data.get("state") or "unknown",
            "sub_state": data.get("sub_state"),
            "unit_file_state": data.get("unit_file_state"),
            "active_since": data.get("active_since"),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if error:
            payload["error"] = error
        return payload

    def _mock_action(self, action: str) -> None:
        now = datetime.now().strftime("%a %Y-%m-%d %H:%M:%S")
        with self._mock_lock:
            if action == "stop":
                self._mock_state.update(
                    state="inactive", sub_state="dead", active_since=None
                )
            else:
                self._mock_state.update(
                    state="active", sub_state="running", active_since=now
                )
        time.sleep(0.15)
