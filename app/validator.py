"""Проверка опций nfqws2 на хосте: dry-run и инициализация Lua."""

from __future__ import annotations

import os
import shlex

from app.control import ControlError, ServiceControl


class DryRunError(RuntimeError):
    """nfqws2 отклонил опции или Lua-инициализацию."""


class DryRunValidator:
    def __init__(
        self,
        control: ServiceControl,
        lib_path: str | None = None,
    ) -> None:
        self.control = control
        self.lib_path = lib_path or os.getenv(
            "ZAPRET_LIB", "/opt/zapret2/lua/zapret-lib.lua"
        )

    @property
    def available(self) -> bool:
        return self.control.mode in ("nsenter", "systemctl")

    def _base(self, global_lines: list[str]) -> list[str]:
        lines = ["--qnum=9999"]
        if not any(self.lib_path in line for line in global_lines):
            lines.append(f"--lua-init=@{self.lib_path}")
        return lines

    def _run_options(self, lines: list[str], label: str) -> dict:
        tokens: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("--name="):
                continue
            try:
                tokens.extend(shlex.split(stripped))
            except ValueError as exc:
                raise DryRunError(
                    f"Некорректная строка опций ({exc}): {stripped[:200]}"
                ) from exc

        try:
            proc = self.control.run_host(
                self.control.settings.bin_path,
                tokens,
                timeout=60,
            )
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode != 0:
                raise DryRunError(
                    output[-4000:]
                    or f"{label} завершился с кодом {proc.returncode}"
                )
            return {
                "ok": True,
                "skipped": False,
                "label": label,
                "output": output[-4000:],
            }
        except ControlError as exc:
            raise DryRunError(str(exc)) from exc
        except OSError as exc:
            raise DryRunError(f"Не удалось запустить nfqws2: {exc}") from exc

    def validate(
        self, global_lines: list[str], option_lines: list[str]
    ) -> dict:
        if not self.available:
            return {
                "ok": True,
                "skipped": True,
                "label": "dry-run",
                "output": "dry-run недоступен в текущем режиме",
            }

        lines = ["--dry-run", *self._base(global_lines)]
        # --name=... содержит пробелы, а файловый парсер nfqws2 режет по ним.
        for line in list(global_lines) + list(option_lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("--name="):
                continue
            lines.append(stripped)
        return self._run_options(lines, "nfqws2 --dry-run")

    def validate_lua(self, global_lines: list[str]) -> dict:
        if not self.available:
            return {
                "ok": True,
                "skipped": True,
                "label": "lua-init",
                "output": "Lua-проверка недоступна в текущем режиме",
            }

        lines = ["--intercept=0", *self._base(global_lines)]
        for line in global_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("--name="):
                continue
            lines.append(stripped)
        return self._run_options(lines, "nfqws2 --intercept=0 (Lua init)")
