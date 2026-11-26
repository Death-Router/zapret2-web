import base64
import io
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import backups, main, presets
from app.auth import load_auth_settings, save_persisted_password
from app.config_model import ConfigModel
from app.strategies import parse_strategy_options, serialize_strategy_set
from app.update import UpdateError, Updater, _Txn
from app.validator import DryRunError, DryRunValidator

ROOT = Path(__file__).resolve().parents[1]


def _auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_restore_preset_from_trash_does_not_double_txt_suffix(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    presets_dir = data_root / "presets"
    trash_dir = data_root / "managed" / "trash"
    presets_dir.mkdir(parents=True)
    trash_dir.mkdir(parents=True)

    trash_file = trash_dir / "20261125-120000-my-preset.txt"
    trash_file.write_text("--name=s1\n--filter-tcp=443\n", encoding="utf-8")

    monkeypatch.setattr(presets, "DATA_ROOT", data_root)
    monkeypatch.setattr(presets, "PRESETS_DIR", presets_dir)
    monkeypatch.setattr(presets, "MANAGED_DIR", data_root / "managed")
    monkeypatch.setattr(presets, "TRASH_DIR", trash_dir)
    monkeypatch.setattr(backups, "DATA_ROOT", data_root)
    monkeypatch.setattr(backups, "PRESET_TRASH", trash_dir)

    listing = backups.list_backups()
    assert listing["preset_trash"][0]["target"] == "my-preset"

    result = backups.restore_preset(trash_file.name)
    assert result == {"restored": "local/my-preset"}
    assert (presets_dir / "local" / "my-preset.txt").is_file()
    assert not (presets_dir / "my-preset.txt.txt").exists()

    with pytest.raises(backups.BackupError, match="уже существует"):
        backups.restore_preset(trash_file.name)


def test_config_model_multiline_roundtrip_and_disable_reenable():
    raw_value = '--filter-tcp=443\n--hostlist="lists/a.txt"\n--arg=c\\d'
    initial = 'FWTYPE=nftables\nNFQWS2_OPT="\n--filter-tcp=80\n"\n'

    model1 = ConfigModel(initial)
    saved1 = model1.apply({"NFQWS2_OPT": {"value": raw_value, "enabled": True}})

    model2 = ConfigModel(saved1)
    assert model2.by_name["NFQWS2_OPT"].value == raw_value
    assert model2.by_name["NFQWS2_OPT"].multiline is True

    # Повторное сохранение не удваивает слеши и кавычки
    saved2 = model2.apply({"NFQWS2_OPT": {"value": raw_value, "enabled": True}})
    assert saved2 == saved1

    # Выключение и повторное включение многострочного блока без «осиротевших» строк
    disabled = model2.apply({"NFQWS2_OPT": {"enabled": False}})
    model3 = ConfigModel(disabled)
    assert model3.by_name["NFQWS2_OPT"].active is False
    assert model3.by_name["NFQWS2_OPT"].multiline is True
    assert model3.by_name["NFQWS2_OPT"].value == raw_value

    reenabled = model3.apply({"NFQWS2_OPT": {"enabled": True}})
    assert reenabled == saved1


def test_config_model_prefers_last_active_and_decodes_quotes():
    text = (
        'FOO="first"\n'
        'FOO="second" # inline comment\n'
        '#FOO="commented"\n'
        "BAR='single-quoted'\n"
    )
    model = ConfigModel(text)
    assert model.by_name["FOO"].value == "second"
    assert model.by_name["FOO"].start == 1
    assert model.by_name["BAR"].value == "single-quoted"


def test_strategies_ignore_hash_comments_and_exact_new_delimiter():
    text = (
        "# global comment\n"
        "--lua-init=@/opt/zapret2/lua/zapret-lib.lua\n"
        "--filter-tcp=443\n"
        "# comment inside strategy\n"
        "--new-custom=1\n"
        "--new\n"
        "--filter-udp=443\n"
    )
    parsed = parse_strategy_options(text)
    assert parsed.global_lines == ["--lua-init=@/opt/zapret2/lua/zapret-lib.lua"]
    assert len(parsed.strategies) == 2
    assert "--new-custom=1" in parsed.strategies[0].lines
    serialized = serialize_strategy_set(parsed)
    assert "# " not in serialized


def test_dry_run_validator_uses_shlex_and_supports_systemctl():
    captured: list[list[str]] = []

    class DummySettings:
        bin_path = "/opt/zapret2/nfq2/nfqws2"

    class DummyControl:
        mode = "systemctl"
        settings = DummySettings()

        def run_host(self, binary, args, timeout=60):
            captured.append(list(args))
            return subprocess.CompletedProcess([binary, *args], 0, stdout="ok", stderr="")

    validator = DryRunValidator(DummyControl(), lib_path="/opt/zapret2/lua/zapret-lib.lua")
    assert validator.available is True
    result = validator.validate(
        [],
        ['--hostlist="/var/lib/zapret2/lists/my list.txt" --filter-tcp=443'],
    )
    assert result["ok"] is True
    assert "--hostlist=/var/lib/zapret2/lists/my list.txt" in captured[0]

    with pytest.raises(DryRunError, match="Некорректная строка опций"):
        validator.validate([], ['--hostlist="unclosed'])


def test_zip_reader_enforces_real_size_even_if_header_forged(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("presets/bomb.txt", b"A" * 5000)
    raw = buf.getvalue()
    assert len(raw) < 1024

    monkeypatch.setattr(presets, "MAX_ZIP_BYTES", 1024)
    # 1) Сжатый архив меньше лимита, но распакованный размер превышает MAX_ZIP_BYTES
    with pytest.raises(presets.PresetError, match="слишком большой"):
        presets._read_zip_files(raw)

    # 2) Прямая проверка потокового чтения при заниженном info.file_size
    class FakeInfo:
        file_size = 1

    class FakeArchive:
        def open(self, _info, _mode="r"):
            return io.BytesIO(b"A" * 5000)

    with pytest.raises(presets.PresetError, match="слишком большой"):
        presets._read_zip_member(
            FakeArchive(), FakeInfo(), 1024, "Распакованный ZIP слишком большой"
        )

    # 3) Поддельный file_size в реальном ZipFile превращается в PresetError, а не 500
    orig_infolist = zipfile.ZipFile.infolist

    def forged_infolist(self):
        infos = orig_infolist(self)
        for info in infos:
            info.file_size = 1
        return infos

    monkeypatch.setattr(zipfile.ZipFile, "infolist", forged_infolist)
    with pytest.raises(presets.PresetError):
        presets._read_zip_files(raw)


def test_load_auth_settings_uses_default_data_root(tmp_path):
    save_persisted_password(tmp_path, "admin", "saved-pw")
    settings = load_auth_settings({}, default_data_root=tmp_path)
    assert settings.password == "saved-pw"


def test_updater_acquire_releases_lock_on_oserror(tmp_path, monkeypatch):
    class DummyControl:
        mode = "mock"

    updater = Updater(
        DummyControl(),
        validator=None,
        host_root=tmp_path / "host",
        data_root=tmp_path / "data",
        backup_root=tmp_path / "backups",
    )

    def fail_open(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("app.update.os.open", fail_open)
    with pytest.raises(UpdateError, match="disk full"):
        updater._acquire()

    # Блокировка не должна остаться захваченной навсегда
    assert updater._lock.acquire(blocking=False) is True
    updater._lock.release()


def test_updater_rollback_starts_service_even_when_unit_restore_fails(tmp_path, monkeypatch):
    actions: list[str] = []

    class DummyControl:
        mode = "mock"

        def status(self):
            return {"state": "active", "sub_state": "running"}

        def action(self, name):
            actions.append(name)
            return self.status()

    updater = Updater(
        DummyControl(),
        validator=None,
        host_root=tmp_path / "host",
        data_root=tmp_path / "data",
        backup_root=tmp_path / "backups",
    )
    monkeypatch.setattr(
        updater,
        "_restore_units",
        lambda _b: (_ for _ in ()).throw(OSError("unit copy failed")),
    )
    txn = _Txn(
        service_stopped=True,
        was_active=True,
        units_modified=True,
        unit_backup=[("zapret2.service", tmp_path / "a", tmp_path / "b")],
    )
    msg = updater._rollback("boom", txn)
    assert "unit copy failed" in msg
    assert "start" in actions

    # Если сервис был остановлен до обновления, откат не должен его запускать
    actions.clear()
    txn_stopped = _Txn(service_stopped=True, was_active=False)
    msg2 = updater._rollback("boom", txn_stopped)
    assert "выполнен откат" in msg2
    assert actions == []


def test_config_writes_blocked_during_update_and_detect_concurrent_edit(
    tmp_path, monkeypatch
):
    cfg = tmp_path / "config"
    cfg.write_text('NFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    monkeypatch.setattr(main, "config_store", main.ConfigStore(str(cfg)))

    # 1) Во время обновления запись конфига отклоняется с 409
    monkeypatch.setattr(main.updater, "status", lambda: {"running": True})
    with TestClient(main.app) as client:
        resp = client.put(
            "/api/config",
            json={"content": 'NFQWS2_OPT="--filter-tcp=80"\n'},
            headers=_auth_header(),
        )
        assert resp.status_code == 409

    # 2) Конкурентное изменение во время dry-run отклоняется с 409
    monkeypatch.setattr(main.updater, "status", lambda: {"running": False})

    def mutate_during_validate(_globals, _lines):
        cfg.write_text('NFQWS2_OPT="--filter-tcp=8443"\n', encoding="utf-8")
        return {"ok": True, "skipped": False, "output": ""}

    monkeypatch.setattr(main.dry_run, "validate", mutate_during_validate)
    with TestClient(main.app) as client:
        conflict = client.put(
            "/api/strategies",
            json={
                "strategies": [{"name": "s1", "lines": ["--filter-tcp=80"]}],
                "validate": True,
            },
            headers=_auth_header(),
        )
        assert conflict.status_code == 409
        assert "изменился" in conflict.json()["detail"]


def test_compose_scripts_and_frontend_high_priority_guards():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "WEB_PASSWORD_FILE:" in compose
    assert "WEB_AUTH_DISABLED:" in compose

    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert '-ef "$dir/install-router.sh"' in installer

    build_ps1 = (ROOT / "scripts" / "build-image.ps1").read_text(encoding="utf-8")
    assert 'Assert-Name $WebUser "WEB_USER"' in build_ps1
    assert 'Assert-Name $SshUser "SSH_USER"' in build_ps1

    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "clearAuthOverride()" in app_js
    assert 'log("Список " + savedName' in app_js
    assert 'log("Список " + listEditName' not in app_js
    assert 'if (activeTab() !== "config") return;' in app_js
