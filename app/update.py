"""Проверка и установка обновлений zapret2 с GitHub Releases."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.config_model import ConfigModel
from app.strategies import (
    StrategyError,
    StrategySet,
    parse_strategy_options,
    serialize_strategy_set,
)
from app.validator import DryRunError

GITHUB_API = "https://api.github.com/repos/bol-van/zapret2/releases/latest"
GITHUB_DOWNLOAD = "https://github.com/bol-van/zapret2/releases/download"
USER_AGENT = "zapret2-web/0.9.2"

_TAG_RE = re.compile(r"^v?\d+(?:\.\d+){0,3}$")
_SHA_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[*]?(.+?)\s*$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_VERSION_RE = re.compile(r"v?\d+(?:\.\d+)*")

_MAX_DOWNLOAD = 64 * 1024 * 1024
_MAX_JSON = 2 * 1024 * 1024
_MAX_EXTRACT = 256 * 1024 * 1024
_MAX_MEMBERS = 6000
_KEEP_UPDATE_BACKUPS = 5

# Файлы, которым upstream install_easy.sh выдаёт права на исполнение.
_EXECUTABLES = {
    "install_bin.sh",
    "blockcheck2.sh",
    "install_easy.sh",
    "install_prereq.sh",
    "uninstall_easy.sh",
    "init.d/pfsense/zapret2.sh",
    "init.d/runit/zapret2/run",
    "init.d/runit/zapret2/finish",
    "init.d/openrc/zapret2",
    "init.d/sysv/zapret2",
    "init.d/openwrt/zapret2",
    "files/huawei/E8372/zapret-ip",
    "files/huawei/E8372/unzapret-ip",
    "files/huawei/E8372/run-zapret-hostlist",
    "files/huawei/E8372/unzapret",
    "files/huawei/E8372/zapret",
    "files/huawei/E8372/run-zapret-ip",
    "ipset/get_exclude.sh",
    "ipset/clear_lists.sh",
    "ipset/create_ipset.sh",
    "ipset/get_config.sh",
    "ipset/get_user.sh",
    "ipset/get_ipban.sh",
    "ipset/get_refilter_domains.sh",
    "ipset/get_refilter_ipsum.sh",
    "ipset/get_reestr_resolvable_domains.sh",
    "ipset/get_reestr_preresolved.sh",
    "ipset/get_reestr_preresolved_smart.sh",
    "ipset/get_reestr_resolve.sh",
    "ipset/get_reestr_hostlist.sh",
    "ipset/get_antifilter_allyouneed.sh",
    "ipset/get_antifilter_ipsum.sh",
    "ipset/get_antifilter_ipsmart.sh",
    "ipset/get_antifilter_ip.sh",
    "ipset/get_antifilter_ipresolve.sh",
    "ipset/get_antizapret_domains.sh",
}

_UNIT_NAMES = (
    "zapret2.service",
    "zapret2-list-update.service",
    "zapret2-list-update.timer",
)

_ARCH_MAP = {
    "x86_64": "linux-x86_64",
    "amd64": "linux-x86_64",
    "i386": "linux-x86",
    "i686": "linux-x86",
    "aarch64": "linux-arm64",
    "arm64": "linux-arm64",
    "armv7l": "linux-arm",
    "armv6l": "linux-arm",
    "mips": "linux-mips",
    "mips64": "linux-mips64",
    "mipsel": "linux-mipsel",
    "ppc": "linux-ppc",
    "ppc64": "linux-ppc",
    "riscv64": "linux-riscv64",
}


class UpdateError(RuntimeError):
    """Не удалось проверить или выполнить обновление."""


@dataclass
class _Txn:
    """Что уже сделано в процессе обновления; нужно для отката."""

    new_tree: Path | None = None
    old_tree: Path | None = None
    swapped: bool = False
    service_stopped: bool = False
    was_active: bool = True
    units_modified: bool = False
    unit_backup: list[tuple[str, Path, Path]] = field(default_factory=list)


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"v?(\d+(?:\.\d+)*)", text or "")
    if not match:
        return ()
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _safe_version(text: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", (text or "").strip())
    return value.strip("-._") or "unknown"


def _request_json(url: str, timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(_MAX_JSON + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"Не удалось получить данные GitHub: {exc}") from exc
    if len(raw) > _MAX_JSON:
        raise UpdateError("Ответ GitHub слишком большой")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError(f"GitHub вернул некорректный ответ: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("GitHub вернул неожиданный ответ")
    return data


def fetch_release(timeout: float = 20.0) -> dict:
    data = _request_json(GITHUB_API, timeout)
    tag = str(data.get("tag_name") or "").strip()
    if not _TAG_RE.match(tag):
        raise UpdateError(f"Некорректный тег релиза: {tag!r}")

    assets: dict[str, dict] = {}
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        assets[name] = {
            "size": int(item.get("size") or 0),
            "digest": str(item.get("digest") or ""),
        }

    return {
        "tag": tag,
        "url": data.get("html_url"),
        "published_at": data.get("published_at"),
        "assets": assets,
    }


def check_updates(current: str, timeout: float = 10.0) -> dict:
    release = fetch_release(timeout)
    latest = release["tag"]
    asset = f"zapret2-{latest}.tar.gz"
    info = release["assets"].get(asset) or {}
    digest = str(info.get("digest") or "")
    match = _DIGEST_RE.match(digest)
    sha256 = match.group(1).lower() if match else None
    available = bool(latest) and _version_tuple(latest) > _version_tuple(current)
    return {
        "current": current,
        "latest": latest,
        "update_available": available,
        "url": release["url"],
        "published_at": release["published_at"],
        "asset": asset,
        "asset_size": info.get("size") or None,
        "sha256": sha256,
    }


def _download(
    url: str,
    dest: Path,
    expected_sha256: str | None,
    timeout: float,
) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    expected_length = int(length)
                except ValueError:
                    expected_length = 0
                if expected_length > _MAX_DOWNLOAD:
                    raise UpdateError(
                        f"Файл слишком большой: {expected_length} байт"
                    )
            with open(part, "wb") as handle:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > _MAX_DOWNLOAD:
                        raise UpdateError("Загрузка превысила допустимый размер")
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"Не удалось скачать {dest.name}: {exc}") from exc

    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        part.unlink(missing_ok=True)
        raise UpdateError(
            f"SHA-256 не совпал для {dest.name}: "
            f"ожидался {expected_sha256}, получен {actual}"
        )
    os.replace(part, dest)
    return {"size": total, "sha256": actual}


def _extract(tar_path: Path, dest: Path) -> tuple[Path, Path]:
    """Безопасно распаковать архив: только каталоги и обычные файлы."""
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    total = 0
    members = 0
    try:
        with tarfile.open(tar_path, "r:gz") as archive:
            for member in archive:
                members += 1
                if members > _MAX_MEMBERS:
                    raise UpdateError("В архиве слишком много файлов")
                name = member.name
                parts = PurePosixPath(name).parts
                if (
                    not parts
                    or PurePosixPath(name).is_absolute()
                    or any(part == ".." for part in parts)
                ):
                    raise UpdateError(f"Небезопасный путь в архиве: {name!r}")
                target = dest.joinpath(*parts)
                try:
                    target.resolve().relative_to(dest_resolved)
                except ValueError as exc:
                    raise UpdateError(
                        f"Путь выходит за пределы каталога: {name!r}"
                    ) from exc

                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    total += max(0, member.size)
                    if total > _MAX_EXTRACT:
                        raise UpdateError(
                            "Распакованный архив превысил допустимый размер"
                        )
                    source = archive.extractfile(member)
                    if source is None:
                        raise UpdateError(f"Не удалось прочитать {name!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source, open(target, "wb") as handle:
                        shutil.copyfileobj(source, handle)
                    mode = member.mode & 0o777
                    os.chmod(target, mode or 0o644)
                else:
                    raise UpdateError(
                        f"Неподдерживаемый тип файла в архиве: {name!r}"
                    )
    except (tarfile.TarError, OSError) as exc:
        raise UpdateError(f"Не удалось распаковать архив: {exc}") from exc

    roots = [item for item in dest.iterdir() if item.is_dir()]
    if len(roots) != 1:
        raise UpdateError("В архиве ожидался один корневой каталог")
    return roots[0], dest


def _verify_checksums(base: Path, sha_path: Path) -> dict:
    try:
        lines = sha_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise UpdateError(f"Не удалось прочитать sha256sum.txt: {exc}") from exc

    checked = 0
    mismatches: list[str] = []
    missing: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _SHA_RE.match(stripped)
        if not match:
            continue
        expected, raw_name = match.group(1).lower(), match.group(2).strip()
        name = raw_name[2:] if raw_name.startswith("./") else raw_name
        parts = PurePosixPath(name).parts
        if (
            not parts
            or PurePosixPath(name).is_absolute()
            or any(part == ".." for part in parts)
        ):
            raise UpdateError(f"Небезопасный путь в sha256sum.txt: {name!r}")
        target = base.joinpath(*parts)
        checked += 1
        if not target.is_file():
            missing.append(name)
            continue
        digest = hashlib.sha256()
        try:
            with open(target, "rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
        except OSError as exc:
            raise UpdateError(f"Не удалось проверить {name}: {exc}") from exc
        if digest.hexdigest() != expected:
            mismatches.append(name)

    if not checked:
        raise UpdateError("sha256sum.txt не содержит контрольных сумм")
    if missing or mismatches:
        detail = []
        if missing:
            detail.append("нет файлов: " + ", ".join(missing[:5]))
        if mismatches:
            detail.append("не совпали суммы: " + ", ".join(mismatches[:5]))
        raise UpdateError("Проверка sha256sum не прошла: " + "; ".join(detail))
    return {"checked": checked, "mismatches": 0, "missing": 0}


def _detect_arch(release_root: Path, install: Path) -> str:
    link = install / "nfq2" / "nfqws2"
    if link.is_symlink():
        target = PurePosixPath(os.readlink(link))
        if len(target.parts) >= 2:
            candidate = target.parts[-2]
            if (release_root / "binaries" / candidate / "nfqws2").is_file():
                return candidate

    machine = platform.machine().lower()
    candidate = _ARCH_MAP.get(machine)
    if candidate and (release_root / "binaries" / candidate / "nfqws2").is_file():
        return candidate

    available = [
        item.name
        for item in (release_root / "binaries").iterdir()
        if item.is_dir() and (item / "nfqws2").is_file()
    ]
    if len(available) == 1:
        return available[0]
    raise UpdateError(
        "Не удалось определить архитектуру: "
        + (", ".join(available[:8]) or "нет бинарников в релизе")
    )


class Updater:
    def __init__(
        self,
        control,
        validator,
        *,
        host_root: str | Path | None = None,
        install_dir: str | None = None,
        data_root: str | Path | None = None,
        backup_root: str | Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self.control = control
        self.validator = validator
        self.host_root = Path(
            host_root or os.getenv("HOST_ROOT", "/host")
        ).resolve()
        install_dir = (install_dir or os.getenv("ZAPRET_INSTALL_DIR", "/opt/zapret2")).strip()
        if not install_dir.startswith("/") or ".." in PurePosixPath(install_dir).parts:
            raise ValueError(f"Некорректный ZAPRET_INSTALL_DIR: {install_dir!r}")
        self.install_dir = install_dir
        self.install = self.host_root / install_dir.lstrip("/")
        self.data_root = Path(
            data_root or os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2")
        )
        self.backup_root = Path(
            backup_root
            or os.getenv(
                "ZAPRET_BACKUP_ROOT",
                str(self.host_root / "var" / "backups" / "zapret2"),
            )
        )
        self.timeout = float(
            timeout or os.getenv("ZAPRET_UPDATE_TIMEOUT", "180")
        )
        self.systemd_dirs = (
            self.host_root / "etc" / "systemd" / "system",
            self.host_root / "usr" / "lib" / "systemd" / "system",
        )
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
            "log": [],
        }

    # --- публичное API ----------------------------------------------------

    def status(self) -> dict:
        with self._state_lock:
            data = {
                **self._state,
                "log": list(self._state.get("log") or []),
            }
        data["interrupted"] = self._lockfile().exists() and not data["running"]
        return data

    def _lockfile(self) -> Path:
        return self.data_root / "update" / ".updating"

    def update(
        self,
        tag: str | None = None,
        *,
        force: bool = False,
        tarball: str | Path | None = None,
        sha256: str | None = None,
    ) -> dict:
        self._acquire()
        try:
            return self._execute(tag, force=force, tarball=tarball, sha256=sha256)
        finally:
            self._release()

    def start(self, tag: str | None = None, *, force: bool = False) -> None:
        """Запустить обновление в фоне. Прогресс и итог — в status()."""
        self._acquire()
        worker = threading.Thread(
            target=self._background,
            args=(tag,),
            kwargs={"force": force},
            name="zapret2-update",
            daemon=True,
        )
        self._worker = worker
        try:
            worker.start()
        except RuntimeError:
            self._worker = None
            self._release()
            raise

    def wait_for_shutdown(self, timeout: float = 25.0) -> None:
        """Дождаться завершения активного обновления при штатной остановке."""
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)

    def _background(self, tag: str | None, *, force: bool) -> None:
        try:
            self._execute(tag, force=force, tarball=None, sha256=None)
        except UpdateError:
            pass
        finally:
            self._release()

    def _acquire(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise UpdateError("Обновление уже выполняется")
        lockfile = self._lockfile()
        try:
            lockfile.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                lockfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
        except FileExistsError:
            self._lock.release()
            raise UpdateError(
                "Предыдущее обновление не завершилось: остался маркер "
                f"{lockfile}. Проверьте сервис и удалите маркер вручную."
            ) from None
        except OSError as exc:
            self._lock.release()
            raise UpdateError(
                f"Не удалось создать маркер обновления {lockfile}: {exc}"
            ) from exc
        with self._state_lock:
            self._state.update(
                running=True,
                stage="start",
                started_at=datetime.now().isoformat(timespec="seconds"),
                finished_at=None,
                result=None,
                error=None,
                log=[],
            )
        self._log("старт обновления")

    def _release(self) -> None:
        self._lockfile().unlink(missing_ok=True)
        with self._state_lock:
            self._state["running"] = False
        self._lock.release()

    def _execute(
        self,
        tag: str | None,
        *,
        force: bool,
        tarball: str | Path | None,
        sha256: str | None,
    ) -> dict:
        started = time.monotonic()
        try:
            result = self._apply(
                tag,
                force=force,
                tarball=tarball,
                sha256=sha256,
            )
            duration = round(time.monotonic() - started, 1)
            result["duration"] = duration
            self._log(f"готово за {duration} с")
            with self._state_lock:
                self._state.update(
                    stage="done",
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    result=dict(result),
                    error=None,
                )
                result["log"] = list(self._state["log"])
            return result
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            with self._state_lock:
                self._state.update(
                    stage="failed",
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    error=message,
                )
            self._log(f"ошибка: {message}")
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError(message) from exc

    # --- этапы ------------------------------------------------------------

    def _apply(
        self,
        tag: str | None,
        *,
        force: bool,
        tarball: str | Path | None,
        sha256: str | None,
    ) -> dict:
        if not self.install.is_dir():
            raise UpdateError(f"Каталог zapret2 не найден: {self.install}")

        self._stage("current version")
        try:
            current = self.control.version().get("version") or ""
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(f"Не удалось определить версию zapret2: {exc}") from exc

        self._stage("release info")
        release = fetch_release(self.timeout)
        target = (tag or release["tag"]).strip()
        if not _TAG_RE.match(target):
            raise UpdateError(f"Некорректный тег: {target!r}")
        if target != release["tag"]:
            raise UpdateError(
                f"Можно установить только последний релиз {release['tag']}"
            )
        if (
            not force
            and current
            and _version_tuple(target) <= _version_tuple(current)
        ):
            raise UpdateError(
                f"Уже установлена версия {current}; обновление не требуется"
            )

        asset_name = f"zapret2-{target}.tar.gz"
        asset = release["assets"].get(asset_name)
        if not asset:
            raise UpdateError(f"В релизе {target} нет файла {asset_name}")
        digest = _DIGEST_RE.match(str(asset.get("digest") or ""))
        expected = digest.group(1).lower() if digest else sha256

        stage = self.data_root / "update" / f"{_safe_version(target)}-{_now()}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        self._log(f"релиз {target}, текущая версия {current or 'неизвестна'}")
        self._log(f"временный каталог: {stage}")

        txn = _Txn()
        try:
            self._stage("download")
            if tarball:
                tarball_path = Path(tarball)
                if not tarball_path.is_file():
                    raise UpdateError(f"Файл не найден: {tarball_path}")
            else:
                tarball_path = stage / asset_name
                self._log(f"скачивание {asset_name}")
                info = _download(
                    f"{GITHUB_DOWNLOAD}/{target}/{asset_name}",
                    tarball_path,
                    expected,
                    self.timeout,
                )
                self._log(
                    f"скачано {info['size']} байт, sha256 {info['sha256']}"
                )

            sha_path = stage / "sha256sum.txt"
            sha_asset = release["assets"].get("sha256sum.txt")
            sha_digest = _DIGEST_RE.match(
                str((sha_asset or {}).get("digest") or "")
            )
            if not tarball:
                self._log("скачивание sha256sum.txt")
                _download(
                    f"{GITHUB_DOWNLOAD}/{target}/sha256sum.txt",
                    sha_path,
                    sha_digest.group(1).lower() if sha_digest else None,
                    self.timeout,
                )

            self._stage("extract")
            release_root, extract_base = _extract(
                tarball_path, stage / "extract"
            )
            self._log(f"распаковано: {release_root.name}")

            self._stage("checksums")
            checks = None
            if sha_path.is_file():
                checks = _verify_checksums(extract_base, sha_path)
                self._log(
                    f"sha256sum: проверено {checks['checked']} файлов"
                )
            else:
                self._log("sha256sum: пропущено (локальный архив)")

            self._stage("sanity")
            for required in (
                "config.default",
                "init.d/sysv/zapret2",
                "lua/zapret-lib.lua",
                "common",
            ):
                if not (release_root / required).exists():
                    raise UpdateError(
                        f"В релизе отсутствует обязательный элемент: {required}"
                    )
            arch = _detect_arch(release_root, self.install)
            bin_dir = release_root / "binaries" / arch
            for name in ("nfqws2", "ip2net", "mdig"):
                if not (bin_dir / name).is_file():
                    raise UpdateError(
                        f"В релизе нет binaries/{arch}/{name}"
                    )
            self._log(f"архитектура: {arch}")

            self._stage("preflight")
            self._preflight_binary(bin_dir / "nfqws2", target)

            self._stage("backup")
            backup = self._backup_install(current)
            self._log(f"бэкап: {self._display(backup)}")
            removed = self._prune_backups()
            if removed:
                self._log(
                    "удалены старые бэкапы обновления: "
                    + ", ".join(removed)
                )

            self._stage("stage tree")
            new_tree = self.install.parent / (
                f"{self.install.name}.new.{_now()}"
            )
            if new_tree.exists():
                shutil.rmtree(new_tree)
            shutil.copytree(release_root, new_tree, symlinks=True)
            preserved = self._overlay_preserved(self.install, new_tree)
            self._log(
                "сохранено: " + (", ".join(preserved) if preserved else "—")
            )
            self._ensure_binary_links(new_tree, arch)
            self._default_files(new_tree)
            self._fix_perms(new_tree, arch)
            if not (new_tree / "config").is_file():
                raise UpdateError("В новом дереве нет config")
            self._log(f"подготовлено дерево: {new_tree}")
            txn.new_tree = new_tree

            self._stage("units")
            unit_targets = self._unit_targets(release_root)
            txn.unit_backup = self._backup_units(unit_targets)

            self._stage("stop")
            try:
                txn.was_active = (
                    self.control.status().get("state") == "active"
                )
            except Exception:  # noqa: BLE001
                txn.was_active = True
            txn.service_stopped = True
            self._service_stop()

            self._stage("swap")
            old_tree = self.install.parent / (
                f"{self.install.name}.old.{_now()}"
            )
            if old_tree.exists():
                shutil.rmtree(old_tree)
            txn.old_tree = old_tree
            os.replace(self.install, old_tree)
            try:
                os.replace(new_tree, self.install)
            except Exception:
                os.replace(old_tree, self.install)
                raise
            txn.swapped = True
            self._log(f"установлены файлы {target}")

            self._stage("units install")
            changed_units = self._install_units(unit_targets, txn.unit_backup)
            if changed_units:
                txn.units_modified = True
                self._daemon_reload()
                self._log("обновлены unit-файлы: " + ", ".join(changed_units))
            else:
                self._log("unit-файлы без изменений")

            self._stage("validate")
            validation = self._validate_installed_config()
            self._log(
                "конфиг проверен: dry-run={} lua={}".format(
                    "ok" if validation.get("dry_run", {}).get("ok") else "—",
                    "ok" if validation.get("lua", {}).get("ok") else "—",
                )
            )

            self._stage("start")
            status = self._service_start()

            self._stage("cleanup")
            shutil.rmtree(old_tree, ignore_errors=True)
            self._log(f"удалено старое дерево: {old_tree.name}")

            return {
                "ok": True,
                "from": current or None,
                "to": target,
                "asset": asset_name,
                "asset_size": asset.get("size") or None,
                "sha256": expected,
                "backup": self._display(backup),
                "checksums": checks,
                "validation": validation,
                "units_updated": changed_units,
                "status": status,
            }
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            detail = self._rollback(detail, txn)
            raise UpdateError(detail) from exc
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    # --- вспомогательные этапы -------------------------------------------

    def _preflight_binary(self, binary: Path, target: str) -> None:
        if getattr(self.control, "mode", "") == "mock":
            self._log("preflight: пропущено в mock-режиме")
            return
        if not os.access(binary, os.X_OK):
            try:
                os.chmod(binary, 0o755)
            except OSError as exc:
                raise UpdateError(
                    f"Не удалось выставить права на новый nfqws2: {exc}"
                ) from exc
        try:
            proc = self.control.run_host(
                self._host_visible(binary), ["--version"], timeout=30
            )
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(
                f"Новый nfqws2 не запускается: {exc}"
            ) from exc
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            raise UpdateError(
                "Новый nfqws2 не запускается: "
                + (output[-1000:] or f"код {proc.returncode}")
            )
        match = _VERSION_RE.search(output)
        if match and _version_tuple(match.group(0)) != _version_tuple(target):
            raise UpdateError(
                f"Новый бинарник сообщил версию {match.group(0)}, "
                f"ожидалась {target}"
            )
        self._log(f"preflight: {output.splitlines()[0] if output else 'ok'}")

    def _backup_install(self, current: str) -> Path:
        self.backup_root.mkdir(parents=True, exist_ok=True)
        stamp = _now()
        name = f"zapret2-{_safe_version(current)}-{stamp}.tar.gz"
        target = self.backup_root / name
        counter = 1
        while target.exists():
            target = self.backup_root / (
                f"zapret2-{_safe_version(current)}-{stamp}-{counter}.tar.gz"
            )
            counter += 1
        try:
            fd = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            with os.fdopen(fd, "wb") as raw_handle:
                with tarfile.open(fileobj=raw_handle, mode="w:gz") as archive:
                    archive.add(self.install, arcname=self.install.name)
            os.chmod(target, 0o600)
        except (OSError, tarfile.TarError) as exc:
            target.unlink(missing_ok=True)
            raise UpdateError(
                f"Не удалось создать бэкап {self._display(target)}: {exc}"
            ) from exc

        try:
            with tarfile.open(target, "r:gz") as archive:
                members = archive.getmembers()
            if not members:
                raise UpdateError("Бэкап получился пустым")
        except (OSError, tarfile.TarError) as exc:
            raise UpdateError(
                f"Бэкап {self._display(target)} повреждён: {exc}"
            ) from exc
        return target

    def _prune_backups(self) -> list[str]:
        items: list[tuple[float, Path]] = []
        for path in self.backup_root.glob("zapret2-*.tar.gz"):
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
        items.sort(key=lambda pair: pair[0], reverse=True)
        removed: list[str] = []
        for _mtime, old in items[_KEEP_UPDATE_BACKUPS:]:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                continue
        return removed

    def _overlay_preserved(self, old: Path, new: Path) -> list[str]:
        preserved: list[str] = []

        def copy_file(source: Path) -> None:
            relative = source.relative_to(old)
            target = new / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
            preserved.append(relative.as_posix())

        config = old / "config"
        if config.is_file():
            copy_file(config)
        for backup in sorted(old.glob("config.bak.*")):
            if backup.is_file():
                copy_file(backup)

        for pattern in (
            "zapret-hosts-user*.txt",
            "zapret-hosts-auto.txt",
            "zapret-ip-user*.txt",
        ):
            for item in sorted((old / "ipset").glob(pattern)):
                if item.is_file():
                    copy_file(item)

        for custom in sorted(old.glob("init.d/*/custom.d")):
            if custom.is_dir():
                relative = custom.relative_to(old)
                target = new / relative
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(custom, target, dirs_exist_ok=True, symlinks=True)
                preserved.append(relative.as_posix() + "/")

        if not (new / "config").is_file():
            default = new / "config.default"
            if default.is_file():
                shutil.copy2(default, new / "config")
                os.chmod(new / "config", 0o600)
                preserved.append("config (из config.default)")
        return preserved

    def _default_files(self, tree: Path) -> None:
        """Создать недостающие файлы так же, как default_files в install_easy.sh."""
        ipset = tree / "ipset"
        ipset.mkdir(parents=True, exist_ok=True)
        exclude = ipset / "zapret-hosts-user-exclude.txt"
        exclude_default = ipset / "zapret-hosts-user-exclude.txt.default"
        if not exclude.exists() and exclude_default.is_file():
            shutil.copy2(exclude_default, exclude)
        user = ipset / "zapret-hosts-user.txt"
        if not user.exists():
            user.write_text("nonexistent.domain\n", encoding="utf-8")
        ipban = ipset / "zapret-hosts-user-ipban.txt"
        if not ipban.exists():
            ipban.touch()
        (tree / "tmp").mkdir(exist_ok=True)
        for custom in tree.glob("init.d/*/custom.d"):
            custom.mkdir(parents=True, exist_ok=True)

    def _ensure_binary_links(self, tree: Path, arch: str) -> None:
        for name, folder in (
            ("nfqws2", "nfq2"),
            ("ip2net", "ip2net"),
            ("mdig", "mdig"),
        ):
            binary = tree / "binaries" / arch / name
            if not binary.is_file():
                raise UpdateError(f"В релизе нет {binary.relative_to(tree)}")
            link = tree / folder / name
            if link.is_symlink() or link.exists():
                if link.is_dir() and not link.is_symlink():
                    raise UpdateError(f"Неожиданный каталог: {link}")
                link.unlink()
            try:
                os.symlink(f"../binaries/{arch}/{name}", link)
            except OSError:
                # Windows без режима разработчика — раскладываем копии.
                shutil.copy2(binary, link)
                os.chmod(link, 0o755)

    def _fix_perms(self, tree: Path, arch: str) -> None:
        for current, dirs, files in os.walk(tree, followlinks=False):
            base = Path(current)
            for name in dirs:
                path = base / name
                if not path.is_symlink():
                    os.chmod(path, 0o755)
            for name in files:
                path = base / name
                if path.is_symlink():
                    continue
                relative = path.relative_to(tree).as_posix()
                parts = PurePosixPath(relative).parts
                if (
                    "binaries" in parts
                    and name in {"dvtws2", "nfqws2", "ip2net", "mdig"}
                ):
                    os.chmod(path, 0o755)
                elif relative in _EXECUTABLES:
                    os.chmod(path, 0o755)
                elif relative == "config" or name.startswith("config.bak."):
                    os.chmod(path, 0o600)
                else:
                    os.chmod(path, 0o644)

    def _unit_targets(self, release_root: Path) -> list[tuple[Path, Path]]:
        source_dir = release_root / "init.d" / "systemd"
        targets: list[tuple[Path, Path]] = []
        for name in _UNIT_NAMES:
            source = source_dir / name
            if not source.is_file():
                continue
            for base in self.systemd_dirs:
                destination = base / name
                if destination.is_symlink():
                    self._log(
                        f"unit {destination} — симлинк, не трогаю"
                    )
                    break
                if destination.exists():
                    targets.append((source, destination))
                    break
        return targets

    def _backup_units(
        self, targets: list[tuple[Path, Path]]
    ) -> list[tuple[str, Path, Path]]:
        if not targets:
            return []
        stamp = _now()
        directory = self.backup_root / f"units-{stamp}"
        counter = 1
        while directory.exists():
            directory = self.backup_root / f"units-{stamp}-{counter}"
            counter += 1
        directory.mkdir(parents=True, exist_ok=True)
        backups: list[tuple[str, Path, Path]] = []
        for _source, destination in targets:
            backup = directory / destination.name
            shutil.copy2(destination, backup)
            backups.append((destination.name, backup, destination))
        self._log(f"бэкап unit-файлов: {self._display(directory)}")
        return backups

    def _install_units(
        self,
        targets: list[tuple[Path, Path]],
        backups: list[tuple[str, Path, Path]],
    ) -> list[str]:
        if not targets:
            return []
        changed: list[str] = []
        for source, destination in targets:
            try:
                old = destination.read_bytes()
                new = source.read_bytes()
            except OSError as exc:
                raise UpdateError(
                    f"Не удалось прочитать unit {destination.name}: {exc}"
                ) from exc
            if old == new:
                continue
            temporary = destination.with_name(
                f".{destination.name}.tmp.{os.getpid()}"
            )
            try:
                temporary.write_bytes(new)
                os.chmod(temporary, 0o644)
                os.replace(temporary, destination)
            except OSError as exc:
                temporary.unlink(missing_ok=True)
                raise UpdateError(
                    f"Не удалось обновить unit {destination.name}: {exc}"
                ) from exc
            changed.append(destination.name)
        return changed

    def _restore_units(
        self, backups: list[tuple[str, Path, Path]]
    ) -> None:
        for _, backup, destination in backups:
            if backup.is_file():
                temporary = destination.with_name(
                    f".{destination.name}.restore.{os.getpid()}"
                )
                shutil.copy2(backup, temporary)
                os.replace(temporary, destination)

    def _daemon_reload(self) -> None:
        if getattr(self.control, "mode", "") == "mock":
            return
        proc = self.control.run_host(
            "systemctl", ["daemon-reload"], timeout=30
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "systemctl daemon-reload завершился с ошибкой"
            )
            raise UpdateError(message)

    def _validate_installed_config(self) -> dict:
        path = self.install / "config"
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UpdateError(f"Не удалось прочитать config: {exc}") from exc
        model = ConfigModel(content)
        entry = model.by_name.get("NFQWS2_OPT")
        if entry is None:
            return {
                "skipped": True,
                "reason": "в конфиге нет NFQWS2_OPT",
            }
        try:
            strategy_set = parse_strategy_options(entry.value)
            text = serialize_strategy_set(
                StrategySet(
                    global_lines=[],
                    strategies=strategy_set.strategies,
                )
            )
            dry = self.validator.validate(
                strategy_set.global_lines, text.splitlines()
            )
            lua = self.validator.validate_lua(strategy_set.global_lines)
        except (StrategyError, DryRunError) as exc:
            raise UpdateError(f"Проверка конфига не прошла: {exc}") from exc
        return {"dry_run": dry, "lua": lua}

    def _service_stop(self) -> None:
        self.control.action("stop")
        self._wait_state({"inactive", "failed"}, 15, "остановки")

    def _service_start(self) -> dict:
        self.control.action("start")
        self._wait_state({"active"}, 20, "запуска")
        return self.control.status()

    def _wait_state(
        self, wanted: set[str], timeout: float, label: str
    ) -> None:
        deadline = time.monotonic() + timeout
        last: dict | None = None
        while time.monotonic() < deadline:
            last = self.control.status()
            if last.get("state") in wanted:
                if wanted != {"active"} or last.get("sub_state") in (
                    "running",
                    "exited",
                ):
                    return
            time.sleep(0.5)
        raise UpdateError(
            f"Сервис не дождался {label}: "
            f"{last.get('state') if last else '—'}"
            f"/{last.get('sub_state') if last else '—'}"
        )

    def _rollback(self, detail: str, txn: _Txn) -> str:
        swapped = txn.swapped
        service_stopped = txn.service_stopped
        old_tree = txn.old_tree
        new_tree = txn.new_tree
        install = self.install
        backup_units = txn.unit_backup if txn.units_modified else []

        if not swapped and not service_stopped and not backup_units:
            if new_tree is not None:
                shutil.rmtree(new_tree, ignore_errors=True)
            return detail

        self._log("откат…")
        rollback_errors: list[str] = []

        try:
            if swapped:
                failed = install.parent / (
                    f"{install.name}.failed.{_now()}"
                )
                try:
                    self.control.action("stop")
                except Exception:  # noqa: BLE001
                    pass
                if failed.exists():
                    shutil.rmtree(failed, ignore_errors=True)
                os.replace(install, failed)
                os.replace(old_tree, install)
                self._log(f"файлы возвращены, сбойное дерево: {failed.name}")
            elif new_tree is not None:
                shutil.rmtree(new_tree, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            rollback_errors.append(str(exc) or exc.__class__.__name__)

        if backup_units:
            try:
                self._restore_units(backup_units)
                self._daemon_reload()
                self._log("unit-файлы восстановлены")
            except Exception as exc:  # noqa: BLE001
                rollback_errors.append(str(exc) or exc.__class__.__name__)

        if (swapped or service_stopped) and txn.was_active:
            try:
                self._service_start()
                self._log("сервис запущен после отката")
            except Exception as exc:  # noqa: BLE001
                rollback_errors.append(str(exc) or exc.__class__.__name__)

        if rollback_errors:
            return (
                detail
                + "; ОТКАТ НЕ УДАЛСЯ: "
                + "; ".join(rollback_errors)
            )
        return detail + "; выполнен откат"

    # --- утилиты ----------------------------------------------------------

    def _stage(self, name: str) -> None:
        with self._state_lock:
            self._state["stage"] = name
        self._log("этап: " + name)

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._state_lock:
            log = self._state.setdefault("log", [])
            log.append(f"{stamp} {message}")
            if len(log) > 200:
                del log[:-200]

    def _host_visible(self, path: Path) -> str:
        try:
            relative = path.resolve().relative_to(self.host_root)
        except (OSError, ValueError):
            return str(path)
        return "/" + relative.as_posix()

    def _display(self, path: Path) -> str:
        return self._host_visible(path)
