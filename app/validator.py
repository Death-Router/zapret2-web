"""Проверка опций nfqws2 на хосте: dry-run и инициализация Lua."""

from __future__ import annotations

import os
import tempfile

from app.control import ControlError, ServiceControl


class DryRunError(RuntimeError):
    """nfqws2 отклонил опции или Lua-инициализацию."""


class DryRunValidator:
    def __init__(
        self,
        control: ServiceControl,
        host_root: str | None = None,
        host_tmp: str | None = None,
        lib_path: str | None = None,
    ) -> None:
        self.control = control
        self.host_root = (host_root or os.getenv("HOST_ROOT", "/host")).rstrip(
            "/"
        )
        self.host_tmp = (host_tmp or os.getenv("HOST_TMP", "/tmp")).rstrip(
            "/"
        )
        self.lib_path = lib_path or os.getenv(
            "ZAPRET_LIB", "/opt/zapret2/lua/zapret-lib.lua"
        )

    @property
    def available(self) -> bool:
        return self.control.mode == "nsenter"

    def _base(self, global_lines: list[str]) -> list[str]:
        lines = ["--qnum=9999"]
        if not any(self.lib_path in line for line in global_lines):
            lines.append(f"--lua-init=@{self.lib_path}")
        return lines

    def _run_options(self, lines: list[str], label: str) -> dict:
        content = "\n".join(lines) + "\n"
        container_tmp = f"{self.host_root}{self.host_tmp}"
        try:
            os.makedirs(container_tmp, exist_ok=True)
        except OSError as exc:
            raise DryRunError(
                f"Не удалось подготовить каталог проверки: {exc}"
            ) from exc

        try:
            handle = tempfile.NamedTemporaryFile(
                "w",
                prefix="zapret2-check-",
                suffix=".opts",
                dir=container_tmp,
                delete=False,
                encoding="utf-8",
            )
        except OSError as exc:
            raise DryRunError(
                f"Не удалось создать файл проверки: {exc}"
            ) from exc

        path = handle.name
        try:
            with handle:
                handle.write(content)
            os.chmod(path, 0o644)
            host_path = f"{self.host_tmp}/{os.path.basename(path)}"
            proc = self.control.run_host(
                self.control.settings.bin_path,
                [f"@{host_path}"],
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
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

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
