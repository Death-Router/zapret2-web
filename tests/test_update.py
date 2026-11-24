import io
import tarfile
import time
from pathlib import Path

import pytest

from app import update as update_module
from app.control import ControlError
from app.update import UpdateError, Updater, _extract, _verify_checksums, check_updates

TAG = "v9.9"
ASSET = f"zapret2-{TAG}.tar.gz"


class FakeControl:
    mode = "mock"

    def __init__(self) -> None:
        self.state = "active"
        self.actions: list[str] = []
        self.fail_next_starts = 0

    def version(self) -> dict:
        return {"version": "v1.0.7", "raw": "v1.0.7"}

    def status(self) -> dict:
        return {
            "state": self.state,
            "sub_state": "running" if self.state == "active" else "dead",
        }

    def action(self, name: str) -> dict:
        self.actions.append(name)
        if name == "start" and self.fail_next_starts:
            self.fail_next_starts -= 1
            raise ControlError("сервис не запустился (тест)")
        self.state = "inactive" if name == "stop" else "active"
        return self.status()


class FakeValidator:
    def validate(self, global_lines, option_lines) -> dict:
        return {"ok": True, "skipped": False}

    def validate_lua(self, global_lines) -> dict:
        return {"ok": True, "skipped": False}


def add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o755
    archive.addfile(info, io.BytesIO(data))


def build_release(path: Path, root: str = f"zapret2-{TAG}") -> Path:
    with tarfile.open(path, "w:gz") as archive:
        directory = tarfile.TarInfo(root)
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        add_bytes(archive, f"{root}/config.default", b"NFQWS2_OPT=\"--name=new\"\n")
        add_bytes(archive, f"{root}/init.d/sysv/zapret2", b"#!/bin/sh\n")
        add_bytes(archive, f"{root}/lua/zapret-lib.lua", b"-- lib\n")
        add_bytes(archive, f"{root}/common/base.sh", b"# base\n")
        for name in ("nfq2", "ip2net", "mdig"):
            add_bytes(archive, f"{root}/{name}/.keep", b"")
        for name in ("nfqws2", "ip2net", "mdig"):
            add_bytes(archive, f"{root}/binaries/linux-x86_64/{name}", b"ELF-fake")
    return path


@pytest.fixture()
def env(tmp_path, monkeypatch):
    host = tmp_path / "host"
    install = host / "opt" / "zapret2"
    install.mkdir(parents=True)
    (install / "config").write_text('NFQWS2_OPT=""\n', encoding="utf-8")
    (install / "marker.txt").write_text("old tree\n", encoding="utf-8")
    release = build_release(tmp_path / ASSET)
    monkeypatch.setattr(
        update_module,
        "fetch_release",
        lambda timeout=20.0: {
            "tag": TAG,
            "url": None,
            "published_at": None,
            "assets": {ASSET: {"size": release.stat().st_size, "digest": ""}},
        },
    )
    control = FakeControl()
    updater = Updater(
        control,
        validator=FakeValidator(),
        host_root=host,
        install_dir="/opt/zapret2",
        data_root=tmp_path / "data",
        backup_root=tmp_path / "backups",
        timeout=5,
    )
    return {"updater": updater, "control": control, "install": install, "release": release}


def test_successful_update_replaces_tree_and_keeps_config(env):
    result = env["updater"].update(tarball=env["release"])
    assert result["to"] == TAG
    assert result["from"] == "v1.0.7"
    assert not (env["install"] / "marker.txt").exists()
    assert (env["install"] / "binaries" / "linux-x86_64" / "nfqws2").is_file()
    assert 'NFQWS2_OPT=""' in (env["install"] / "config").read_text(encoding="utf-8")
    assert env["control"].actions == ["stop", "start"]
    assert env["updater"].status()["stage"] == "done"


def test_failed_start_rolls_back_to_previous_tree(env):
    env["control"].fail_next_starts = 1
    with pytest.raises(UpdateError, match="выполнен откат"):
        env["updater"].update(tarball=env["release"])
    assert (env["install"] / "marker.txt").read_text(encoding="utf-8") == "old tree\n"
    assert not (env["install"] / "binaries").exists()
    assert env["control"].state == "active"
    status = env["updater"].status()
    assert status["stage"] == "failed"
    assert "выполнен откат" in status["error"]
    assert status["running"] is False


def test_failed_update_leaves_no_staging_tree(env):
    env["control"].fail_next_starts = 1
    with pytest.raises(UpdateError):
        env["updater"].update(tarball=env["release"])
    leftovers = [p.name for p in env["install"].parent.iterdir() if ".new." in p.name]
    assert leftovers == []


def test_start_runs_in_background_and_rejects_concurrent_run(env, monkeypatch):
    updater = env["updater"]

    def slow_apply(tag, **kwargs):
        time.sleep(0.4)
        return {"ok": True, "to": "slow"}

    monkeypatch.setattr(updater, "_apply", slow_apply)
    started = time.monotonic()
    updater.start(None, force=False)
    assert time.monotonic() - started < 0.2
    assert updater.status()["running"] is True

    with pytest.raises(UpdateError, match="уже выполняется"):
        updater.start(None, force=False)

    deadline = time.monotonic() + 5
    while updater.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    status = updater.status()
    assert status["running"] is False
    assert status["stage"] == "done"
    assert status["result"]["to"] == "slow"


def test_background_failure_is_stored_in_status(env, monkeypatch):
    updater = env["updater"]

    def broken_apply(tag, **kwargs):
        raise UpdateError("сеть недоступна (тест)")

    monkeypatch.setattr(updater, "_apply", broken_apply)
    updater.start(None)
    deadline = time.monotonic() + 5
    while updater.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    status = updater.status()
    assert status["stage"] == "failed"
    assert status["error"] == "сеть недоступна (тест)"


def make_tar(path: Path, members: list[tuple[str, bytes | None, int]]) -> Path:
    """members: (name, data, type) где type — "file", "symlink" или "dir"."""
    with tarfile.open(path, "w:gz") as archive:
        for name, data, kind in members:
            if kind == "symlink":
                info = tarfile.TarInfo(name)
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                archive.addfile(info)
            elif kind == "dir":
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                add_bytes(archive, name, data or b"")
    return path


def test_extract_rejects_path_traversal(tmp_path):
    archive = make_tar(tmp_path / "bad.tar.gz", [("../evil", b"x", "file")])
    with pytest.raises(UpdateError, match="Небезопасный путь"):
        _extract(archive, tmp_path / "out")


def test_extract_rejects_symlinks(tmp_path):
    archive = make_tar(
        tmp_path / "link.tar.gz",
        [("zapret2-v1/link", None, "symlink")],
    )
    with pytest.raises(UpdateError, match="Неподдерживаемый тип"):
        _extract(archive, tmp_path / "out")


def test_extract_requires_single_root_directory(tmp_path):
    archive = make_tar(
        tmp_path / "two.tar.gz",
        [("a/file", b"1", "file"), ("b/file", b"2", "file")],
    )
    with pytest.raises(UpdateError, match="один корневой каталог"):
        _extract(archive, tmp_path / "out")


def test_extract_returns_release_root(tmp_path):
    archive = make_tar(tmp_path / "ok.tar.gz", [("zapret2-v1/config.default", b"x", "file")])
    root, _ = _extract(archive, tmp_path / "out")
    assert root.name == "zapret2-v1"


def test_checksums_detect_modified_file(tmp_path):
    base = tmp_path / "rel"
    base.mkdir()
    (base / "a.txt").write_bytes(b"hello")
    sums = tmp_path / "sha256sum.txt"
    good = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    sums.write_text(f"{good}  a.txt\n", encoding="utf-8")
    assert _verify_checksums(base, sums)["checked"] == 1

    (base / "a.txt").write_bytes(b"tampered")
    with pytest.raises(UpdateError, match="не совпали"):
        _verify_checksums(base, sums)


def test_checksums_detect_missing_file(tmp_path):
    sums = tmp_path / "sha256sum.txt"
    sums.write_text("0" * 64 + "  gone.txt\n", encoding="utf-8")
    with pytest.raises(UpdateError, match="нет файлов"):
        _verify_checksums(tmp_path, sums)


def test_check_updates_reports_newer_release(monkeypatch):
    monkeypatch.setattr(
        update_module,
        "_request_json",
        lambda url, timeout: {
            "tag_name": "v1.0.8",
            "html_url": "https://example.test/r",
            "published_at": "2026-11-01T00:00:00Z",
            "assets": [
                {"name": "zapret2-v1.0.8.tar.gz", "size": 10, "digest": "sha256:" + "a" * 64}
            ],
        },
    )
    info = check_updates("v1.0.7")
    assert info["update_available"] is True
    assert info["latest"] == "v1.0.8"
    assert info["sha256"] == "a" * 64


def test_check_updates_same_version_is_not_an_update(monkeypatch):
    monkeypatch.setattr(
        update_module,
        "_request_json",
        lambda url, timeout: {"tag_name": "v1.0.7", "assets": []},
    )
    assert check_updates("v1.0.7")["update_available"] is False


def test_successful_update_removes_lock_marker(env):
    updater = env["updater"]
    updater.update(tarball=env["release"])
    assert not updater._lockfile().exists()
    assert updater.status()["interrupted"] is False


def test_interrupted_marker_blocks_new_run_and_is_reported(env):
    updater = env["updater"]
    lockfile = updater._lockfile()
    lockfile.parent.mkdir(parents=True, exist_ok=True)
    lockfile.write_text("999", encoding="utf-8")

    assert updater.status()["interrupted"] is True
    with pytest.raises(UpdateError, match="не завершилось"):
        updater.start()
    # отклонённый запуск не должен удалять маркер
    assert lockfile.exists()
