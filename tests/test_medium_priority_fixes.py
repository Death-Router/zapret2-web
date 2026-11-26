import base64
import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import backups, control, lists, main, presets
from app.config_schema import SchemaError, validate_value

ROOT = Path(__file__).resolve().parents[1]


def _auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_control_settings_validate_service_pid_and_timeout(monkeypatch):
    monkeypatch.setenv("CONTROL_MODE", "mock")

    monkeypatch.setenv("ZAPRET_SERVICE", "--root=/tmp")
    with pytest.raises(ValueError, match="Некорректное имя сервиса"):
        control.Settings.from_env()
    monkeypatch.setenv("ZAPRET_SERVICE", "zapret2")

    monkeypatch.setenv("NSENTER_TARGET", "abc")
    with pytest.raises(ValueError, match="NSENTER_TARGET"):
        control.Settings.from_env()
    monkeypatch.setenv("NSENTER_TARGET", "1")

    for bad_timeout in ("0", "-5", "nan", "inf"):
        monkeypatch.setenv("CONTROL_TIMEOUT", bad_timeout)
        with pytest.raises(ValueError, match="CONTROL_TIMEOUT"):
            control.Settings.from_env()
    monkeypatch.setenv("CONTROL_TIMEOUT", "20")


def test_control_run_wraps_oserror_in_control_error(monkeypatch):
    settings = control.Settings(
        service="zapret2",
        mode="systemctl",
        nsenter_target="1",
        timeout=5.0,
        bin_path="/opt/zapret2/nfq2/nfqws2",
    )
    svc = control.ServiceControl(settings)

    def fail_run(*args, **kwargs):
        assert kwargs.get("encoding") == "utf-8"
        assert kwargs.get("errors") == "replace"
        raise PermissionError("EACCES")

    monkeypatch.setattr(control.subprocess, "run", fail_run)
    with pytest.raises(control.ControlError, match="EACCES"):
        svc._run(["status"])


@pytest.mark.parametrize(
    "bad_entry",
    [
        "999.999.999.999",
        "192.168.1.256",
        "example..com",
        "foo.-bar.com",
        "foo.bar-.com",
        "justword",
        "my_host.com",
    ],
)
def test_lists_domain_validation_rejects_broken_ips_and_domains(bad_entry):
    result = lists.validate_content(f"{bad_entry}\n")
    assert result["ok"] is False


@pytest.mark.parametrize(
    "good_entry",
    [
        "example.com",
        "*.example.org",
        "sub-1.xn--p1ai.com",
        "пример.рф",
        "10.0.0.0/8",
        "2001:db8::/32",
    ],
)
def test_lists_domain_validation_accepts_valid_entries(good_entry):
    result = lists.validate_content(f"{good_entry}\n")
    assert result["ok"] is True


def test_lists_error_count_reports_total_above_cap():
    content = "\n".join(f"bad line {i}!!" for i in range(150))
    result = lists.validate_content(content)
    assert result["ok"] is False
    assert len(result["errors"]) == lists.MAX_ERRORS
    assert result["error_count"] == 150


def test_lists_enforce_size_limit_null_byte_and_safe_names(tmp_path, monkeypatch):
    monkeypatch.setattr(lists, "LISTS_DIR", tmp_path)
    monkeypatch.setattr(lists, "BACKUP_DIR", tmp_path / ".backups")
    monkeypatch.setattr(lists, "TRASH_DIR", tmp_path / ".trash")
    monkeypatch.setattr(lists, "MAX_LIST_BYTES", 64)

    for bad_name in (".hidden.txt", "*.txt", "a?b.txt", "[ab].txt"):
        with pytest.raises(lists.ListError):
            lists.list_path(bad_name)

    with pytest.raises(lists.ListError, match="нулевые"):
        lists.create_list("null.txt", "a.com\x00\n")

    with pytest.raises(lists.ListError, match="слишком большой"):
        lists.create_list("big.txt", "a.com\n" * 20)

    oversized = tmp_path / "already-big.txt"
    oversized.write_text("a.com\n" * 20, encoding="utf-8")
    with pytest.raises(lists.ListError, match="слишком большой"):
        lists.read_list("already-big.txt")


@pytest.mark.parametrize(
    "bad_ports",
    ["80-443-8080", "999999", "0", "8000-80", "80,,443", "80-"],
)
def test_config_schema_ports_validation_strict(bad_ports):
    with pytest.raises(SchemaError):
        validate_value("NFQWS2_PORTS_TCP", bad_ports, {"type": "ports"})


def test_config_schema_ports_validation_valid():
    assert (
        validate_value("NFQWS2_PORTS_TCP", "80,443,8000-8100", {"type": "ports"})
        == "80,443,8000-8100"
    )


def test_preset_import_rolls_back_assets_when_missing_or_validator_fails(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "data"
    monkeypatch.setattr(presets, "DATA_ROOT", data_root)
    monkeypatch.setattr(presets, "PRESETS_DIR", data_root / "presets")
    monkeypatch.setattr(presets, "MANAGED_DIR", data_root / "managed")
    monkeypatch.setattr(presets, "TRASH_DIR", data_root / "managed" / "trash")

    # 1) При missing ассета уже найденный ассет не должен записываться на диск
    res_missing = presets.import_tree(
        {
            "presets/incomplete.txt": (
                b"--lua-init=@lua/orphan.lua --hostlist=lists/missing.txt --name=s1\n"
            ),
            "lua/orphan.lua": b"-- orphan\n",
        },
        overwrite=True,
    )
    assert res_missing["imported"] == []
    assert res_missing["errors"]
    assert not (data_root / "lua" / "orphan.lua").exists()

    # 2) При ошибке валидатора свежезаписанные ассеты откатываются
    def fail_validator(_name, _content):
        raise presets.PresetError("dry-run failed")

    res_bad = presets.import_tree(
        {
            "presets/bad-dryrun.txt": b"--lua-init=@lua/rollback.lua --name=s1\n",
            "lua/rollback.lua": b"-- rollback\n",
        },
        overwrite=True,
        validator=fail_validator,
    )
    assert res_bad["imported"] == []
    assert res_bad["errors"]
    assert not (data_root / "lua" / "rollback.lua").exists()


def test_data_archive_collision_counter_and_restore_validates_before_stop(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "data"
    backup_root = tmp_path / "backups"
    cfg_path = tmp_path / "config"
    (data_root / "presets").mkdir(parents=True)
    (data_root / "presets" / "a.txt").write_text("--name=a\n", encoding="utf-8")
    cfg_path.write_text('NFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")

    monkeypatch.setattr(backups, "DATA_ROOT", data_root)
    monkeypatch.setattr(backups, "BACKUP_ROOT", backup_root)
    monkeypatch.setattr(backups, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(backups, "_now", lambda: "20261125-120000")

    first = backups.create_data_archive()
    second = backups.create_data_archive()
    assert first["data"] != second["data"]
    assert (backup_root / first["data"]).is_file()
    assert (backup_root / second["data"]).is_file()

    # Архив без каталога zapret2 отклоняется и не останавливает сервис
    broken_name = "data-20261125-120001.tar.gz"
    with tarfile.open(backup_root / broken_name, "w:gz") as tar:
        info = tarfile.TarInfo("wrong-root/file.txt")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"abc"))

    actions: list[str] = []
    monkeypatch.setattr(main.control, "action", lambda a: actions.append(a))
    with TestClient(main.app) as client:
        resp = client.post(
            "/api/backups/data/restore",
            json={"filename": broken_name, "confirm": "RESTORE"},
            headers=_auth_header(),
        )
        assert resp.status_code == 400
    assert actions == []


def test_csrf_body_limit_and_auth_rate_limit_and_active_preset_clear(
    tmp_path, monkeypatch
):
    cfg = tmp_path / "config"
    cfg.write_text('NFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    monkeypatch.setattr(main, "config_store", main.ConfigStore(str(cfg)))

    with TestClient(main.app) as client:
        # 1) CSRF: cross-site Sec-Fetch-Site и чужой Origin блокируются
        r1 = client.post(
            "/api/service/restart",
            headers={**_auth_header(), "Sec-Fetch-Site": "cross-site"},
        )
        assert r1.status_code == 403

        r2 = client.post(
            "/api/service/restart",
            headers={**_auth_header(), "Origin": "https://evil.example"},
        )
        assert r2.status_code == 403

        # 2) Огромный Content-Length на JSON-эндпоинте -> 413
        r3 = client.put(
            "/api/config",
            content=b"{}",
            headers={
                **_auth_header(),
                "Content-Type": "application/json",
                "Content-Length": str(main._MAX_JSON_BODY_BYTES + 10),
            },
        )
        assert r3.status_code == 413

        # 3) PUT /api/config сбрасывает active_preset
        presets.set_active("my-active")
        assert presets.get_active() == "local/my-active"
        r4 = client.put(
            "/api/config",
            json={"content": 'NFQWS2_OPT="--filter-tcp=80"\n'},
            headers=_auth_header(),
        )
        assert r4.status_code == 200
        assert presets.get_active() is None

        # 4) Rate limit на неверный Basic Auth
        main._auth_failures.clear()
        try:
            for _ in range(main._AUTH_MAX_FAILS):
                resp = client.get(
                    "/api/status", headers=_auth_header(password="wrong")
                )
                assert resp.status_code == 401
            blocked = client.get(
                "/api/status", headers=_auth_header(password="wrong")
            )
            assert blocked.status_code == 429
            assert blocked.headers.get("Retry-After")
        finally:
            main._auth_failures.clear()


def test_medium_frontend_script_and_ci_checks():
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "resumeUpdateIfNeeded()" in app_js
    assert "consecutiveErrors" in app_js
    assert "Отменить несохранённые изменения стратегии?" in app_js
    assert "изменений в конфиге нет (перезапуск не требовался)" in app_js

    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert "managed/auth.json" in installer
    assert "--noproxy '*'" in installer
    assert "ss -ltnH" in installer

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "test-preset-converter.sh" in ci
